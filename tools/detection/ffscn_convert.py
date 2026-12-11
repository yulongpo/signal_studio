"""Convert a supported FFSCN checkpoint or ONNX graph into a TensorRT package.

This is the standalone conversion tool behind SignalStudioFfscnConverter.exe.
A PyTorch checkpoint is accepted only when its tensor structure matches the
independent graph; an ONNX input is validated by its dynamic interface and FPN
depth, and its parity reference is executed with onnxruntime on the CPU. Each
source records its own SHA-256 identity and refuses partial or ambiguous loads.
FP32 is the only production precision; FP16 and INT8 are not produced. The final
package is written only after raw-head parity passes on every probe shape.

After a successful PyTorch conversion the intermediate export products are
removed by default: the engine, the ONNX model, manifest.json and the conversion
report stay in the output directory. --keep-intermediates preserves timing
caches, reference tensors and build metadata for debugging.

The production loader accepts down_nums=11 (ffscn-gui-iq-v1) and down_nums=13
(ffscn-hy-131072-v1). Other variants can be inspected but are rejected before
an engine build or installation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import sys
import time

import numpy as np
import torch

from ffscn_architecture import (
    FfscnArchitecture,
    load_ffscn_for_conversion,
)
from ffscn_onnx import (
    OnnxModelError,
    inspect_onnx,
    is_onnx_source,
    onnx_reference,
)
from model_dynamic_package import (
    DynamicRunner,
    MINIMUM,
    OPTIMUM,
    PROBE_SHAPES,
    TOLERANCE,
    asset_entry,
    build_engine,
    check_asset,
    save_tensor,
    stage_package,
    write_json,
)
from model_ffscn import OUTPUT_NAMES, sha256_file
from model_probe import import_tensorrt, tensor_difference


TOOL_SCHEMA = "signalstudio-ffscn-converter-report-v1"
CHECKPOINT_SCHEMA = "signalstudio-ffscn-checkpoint-v1"
PROFILE_VERSION = 1
ADAPTATION_VERSION = 2
# The two sigmoid heads saturate; treat them on a probability scale while the
# bandwidth head stays on the raw regression scale.
PROBABILITY_TOLERANCE = {"atol": 1e-3, "rtol": 1e-3}
HEAD_TOLERANCES = {"hm": PROBABILITY_TOLERANCE, "bw": TOLERANCE,
                   "off": PROBABILITY_TOLERANCE}
TENSORRT_VERSION = "10.11.0.33"
CUDA_RUNTIME = 12090
GPU_NAME = "NVIDIA GeForce RTX 5060 Laptop GPU"
COMPUTE_CAPABILITY = [12, 0]
FREQUENCY_MULTIPLE = 2048
MAXIMUM_ENGINE_BYTES = 128 * 1024 * 1024
# Two production profile identities share one FFSCN graph family. The classic
# ffscn-gui-iq-v1 keeps the frozen 65536-bin/9-level contract; the 13-stage
# checkpoint has its own identity and 131072-bin analysis grid.
PROFILE_BY_DOWN_NUMS = {11: "ffscn-gui-iq-v1",
                        13: "ffscn-hy-131072-v1"}
STAGING_DIRECTORY_BY_DOWN_NUMS = {11: "ffscn-gui-iq-v1-d11",
                                  13: "ffscn-hy-131072-v1"}


def profile_for(architecture: FfscnArchitecture) -> str:
    profile = PROFILE_BY_DOWN_NUMS.get(architecture.down_nums)
    if profile is None:
        raise ConversionError(
            "Only down_nums=11 (ffscn-gui-iq-v1) and down_nums=13 "
            "(ffscn-hy-131072-v1) have production loader contracts; this "
            f"checkpoint is down_nums={architecture.down_nums}")
    return profile


class ConversionError(RuntimeError):
    """A conversion precondition or parity check failed."""


def _is_power_of_two(value: int) -> bool:
    return value > 0 and value & (value - 1) == 0


def _minimum_frequency(architecture: FfscnArchitecture) -> int:
    """Smallest frequency that keeps every pyramid level larger than 1.

    The FPN adds each level to a twice-upsampled deeper level. A deeper level
    that saturates at one sample no longer doubles, so deeper architectures
    (for example down_nums=13 with 11 levels) need 4096 bins instead of the
    production minimum 2048.
    """
    return max(MINIMUM[3], 1 << (architecture.levels + 1))


def _profiles(max_time_frames: int, max_frequency_bins: int,
              wide_time_frames: int, long_frequency_bins: int,
              minimum_frequency: int) -> list:
    """Mirror the production dynamic profiles with explicit validation."""
    if (max_time_frames < OPTIMUM[2] or max_frequency_bins < OPTIMUM[3] or
            wide_time_frames < OPTIMUM[2] or
            wide_time_frames > max_time_frames or
            long_frequency_bins > max_frequency_bins):
        raise ConversionError(
            "Profile maxima must include the optimum 10x65536 point")
    if minimum_frequency > max_frequency_bins:
        raise ConversionError(
            f"This architecture needs at least {minimum_frequency} frequency "
            f"bins; --max-frequency-bins is {max_frequency_bins}")
    for label, bins in (("--max-frequency-bins", max_frequency_bins),
                        ("--long-frequency-bins", long_frequency_bins)):
        if bins < minimum_frequency or not _is_power_of_two(bins):
            raise ConversionError(
                f"{label} must be a power of two and at least "
                f"{minimum_frequency}")
    for label, bins in (("--max-frequency-bins", max_frequency_bins),
                        ("--long-frequency-bins", long_frequency_bins)):
        if bins % FREQUENCY_MULTIPLE:
            raise ConversionError(
                f"{label} must be a multiple of {FREQUENCY_MULTIPLE}")
    minimum = [1, 1, 1, minimum_frequency]
    return [
        {"index": 0, "minShape": list(minimum), "optShape": list(OPTIMUM),
         "maxShape": [2, 1, max_time_frames, long_frequency_bins]},
        {"index": 1, "minShape": list(minimum),
         "optShape": [1, *OPTIMUM[1:]],
         "maxShape": [2, 1, wide_time_frames, max_frequency_bins]},
    ]


def export_dynamic(model, destination: Path,
                   minimum_frequency: int) -> dict:
    """Fit the independent graph with symbolic batch/time/frequency axes."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    sample = torch.zeros(1, 1, 1, minimum_frequency, dtype=torch.float32)
    torch.onnx.export(
        model.cpu(), sample, str(destination), input_names=["spectrum"],
        output_names=list(OUTPUT_NAMES), opset_version=18, dynamo=False,
        dynamic_axes={"spectrum": {0: "batch", 2: "time", 3: "frequency"},
                      **{name: {0: "batch", 3: "head_frequency"}
                         for name in OUTPUT_NAMES}})
    import onnx
    graph = onnx.load(destination)
    onnx.checker.check_model(graph)
    dimensions = graph.graph.input[0].type.tensor_type.shape.dim
    symbolic = [dimension.dim_param or dimension.dim_value
                for dimension in dimensions]
    if symbolic != ["batch", 1, "time", "frequency"]:
        raise ConversionError(f"Export lost dynamic dimensions: {symbolic}")
    return {**asset_entry(destination), "inputDimensions": symbolic,
            "opset": 18}


