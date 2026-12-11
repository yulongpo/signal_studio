"""Shared settings for the standalone run and the Signal Studio reference."""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOFTWARE = ROOT / "out/vs2026-qt611-release_bin"
TASK = ROOT / "out/tasks/onnx-infer"
DAT = Path(
    "D:/project/HY_交付/HYSignalGen_Windows/data/"
    "IQ_Fs59999999_Bw5999999920260707201237.dat"
)
ONNX = Path("D:/project/HY/01RadioAI/ffscn_model/ffscn_d13_t10_f131072.onnx")
if (ROOT / "models" / ONNX.name).is_file():
    ONNX = ROOT / "models" / ONNX.name
CUDA_DLLS = ROOT / "runtime/cuda"
if not CUDA_DLLS.is_dir():
    CUDA_DLLS = Path.home() / "AppData/Roaming/Python/Python313/site-packages/torch/lib"
PROFILE_ID = "ffscn-hy-131072-v1"
ONNX_SHA = "d02109da7aa4ade0aa1e9bc0e20f755b7b63a6f11442c1920303014a2ba6a918"
ENGINE_SHA = "3c481a4bb30595fa8e1f638aabd1ee45f4f954e5b93a40d5cf571831458aeb41"
FS = COUNT = 60_000_000
BYTE_COUNT = COUNT * 4
FFT = 131_072
HOP = 60_000
FRAMES = 10
STEP = 5
WINDOWS = 199
BIN_HZ = FS / FFT
LOWER_HZ = -FS / 2
UPPER_HZ = FS / 2
PARAMETERS = {
    "scoreThreshold": 0.2,
    "nmsIou": 0.3,
    "topK": 200,
    "bandwidthMarginDb": 4,
    "timeStrategy": "sample",
    "splitBursts": True,
    "sampleEdgeRatio": 0.6,
    "smoothSeconds": 0.001,
    "minOnSeconds": 0.001,
    "minOffSeconds": 0.001,
    "batchSize": 2,
    "minHits": 1,
    "maxMiss": 1,
    "mergeFrequencyHz": 0,
    "coarseSplitGapSeconds": 0.02,
    "coarseMinBurstSeconds": 0.01,
}
PROFILE = {
    "id": PROFILE_ID,
    "version": 1,
    "name": "FFSCN 13阶 · 131072",
    "status": "HY 131072 / down_nums=13",
    "backend": "TensorRt",
    "fftSize": FFT,
    "modelFrames": FRAMES,
    "modelHopFrames": STEP,
    "hopSeconds": 0.001,
    "maximumPsdOnly": False,
    "supportsReal": False,
}


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
        encoding="utf-8",
    )
