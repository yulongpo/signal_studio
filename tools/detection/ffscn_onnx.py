"""Validate and run an FFSCN ONNX model for the standalone converter.

The ONNX path is the portable alternative to exporting from a PyTorch
checkpoint. It never imports training code: the graph is validated by its
interface, its FPN depth is read from the initializer names (or measured with
onnxruntime when names are opaque), and every parity probe is executed with
onnxruntime on the CPU.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
import re

import numpy as np

from ffscn_architecture import FfscnArchitecture


SCHEMA = "signalstudio-ffscn-onnx-graph-v1"
LATLAYER_PATTERN = re.compile(r"^neck\.FPN_0\.latlayers\.(\d+)\.weight$")
INPUT_NAME = "spectrum"
OUTPUT_NAMES = ("hm", "bw", "off")
SUPPORTED_OPSETS = range(17, 21)
REFERENCE_SEED = 20261015


class OnnxModelError(ValueError):
    """The supplied ONNX file is not a supported dynamic FFSCN graph."""


def is_onnx_source(path: Path) -> bool:
    return path.suffix.lower() == ".onnx"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load(path: Path):
    import onnx

    if not path.is_file():
        raise OnnxModelError(f"ONNX model does not exist: {path}")
    try:
        model = onnx.load(str(path))
    except Exception as error:  # onnx raises several decoder errors
        raise OnnxModelError(
            f"ONNX model cannot be read: {error}") from error
    external = [
        initializer.name for initializer in model.graph.initializer
        if initializer.data_location == onnx.TensorProto.EXTERNAL]
    if external:
        raise OnnxModelError(
            "ONNX model stores weights in external files (for example "
            f"{external[0]}); save it as a single self-contained .onnx file")
    try:
        onnx.checker.check_model(model)
    except Exception as error:
        raise OnnxModelError(f"ONNX checker rejected the model: {error}") \
            from error
    return model


def _dimensions(value) -> list:
    return [
        dimension.dim_param if dimension.HasField("dim_param")
        else dimension.dim_value
        for dimension in value.type.tensor_type.shape.dim]


def _validate_interface(graph) -> tuple[list, dict, int]:
    inputs = list(graph.input)
    initializers = {initializer.name for initializer in graph.initializer}
    inputs = [value for value in inputs if value.name not in initializers]
    if len(inputs) != 1 or inputs[0].name != INPUT_NAME:
        names = [value.name for value in inputs]
        raise OnnxModelError(
            f"ONNX model must have exactly one input named {INPUT_NAME!r}, "
            f"found {names}")
    value = inputs[0]
    if value.type.tensor_type.elem_type != 1:
        raise OnnxModelError(
            "ONNX input spectrum must be float32")
    dimensions = _dimensions(value)
    if len(dimensions) != 4:
        raise OnnxModelError(
            f"ONNX input spectrum must be rank 4 [batch,1,time,frequency], "
            f"got {dimensions}")
    if dimensions[1] != 1:
        raise OnnxModelError(
            f"ONNX input channel dimension must be 1, got {dimensions[1]}")
    for axis, name in ((0, "batch"), (2, "time"), (3, "frequency")):
        if not isinstance(dimensions[axis], str):
            raise OnnxModelError(
                f"ONNX input {name} axis must be dynamic; got fixed value "
                f"{dimensions[axis]}. Export with dynamic_axes for batch, "
                "time and frequency")

    outputs = list(graph.output)
    names = [output.name for output in outputs]
    if sorted(names) != sorted(OUTPUT_NAMES):
        raise OnnxModelError(
            "ONNX model must expose exactly hm, bw and off, found "
            f"{names}")
    details = {}
    for output in outputs:
        if output.type.tensor_type.elem_type != 1:
            raise OnnxModelError(
                f"ONNX output {output.name} must be float32")
        dims = _dimensions(output)
        if len(dims) != 4 or dims[1] != 1:
            raise OnnxModelError(
                f"ONNX output {output.name} must be [batch,1,1,width], got "
                f"{dims}")
        # Some torch exporters label the singleton height axis with the batch
        # symbol; the runtime check below proves the effective shape instead of
        # trusting that cosmetic name.
        if dims[2] not in (1, dims[0]):
            raise OnnxModelError(
                f"ONNX output {output.name} height must be 1, got {dims[2]}")
        if not isinstance(dims[3], str):
            raise OnnxModelError(
                f"ONNX output {output.name} width must be dynamic, got "
                f"{dims[3]}")
        details[output.name] = dims
    return dimensions, details, len(graph.initializer)


def _latlayer_levels(graph) -> tuple[list[int], list[int], int]:
    indices = sorted(
        int(match.group(1))
        for initializer in graph.initializer
        if (match := LATLAYER_PATTERN.match(initializer.name)))
    if not indices:
        return [], [], 0
    if indices != list(range(len(indices))):
        raise OnnxModelError(
            f"FFSCN latlayer initializers are not contiguous: {indices}")
    out_channels = []
    in_channels = []
    for index in indices:
        weight = next(
            (initializer for initializer in graph.initializer
             if initializer.name == f"neck.FPN_0.latlayers.{index}.weight"),
            None)
        if weight is None or len(weight.dims) != 4 or \
                weight.dims[2] != 1 or weight.dims[3] != 1:
            raise OnnxModelError(
                f"FFSCN latlayer {index} is not a 1x1 convolution")
        out_channels.append(int(weight.dims[0]))
        in_channels.append(int(weight.dims[1]))
    return out_channels, in_channels, len(indices)


def _session(path: Path):
    try:
        import onnxruntime
    except ImportError as error:
        raise OnnxModelError(
            "onnxruntime is not installed; the ONNX input path needs it for "
            "the CPU parity reference. Install onnxruntime in the selected "
            "Python environment") from error
    options = onnxruntime.SessionOptions()
    options.log_severity_level = 3
    try:
        return onnxruntime.InferenceSession(
            str(path), sess_options=options, providers=["CPUExecutionProvider"])
    except Exception as error:
        raise OnnxModelError(
            f"onnxruntime cannot load the model: {error}") from error


def _resize_levels(graph) -> int:
    """Fallback for exports without parameter names: two Resize per level."""
    resizes = sum(1 for node in graph.node if node.op_type == "Resize")
    if not resizes or resizes % 2:
        raise OnnxModelError(
            "The ONNX graph exposes neither neck.FPN_0.latlayers initializer "
            f"names nor a complete FPN upsampling chain ({resizes} Resize "
            "nodes); cannot infer down_nums")
    return resizes // 2 + 1


def _confirm_runtime(path: Path) -> tuple[int, int]:
    """Prove the effective head shape and the fixed stride-4 frequency grid."""
    session = _session(path)
    frequency = 65536
    values = np.zeros((2, 1, 1, frequency), dtype=np.float32)
    try:
        heads = session.run(list(OUTPUT_NAMES), {INPUT_NAME: values})
    except Exception as error:
        raise OnnxModelError(
            f"onnxruntime cannot execute the model: {error}") from error
    width = 0
    for name, head in zip(OUTPUT_NAMES, heads, strict=True):
        if tuple(head.shape[:3]) != (2, 1, 1):
            raise OnnxModelError(
                f"ONNX output {name} has runtime shape {head.shape}, expected "
                "[batch,1,1,width]")
        if not np.isfinite(head).all():
            raise OnnxModelError(
                f"ONNX output {name} contains nonfinite values at batch 2")
        if not width:
            width = int(head.shape[3])
        elif int(head.shape[3]) != width:
            raise OnnxModelError(
                f"ONNX heads have different widths: {width} and "
                f"{head.shape[3]}")
    if width * 4 != frequency:
        raise OnnxModelError(
            f"ONNX head width {width} does not match the production stride-4 "
            f"frequency grid at {frequency} input bins")
    return width, frequency // width


def inspect_onnx(path: Path):
    """Return (architecture, identity, graph details) for a dynamic FFSCN."""
    path = path.resolve()
    model = _load(path)
    graph = model.graph
    input_dimensions, output_dimensions, initializer_count = \
        _validate_interface(graph)
    opset = model.opset_import[0].version if model.opset_import else 0
    if opset not in SUPPORTED_OPSETS:
        raise OnnxModelError(
            f"ONNX opset {opset} is outside the supported range "
            f"{SUPPORTED_OPSETS.start}..{SUPPORTED_OPSETS.stop - 1}; "
            "re-export the model with opset 18")
    channels, inputs, levels = _latlayer_levels(graph)
    inferred_from = "initializer-names"
    if not levels:
        levels = _resize_levels(graph)
        channels = []
        inputs = []
        inferred_from = "fpn-resize-count"
    down_nums = levels + 2
    if down_nums not in (11, 13):
        raise OnnxModelError(
            "The application loader accepts only down_nums=11 and 13; this "
            f"graph has {levels} FPN levels (down_nums={down_nums})")
    head_width, input_stride = _confirm_runtime(path)
    neck_channels = channels[0] if channels else 0
    architecture = FfscnArchitecture(
        down_nums=down_nums, levels=levels, neck_channels=neck_channels,
        squeeze_channels=neck_channels // 4 if neck_channels else 0,
        head_channels=neck_channels, backbone_out_channels=tuple(inputs),
        feature_count=0)
    identity = {
        "path": str(path), "sha256": _sha256(path),
        "bytes": path.stat().st_size, "stateFormat": "onnx",
        "wrapperKey": "", "strippedModulePrefix": "",
        "frozenEpoch1200": False, "parameterCount": initializer_count,
        "architecture": architecture.as_dict(),
    }
    details = {
        "schema": SCHEMA, "opset": opset,
        "inputDimensions": input_dimensions,
        "outputDimensions": output_dimensions,
        "initializers": initializer_count,
        "headWidthAt65536": head_width,
        "outputStride": input_stride,
        "latlayerLevels": levels,
        "inferredFrom": inferred_from,
    }
    return architecture, identity, details


def onnx_reference(path: Path, shapes: list[tuple[int, ...]],
                   seed: int = REFERENCE_SEED
                   ) -> list[tuple[np.ndarray, dict[str, np.ndarray]]]:
    """Run onnxruntime for every probe and return (input, heads) pairs."""
    session = _session(path)
    generator = np.random.default_rng(seed)
    references = []
    for shape in shapes:
        values = generator.standard_normal(shape, dtype=np.float32)
        try:
            heads = session.run(list(OUTPUT_NAMES), {INPUT_NAME: values})
        except Exception as error:
            raise OnnxModelError(
                f"onnxruntime failed at shape {shape}: {error}") from error
        if not all(np.isfinite(head).all() for head in heads):
            raise OnnxModelError(
                f"onnxruntime reference at shape {shape} is nonfinite")
        references.append(
            (values, dict(zip(OUTPUT_NAMES, heads, strict=True))))
    return references