def runtime_identity(trt) -> dict:
    """Require the recorded deployment runtime; never claim another GPU."""
    if not torch.cuda.is_available():
        raise ConversionError(
            "CUDA is unavailable; engine probes need the deployment GPU")
    gpu = torch.cuda.get_device_name(0)
    capability = list(torch.cuda.get_device_capability(0))
    version = str(trt.__version__)
    if gpu != GPU_NAME:
        raise ConversionError(
            f"GPU is '{gpu}', expected '{GPU_NAME}'")
    if capability != COMPUTE_CAPABILITY:
        raise ConversionError(
            f"Compute capability {capability} differs from "
            f"{COMPUTE_CAPABILITY}")
    if version != TENSORRT_VERSION:
        raise ConversionError(
            f"TensorRT {version} differs from {TENSORRT_VERSION}")
    return {"pytorch": torch.__version__, "tensorRt": version, "gpu": gpu,
            "computeCapability": capability, "cudaRuntime": CUDA_RUNTIME,
            "hardwareCompatibility": "none", "versionCompatible": False}


def manifest_for(identity: dict, architecture: FfscnArchitecture,
                 engine: dict, onnx: dict, profiles: list,
                 runtime: dict, source_kind: str = "checkpoint") -> dict:
    maximum = [max(profile["maxShape"][axis] for profile in profiles)
               for axis in range(4)]
    return {
        "schema": "signalstudio-detection-model-package-v2",
        "profileId": profile_for(architecture),
        "profileVersion": PROFILE_VERSION,
        "adaptationVersion": ADAPTATION_VERSION, "precision": "FP32",
        "checkpointSha256": identity["sha256"],
        "source": {"kind": source_kind},
        "engine": {key: engine[key] for key in ("path", "sha256", "bytes")},
        "onnx": {key: onnx[key] for key in ("path", "sha256", "bytes")},
        "runtime": {"tensorRt": runtime["tensorRt"],
                    "cudaRuntime": runtime["cudaRuntime"],
                    "gpu": runtime["gpu"],
                    "computeCapability": runtime["computeCapability"],
                    "hardwareCompatibility": runtime["hardwareCompatibility"],
                    "versionCompatible": runtime["versionCompatible"]},
        "input": {"name": "spectrum", "dtype": "float32",
                  "layout": "contiguous-NCHW",
                  "minShape": list(profiles[0]["minShape"]),
                  "optShape": list(OPTIMUM), "maxShape": list(maximum),
                  "downNums": architecture.down_nums,
                  "frequencyPowerOfTwo": True,
                  "frequencyMultiple": FREQUENCY_MULTIPLE},
        "profiles": profiles,
        "outputStride": 4,
        "heads": [{"semantic": name, "name": name, "dtype": "float32",
                   "shape": [0, 1, 1, 0], "stride": 4}
                  for name in OUTPUT_NAMES],
        "allocationPolicy": "actual-shape-user-managed-activation",
        "boundary": ("Dynamic structure and raw-head forward parity only; "
                     "no label-based accuracy or real-time claim"),
    }


