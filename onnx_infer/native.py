"""Run the production TensorRT pipeline and preserve its committed project."""

import argparse
import hashlib
import subprocess
from pathlib import Path

from config import (
    BYTE_COUNT, COUNT, DAT, ENGINE_SHA, FS, LOWER_HZ, ONNX_SHA, PARAMETERS,
    PROFILE, PROFILE_ID, SOFTWARE, UPPER_HZ, WINDOWS, read_json, sha256,
    write_json,
)


def copy_prefix(source, target):
    digest = hashlib.sha256()
    with source.open("rb") as inp, target.open("xb") as out:
        remaining = BYTE_COUNT
        while remaining:
            block = inp.read(min(remaining, 4 * 1024 * 1024))
            if not block:
                raise ValueError("DAT is shorter than 1 second at 60 MHz")
            out.write(block)
            digest.update(block)
            remaining -= len(block)
    return digest.hexdigest()


def run(source, software, output, cpu_dsp):
    benchmark = software / "SignalStudioDetectionBenchmark.exe"
    worker = software / "SignalStudioDetectionWorker.exe"
    if not benchmark.is_file() or not worker.is_file():
        raise FileNotFoundError("Build the Release benchmark and deploy the worker")
    active = read_json(software / "detection-models/ffscn-active-package.json")
    manifest_path = Path(active["manifestPath"])
    manifest = read_json(manifest_path)
    if (
        active["profileId"] != PROFILE_ID or active["engineSha256"] != ENGINE_SHA
        or manifest["onnx"]["sha256"] != ONNX_SHA
        or manifest["engine"]["sha256"] != ENGINE_SHA
        or sha256(Path(active["enginePath"])) != ENGINE_SHA
    ):
        raise ValueError("Active Signal Studio package differs from the selected model")
    output.mkdir(parents=True, exist_ok=False)
    dat = output / "IQ_Fs60000000_Fc0_Bw60000000_1s.dat"
    data_hash = copy_prefix(source, dat)
    info = dat.stat()
    bounds = {
        "startSample": "0", "endSample": str(COUNT), "frequencyFrame": "RF",
        "frequencyLowerHz": LOWER_HZ, "frequencyUpperHz": UPPER_HZ,
    }
    request = {
        "schemaVersion": 2, "runId": "onnx-infer-reference", "parentRunId": None,
        "sourceIdentity": {
            "fileId": "file-1", "projectGeneration": "2", "formatRevision": "1",
            "path": dat.as_posix(),
            "quickFingerprint": f"{info.st_size}/{info.st_mtime_ns // 1_000_000}",
            "contentHash": "", "hashedRange": None, "selectedSampleChannel": "0",
            "sampleFormat": {
                "structure": "complex", "encoding": "I16", "byteOrder": "le",
                "iqLayout": "iq", "channels": 1, "selectedChannel": 0,
                "channelLayout": "interleaved", "headerBytes": "0",
                "trailerBytes": "0", "normalizeIntegerAdc": True,
            },
            "sampleRateHz": FS, "centerFrequencyHz": 0,
            "effectiveFrequency": {"lowerHz": LOWER_HZ, "upperHz": UPPER_HZ},
            "physicalSamples": str(COUNT), "availableSamples": str(COUNT),
        },
        "profile": PROFILE, "parameters": PARAMETERS, "requestedRange": bounds,
        "contextRange": bounds, "rangeOrigin": "visible", "sourceAnnotationId": "",
        "sourceRevisionId": "", "modelManifestPath": manifest_path.as_posix(),
        "modelSha256": ENGINE_SHA, "workingSetBudgetBytes": str(8 << 30),
        "evidenceBudgetBytes": str(32 << 20), "spectrumMode": 0,
        "retainRawModelOutput": True, "rawHeadBudgetBytes": str(128 << 20),
        "sampleEnergyMode": 1, "sampleScratchBudgetBytes": str(16 << 30),
        "gpuDspPreferred": not cpu_dsp,
    }
    request_path = output / "request.json"
    write_json(request_path, request)
    write_json(output / "input.json", {
        "original": str(source), "slice": str(dat), "sliceSha256": data_hash,
        "bytes": BYTE_COUNT, "samples": COUNT, "sampleRateHz": FS,
    })
    write_json(output / "model-manifest.json", manifest)
    results = output / "software"
    command = [
        str(benchmark), "--request", str(request_path), "--output", str(results),
        "--formal-commit", "--timeout", "1800",
    ]
    with (output / "software.log").open("wb") as log:
        completed = subprocess.run(
            command, cwd=software, stdout=log, stderr=subprocess.STDOUT, check=False,
        )
    measurement = read_json(results / "measurement.json")
    if (
        completed.returncode or not measurement.get("pass")
        or not measurement.get("formalCommitPerformed")
        or not measurement.get("formalProjectReopened")
        or int(measurement["run"]["completedWindows"]) != WINDOWS
    ):
        raise RuntimeError(f"Signal Studio reference run failed. See {results}")
    print(f"Signal Studio committed and reopened {WINDOWS} windows at {results}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DAT)
    parser.add_argument("--software", type=Path, default=SOFTWARE)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cpu-dsp", action="store_true", help="Use CPU DSP for diagnostics")
    options = parser.parse_args()
    run(options.input.resolve(), options.software.resolve(), options.output.resolve(), options.cpu_dsp)
