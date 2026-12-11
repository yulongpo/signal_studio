"""Detect and strictly load supported FFSCN checkpoint variants.

Only the MobileNetV3/FPN FFSCN family implemented by model_ffscn is accepted.
The detector reads tensor keys and shapes. It never imports training code and
never enables unrestricted pickle loading. Unknown keys, missing operators and
shape differences are rejected before any export or engine build starts.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re

import torch
from torch import nn

from model_ffscn import (
    CHECKPOINT_SHA256,
    FfscnEpoch1200,
    checkpoint_payload,
)


SCHEMA = "signalstudio-ffscn-architecture-v1"
MINIMUM_DOWN_NUMS = 6
MAXIMUM_DOWN_NUMS = 16
LATLAYER_PATTERN = re.compile(r"^neck\.FPN_0\.latlayers\.(\d+)\.weight$")
FEATURE_PATTERN = re.compile(r"^backbone\.features\.(\d+)\.")
HEAD_PREFIXES = ("reg_head", "bw_head", "off_head")


@dataclass(frozen=True)
class FfscnArchitecture:
    """The subset of the graph that the checkpoint tensors actually pin."""

    down_nums: int
    levels: int
    neck_channels: int
    squeeze_channels: int
    head_channels: int
    backbone_out_channels: tuple[int, ...]
    feature_count: int

    def as_dict(self) -> dict:
        return asdict(self)


def _tensor(state: dict[str, torch.Tensor], key: str) -> torch.Tensor:
    value = state.get(key)
    if not isinstance(value, torch.Tensor):
        raise ValueError(f"Checkpoint is missing tensor {key}")
    return value


def _same_shape(actual: torch.Tensor, expected: tuple[int, ...],
                name: str) -> None:
    if tuple(actual.shape) != expected:
        raise ValueError(
            f"Checkpoint tensor {name} has shape {tuple(actual.shape)}, "
            f"expected {expected}")


def detect_architecture(state: dict[str, torch.Tensor]) -> FfscnArchitecture:
    """Infer the FFSCN variant from weights alone and reject unknown graphs."""
    keys = set(state)
    indices = sorted(
        int(match.group(1)) for key in keys
        if (match := LATLAYER_PATTERN.match(key)))
    if not indices:
        raise ValueError(
            "Checkpoint has no neck.FPN_0.latlayers tensors, so it is not a "
            "supported FFSCN MobileNetV3/FPN model")
    if indices != list(range(len(indices))):
        raise ValueError(f"FFSCN latlayer indices are not contiguous: {indices}")
    levels = len(indices)
    down_nums = levels + 2
    if down_nums < MINIMUM_DOWN_NUMS or down_nums > MAXIMUM_DOWN_NUMS:
        raise ValueError(
            f"FFSCN down_nums={down_nums} is outside the supported range "
            f"{MINIMUM_DOWN_NUMS}..{MAXIMUM_DOWN_NUMS}")

    latlayers = [
        _tensor(state, f"neck.FPN_0.latlayers.{index}.weight")
        for index in indices]
    for index, latent in zip(indices, latlayers, strict=True):
        if latent.dim() != 4 or tuple(latent.shape[2:]) != (1, 1):
            raise ValueError(
                f"FFSCN latlayer {index} must be a 1x1 Conv2d weight, got "
                f"{tuple(latent.shape)}")
    neck_channels = int(latlayers[0].shape[0])
    if any(int(latent.shape[0]) != neck_channels for latent in latlayers):
        raise ValueError("FFSCN latlayers disagree on neck channels")
    backbone_out_channels = tuple(int(latent.shape[1]) for latent in latlayers)

    fc1 = _tensor(state, "neck.FPN_0.smooth_layers.0.fc1.weight")
    fc2 = _tensor(state, "neck.FPN_0.smooth_layers.0.fc2.weight")
    if fc1.dim() != 4 or fc2.dim() != 4:
        raise ValueError("FFSCN smooth layers are not Conv2d weights")
    squeeze_channels = int(fc1.shape[0])
    _same_shape(fc1, (squeeze_channels, neck_channels, 1, 1),
                "neck.FPN_0.smooth_layers.0.fc1.weight")
    _same_shape(fc2, (neck_channels, squeeze_channels, 1, 1),
                "neck.FPN_0.smooth_layers.0.fc2.weight")
    smooth_count = sum(
        1 for key in keys
        if re.match(r"^neck\.FPN_0\.smooth_layers\.\d+\.fc1\.weight$", key))
    if smooth_count != levels:
        raise ValueError(
            f"FFSCN neck has {levels} latlayers but {smooth_count} smooth "
            "layers")

    head_shapes = []
    for prefix in HEAD_PREFIXES:
        depthwise = _tensor(state, f"{prefix}.2.depthwise.weight")
        pointwise = _tensor(state, f"{prefix}.2.pointwise.weight")
        output = _tensor(state, f"{prefix}.4.weight")
        head_fc1 = _tensor(state, f"{prefix}.1.fc1.weight")
        head_fc2 = _tensor(state, f"{prefix}.1.fc2.weight")
        head_channels = int(depthwise.shape[0])
        _same_shape(depthwise, (head_channels, 1, 3, 3),
                    f"{prefix}.2.depthwise.weight")
        _same_shape(pointwise, (head_channels, head_channels, 1, 1),
                    f"{prefix}.2.pointwise.weight")
        _same_shape(output, (1, head_channels, 1, 1), f"{prefix}.4.weight")
        _same_shape(head_fc1, (squeeze_channels, head_channels, 1, 1),
                    f"{prefix}.1.fc1.weight")
        _same_shape(head_fc2, (head_channels, squeeze_channels, 1, 1),
                    f"{prefix}.1.fc2.weight")
        if head_channels != neck_channels:
            raise ValueError(
                f"FFSCN {prefix} expects {head_channels} channels but the "
                f"neck produces {neck_channels}")
        head_shapes.append((head_channels, squeeze_channels))

    feature_indices = sorted({
        int(match.group(1)) for key in keys
        if (match := FEATURE_PATTERN.match(key))})
    if feature_indices != list(range(down_nums + 10)):
        raise ValueError(
            "FFSCN backbone feature blocks do not match down_nums="
            f"{down_nums}: {feature_indices}")
    first = _tensor(state, "backbone.features.0.0.weight")
    _same_shape(first, (16, 1, 3, 3), "backbone.features.0.0.weight")
    expected_channels = (24, 40, 112) + (80,) * (down_nums - 5)
    if backbone_out_channels != expected_channels:
        raise ValueError(
            "FFSCN backbone output channels differ from the supported "
            f"layout: {backbone_out_channels} != {expected_channels}")

    return FfscnArchitecture(
        down_nums=down_nums,
        levels=levels,
        neck_channels=neck_channels,
        squeeze_channels=squeeze_channels,
        head_channels=head_shapes[0][0],
        backbone_out_channels=backbone_out_channels,
        feature_count=len(feature_indices),
    )


def build_ffscn(architecture: FfscnArchitecture) -> FfscnEpoch1200:
    """Build the independent graph with the detected width/depth."""
    return FfscnEpoch1200(
        architecture.down_nums,
        neck_channels=architecture.neck_channels,
        squeeze_channels=architecture.squeeze_channels)


def _identity(path: Path, meta: dict, architecture: FfscnArchitecture,
              model: nn.Module) -> dict:
    return {
        "path": str(path.resolve()),
        "sha256": meta["sha256"],
        "bytes": meta["bytes"],
        "stateFormat": meta["format"],
        "wrapperKey": meta["wrapperKey"],
        "strippedModulePrefix": meta["strippedModulePrefix"],
        "frozenEpoch1200": meta["sha256"] == CHECKPOINT_SHA256,
        "parameterCount": sum(parameter.numel()
                              for parameter in model.parameters()),
        "architecture": architecture.as_dict(),
    }


def load_ffscn_for_conversion(
        path: Path) -> tuple[FfscnEpoch1200, FfscnArchitecture, dict]:
    """Read a checkpoint, detect the variant, and require a strict load.

    The checkpoint SHA-256 is recorded, not compared with the frozen
    epoch-1200 asset. Legacy module state still validates stride, padding and
    normalization fields against the independent graph.
    """
    resolved = Path(path)
    state, meta = checkpoint_payload(resolved, verify_frozen=False)
    architecture = detect_architecture(state)
    model = build_ffscn(architecture)
    try:
        model.load_state_dict(state, strict=True)
    except RuntimeError as error:
        raise ValueError(
            f"Checkpoint tensors do not match the detected FFSCN structure "
            f"(down_nums={architecture.down_nums}): {error}") from error
    if meta["format"] == "legacy-module":
        # Re-read only for parameter-free operator choices that a state dict
        # cannot carry. Plain state dicts have no stored module to inspect.
        checkpoint_payload(resolved, model, verify_frozen=False)
    model.eval()
    return model, architecture, _identity(resolved, meta, architecture, model)


def inspect_checkpoint(path: Path) -> dict:
    """Load and validate without building ONNX or touching CUDA/TensorRT."""
    model, architecture, identity = load_ffscn_for_conversion(path)
    del model
    return {
        "schema": SCHEMA,
        "checkpoint": identity,
    }


def format_json(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"