def engine_name(architecture: FfscnArchitecture, maximum: list) -> str:
    return (f"ffscn_d{architecture.down_nums}_t{maximum[2]}"
            f"_f{maximum[3]}_fp32.engine")


def onnx_name(architecture: FfscnArchitecture, maximum: list) -> str:
    return (f"ffscn_d{architecture.down_nums}_t{maximum[2]}"
            f"_f{maximum[3]}.onnx")


def _graph_sources() -> dict:
    result = {}
    for name in ("model_ffscn.py", "ffscn_architecture.py",
                 "ffscn_onnx.py"):
        source = Path(__file__).with_name(name)
        result[name] = sha256_file(source)
    return result


def cleanup_intermediates(output: Path, report_path: Path,
                          retained: set[str]) -> dict:
    """Delete export and build intermediates after a successful conversion.

    The output directory is validated as empty (or nonexistent) before the
    conversion starts, so everything outside the explicit whitelist is a
    disposable artifact produced by this run.
    """
    keep = set(retained) | {"manifest.json"}
    try:
        if report_path.resolve().parent == output.resolve():
            keep.add(report_path.name)
    except OSError:
        pass
    removed = []
    freed = 0
    for child in sorted(output.iterdir(), key=lambda item: item.name):
        if child.name in keep:
            continue
        if child.is_file() or child.is_symlink():
            freed += child.stat().st_size
            child.unlink()
            removed.append(child.name)
        elif child.is_dir():
            for nested in child.rglob("*"):
                if nested.is_file():
                    freed += nested.stat().st_size
            shutil.rmtree(child)
            removed.append(child.name + "/")
    return {"retained": sorted(keep), "removed": removed,
            "freedBytes": freed}


def inspect(args) -> int:
    if is_onnx_source(args.checkpoint):
        architecture, identity, graph = inspect_onnx(args.checkpoint)
    else:
        model, architecture, identity = load_ffscn_for_conversion(
            args.checkpoint)
        del model
        graph = None
    payload = {"schema": CHECKPOINT_SCHEMA,
               "toolSchema": TOOL_SCHEMA,
               "checkpoint": identity,
               "graphSources": _graph_sources(),
               "productionCompatible":
                   architecture.down_nums in PROFILE_BY_DOWN_NUMS,
               "productionProfileId":
                   PROFILE_BY_DOWN_NUMS.get(architecture.down_nums)}
    if graph is not None:
        payload["onnxGraph"] = graph
    print(f"Model: {identity['path']}", flush=True)
    print(f"SHA-256: {identity['sha256']}", flush=True)
    print(f"Format: {identity['stateFormat']}", flush=True)
    print(f"Architecture: down_nums={architecture.down_nums}, "
          f"neck_channels={architecture.neck_channels}, "
          f"squeeze_channels={architecture.squeeze_channels}, "
          f"levels={architecture.levels}, "
          f"parameters={identity['parameterCount']}", flush=True)
    print(f"Production loader compatible: "
          f"{payload['productionCompatible']}", flush=True)
    print("INSPECT " + json.dumps(payload, ensure_ascii=False), flush=True)
    if args.report:
        write_json(args.report, payload)
    return 0


def convert(args) -> int:
    started = time.monotonic()
    args.output.mkdir(parents=True, exist_ok=True)
    report = {"schema": TOOL_SCHEMA, "passed": False,
              "assetRoot": str(args.output.resolve()),
              "scriptSha256": sha256_file(Path(__file__)),
              "tolerance": HEAD_TOLERANCES,
              "claim": "Structure and raw head parity, not accuracy",
              "timingScope": "Single synchronized forward, not cold/hot timing",
              "memoryScope": "Torch allocations, not total process VRAM"}
    try:
        torch.backends.cuda.matmul.allow_tf32 = False
        torch.backends.cudnn.allow_tf32 = False
        torch.set_float32_matmul_precision("highest")
        onnx_source = is_onnx_source(args.checkpoint)
        if onnx_source:
            print("Reading ONNX model and validating its dynamic interface",
                  flush=True)
            architecture, identity, onnx_graph = inspect_onnx(
                args.checkpoint)
            model = None
            report["sourceKind"] = "onnx"
            report["onnxGraph"] = onnx_graph
        else:
            print("Reading checkpoint and detecting FFSCN architecture",
                  flush=True)
            model, architecture, identity = load_ffscn_for_conversion(
                args.checkpoint)
            report["sourceKind"] = "checkpoint"
            onnx_graph = None
        report["checkpoint"] = identity
        report["graphSources"] = _graph_sources()
        print(f"Detected down_nums={architecture.down_nums}, "
              f"neck_channels={architecture.neck_channels}", flush=True)
        if args.precision != "FP32":
            raise ConversionError(
                "Only FP32 engines are produced; FP16 is rejected by the "
                "production loader and INT8 has no calibration set")
        minimum_frequency = _minimum_frequency(architecture)
        profiles = _profiles(args.max_time_frames, args.max_frequency_bins,
                             args.wide_time_frames, args.long_frequency_bins,
                             minimum_frequency)
        report["minimumFrequency"] = minimum_frequency
        report["profiles"] = profiles
        trt, dll_handles = import_tensorrt(args.trt_root)
        runtime = runtime_identity(trt)
        report["runtime"] = runtime
        maximum = [2, 1, args.max_time_frames, args.max_frequency_bins]
        onnx_path = args.output / onnx_name(architecture, maximum)
        engine_path = args.output / engine_name(architecture, maximum)
        metadata_path = args.output / "build-metadata.json"
        identity_record = {
            "checkpointSha256": identity["sha256"],
            "downNums": architecture.down_nums,
            "profiles": profiles, "precision": "FP32",
            "opset": onnx_graph["opset"] if onnx_source else 18,
            "graphSources": report["graphSources"]}
        if args.reuse_engine:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            if metadata["identity"] != identity_record:
                raise ConversionError("Cached engine build inputs differ")
            check_asset(args.output, metadata["onnx"])
            check_asset(args.output, metadata["engine"])
        else:
            if onnx_source:
                print("Copying the supplied ONNX model into the package",
                      flush=True)
                if args.checkpoint.resolve() != onnx_path.resolve():
                    shutil.copyfile(args.checkpoint, onnx_path)
                onnx = asset_entry(onnx_path)
            else:
                print("Exporting dynamic ONNX", flush=True)
                onnx = export_dynamic(model, onnx_path, minimum_frequency)
            print("Building FP32 TensorRT engine", flush=True)
            engine = build_engine(trt, onnx_path, engine_path, profiles,
                                  args.workspace_mib, precision="FP32")
            metadata = {"identity": identity_record, "onnx": onnx,
                        "engine": engine}
            write_json(metadata_path, metadata)
        report["build"] = metadata
        if metadata["engine"]["bytes"] > MAXIMUM_ENGINE_BYTES:
            raise ConversionError(
                "Engine exceeds the 128 MiB production limit: "
                f"{metadata['engine']['bytes']} bytes")
        manifest = manifest_for(
            identity, architecture, metadata["engine"], metadata["onnx"],
            profiles, runtime,
            source_kind="onnx" if onnx_source else "checkpoint")
        manifest_path = args.output / "manifest.json"
        if model is not None:
            model.cuda()
        runner = DynamicRunner(trt, engine_path)
        probes = []
        generator = np.random.default_rng(20261015)
        probe_shapes = list(dict.fromkeys(
            [(1, 1, 1, minimum_frequency),
             (1, 1, 32, minimum_frequency), *PROBE_SHAPES]))
        probe_shapes = [shape for shape in probe_shapes
                        if any(all(low <= value <= high
                                   for value, low, high in zip(
                                       shape, profile["minShape"],
                                       profile["maxShape"], strict=True))
                               for profile in profiles)]
        references = (onnx_reference(onnx_path, probe_shapes)
                      if onnx_source else None)
        for index, shape in enumerate(probe_shapes):
            if onnx_source:
                values, expected_by_name = references[index]
                expected = [expected_by_name[name]
                            for name in OUTPUT_NAMES]
                value = torch.from_numpy(values).cuda()
            else:
                values = generator.standard_normal(shape, dtype=np.float32)
                value = torch.from_numpy(values).cuda()
                with torch.inference_mode():
                    expected = [head.cpu().numpy() for head in model(value)]
                if not all(np.isfinite(head).all() for head in expected):
                    raise ConversionError(
                        "PyTorch reference contains nonfinite values")
            actual, timing = runner.run(value)
            heads = {name: tensor_difference(
                         reference, output, HEAD_TOLERANCES[name])
                     for name, reference, output in
                     zip(OUTPUT_NAMES, expected, actual, strict=True)}
            probe = {"shape": list(shape), "seed": 20261015,
                     "inputSha256": hashlib.sha256(
                         values.tobytes()).hexdigest(),
                     "heads": heads, "inference": timing,
                     "passed": all(head["passed"]
                                   for head in heads.values())}
            if onnx_source:
                probe["reference"] = "onnxruntime-cpu"
            else:
                stem = f"shape-b{shape[0]}-t{shape[2]}-f{shape[3]}"
                tensors = {"input": save_tensor(
                    args.output / f"{stem}.input.f32", values)}
                tensors.update({name: save_tensor(
                    args.output / f"{stem}.{name}.reference.f32", head)
                    for name, head in
                    zip(OUTPUT_NAMES, expected, strict=True)})
                probe["tensors"] = tensors
            probes.append(probe)
            print(f"Probe {list(shape)}: passed={probe['passed']}",
                  flush=True)
            del value
        report["probes"] = probes
        report["passed"] = all(probe["passed"] for probe in probes)
        if report["passed"]:
            write_json(manifest_path, manifest)
            report["manifest"] = {"path": str(manifest_path.resolve()),
                                 "sha256": sha256_file(manifest_path)}
            report["manifestSha256"] = report["manifest"]["sha256"]
            if args.output_bin:
                if architecture.down_nums not in PROFILE_BY_DOWN_NUMS:
                    raise ConversionError(
                        "Installation is refused: the application loader only "
                        "accepts down_nums=11 or 13")
                report["staging"] = stage_package(
                    args.output, args.output_bin, report,
                    profile_for(architecture),
                    STAGING_DIRECTORY_BY_DOWN_NUMS[architecture.down_nums])
            if not args.keep_intermediates:
                report["cleanup"] = cleanup_intermediates(
                    args.output, args.report,
                    {onnx_path.name, engine_path.name})
                for probe in report["probes"]:
                    probe.pop("tensors", None)
                    probe["tensorEvidence"] = "removed-after-success"
        else:
            print("Parity check failed; intermediates are kept for "
                  "diagnosis and manifest.json was not written", flush=True)
        report["seconds"] = time.monotonic() - started
        write_json(args.report, report)
        del dll_handles
        print("Conversion finished", flush=True)
        return 0 if report["passed"] else 1
    except Exception as error:
        report["error"] = f"{type(error).__name__}: {error}"
        report["seconds"] = time.monotonic() - started
        write_json(args.report, report)
        raise


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path)
    parser.add_argument("--trt-root", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--precision", default="FP32")
    parser.add_argument("--max-time-frames", type=int, default=64)
    parser.add_argument("--max-frequency-bins", type=int, default=262144)
    parser.add_argument("--wide-time-frames", type=int, default=16)
    parser.add_argument("--long-frequency-bins", type=int, default=65536)
    parser.add_argument("--workspace-mib", type=int, default=1024)
    parser.add_argument("--reuse-engine", action="store_true")
    parser.add_argument("--keep-intermediates", action="store_true",
                        help="Keep timing cache, reference tensors and build "
                             "metadata instead of deleting them")
    parser.add_argument("--output-bin", type=Path,
                        help="Explicit application deployment directory")
    parser.add_argument("--inspect", action="store_true",
                        help="Only validate a checkpoint or ONNX model")
    parser.add_argument("--stage-only", action="store_true",
                        help="Install an already verified package")
    return parser


def main() -> int:
    parser = _parser()
    args = parser.parse_args()
    if args.stage_only:
        if args.report is None or args.output_bin is None:
            parser.error("--stage-only requires --report and --output-bin")
        report = json.loads(args.report.read_text(encoding="utf-8"))
        down_nums = report.get("checkpoint", {}).get("architecture", {}).get(
            "down_nums")
        if down_nums not in PROFILE_BY_DOWN_NUMS:
            raise ConversionError(
                "Installation is refused: the application loader only accepts "
                "down_nums=11 or 13")
        report["staging"] = stage_package(
            Path(report["assetRoot"]), args.output_bin, report,
            PROFILE_BY_DOWN_NUMS[down_nums],
            STAGING_DIRECTORY_BY_DOWN_NUMS[down_nums])
        write_json(args.report, report)
        print("Package installed", flush=True)
        return 0
    if args.inspect:
        if args.checkpoint is None:
            parser.error("--inspect requires --checkpoint")
        return inspect(args)
    missing = [name for name, value in (
        ("--checkpoint", args.checkpoint), ("--trt-root", args.trt_root),
        ("--output", args.output), ("--report", args.report)) if value is None]
    if missing:
        parser.error("conversion requires " + ", ".join(missing))
    return convert(args)


if __name__ == "__main__":
    sys.exit(main())
