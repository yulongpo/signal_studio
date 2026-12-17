"""Compare cold-cache representations of a continuous little-endian FP32 STFT matrix."""

import argparse
import json
from pathlib import Path
import platform
import sys
from time import perf_counter_ns
import zlib

import numpy as np


FP32 = np.dtype("<f4")
POWER_FLOOR = 1e-20
CHUNK_BYTES = 1024 * 1024
ZLIB_LEVEL = 1
POWER_CODES = 65534
COLD_MIN_REDUCTION = 0.30
MAX_DECODE_P95_MS = 16.0


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def load_shape(args):
    dimensions = (args.frames, args.bins)
    report = args.report
    if report is None and all(dimensions):
        return dimensions, None
    if report is None:
        report = args.input.with_name("native-capture-report.json")
    experiment = json.loads(report.read_text(encoding="utf-8-sig"))["cacheExperiment"]
    report_dimensions = tuple(experiment[name] for name in ("frames", "bins"))
    for given, recorded in zip(dimensions, report_dimensions):
        if type(recorded) is not int or recorded < 1:
            raise ValueError("capture report contains an invalid frame or bin count")
        if given is not None and given != recorded:
            raise ValueError("explicit shape disagrees with the capture report")
    return report_dimensions, report


def encode_lossless(source):
    source_bytes = memoryview(source).cast("B")
    return tuple(
        zlib.compress(source_bytes[start:start + CHUNK_BYTES], level=ZLIB_LEVEL)
        for start in range(0, len(source_bytes), CHUNK_BYTES)
    )


def decode_lossless(encoded, shape):
    active = np.empty(shape, dtype=FP32)
    destination = memoryview(active).cast("B")
    position = 0
    for block in encoded:
        restored = zlib.decompress(block)
        destination[position:position + len(restored)] = restored
        position += len(restored)
    if position != len(destination):
        raise ValueError("incorrect size after zlib decoding")
    return active


def encode_db16(source):
    codes = np.zeros(source.shape, dtype="<u2")
    scales = np.zeros((source.shape[0], 2), dtype="<f8")
    for frame, output, scale in zip(source, codes, scales):
        positive = frame > 0
        if not positive.any():
            continue
        db = 10 * np.log10(frame[positive].astype(np.float64))
        origin = db.min()
        step = (db.max() - origin) / POWER_CODES
        scale[:] = origin, step
        # Zero is exact. Positive values use the remaining 65535 codes.
        output[positive] = 1 if step == 0 else 1 + np.rint((db - origin) / step).astype(np.uint16)
    return codes, scales


def decode_db16(encoded, shape):
    codes, scales = encoded
    active = np.zeros(shape, dtype=FP32)
    maximum = np.finfo(FP32).max
    for code, (origin, step), frame in zip(codes, scales, active):
        positive = code > 0
        db = origin + (code[positive].astype(np.float64) - 1) * step
        frame[positive] = np.minimum(np.power(10.0, db / 10), maximum)
    return active


def distribution(values):
    median, p95 = np.quantile(values, (0.50, 0.95))
    return {"p50": float(median), "p95": float(p95), "max": float(np.max(values))}


def power_db(values, floor=POWER_FLOOR):
    db = np.asarray(values, dtype=np.float64).copy()
    np.maximum(db, floor, out=db)
    np.log10(db, out=db)
    db *= 10
    return db


def accuracy(source, active):
    bit_exact = memoryview(source).cast("B") == memoryview(active).cast("B")
    error = np.abs(power_db(source) - power_db(active))
    reference_peak = np.argmax(source, axis=1)
    actual_peak = np.argmax(active, axis=1)
    peak_error = np.abs(power_db(source.max(axis=1)) - power_db(active.max(axis=1)))
    expected_total = source.sum(axis=1, dtype=np.float64)
    actual_total = active.sum(axis=1, dtype=np.float64)
    # On a fixed frequency grid, the same bin width cancels from both ratios.
    total_error = np.abs(power_db(expected_total, np.finfo(np.float64).tiny)
                         - power_db(actual_total, np.finfo(np.float64).tiny))
    total_relative = np.zeros_like(expected_total)
    np.divide(np.abs(expected_total - actual_total) * 100, expected_total,
              out=total_relative, where=expected_total > 0)
    return {
        "bitExact": bit_exact,
        "binAbsoluteErrorDb": distribution(error),
        "peakAbsoluteErrorDb": distribution(peak_error),
        "peakBinShift": distribution(np.abs(reference_peak - actual_peak)),
        "framesWithChangedPeakBin": int(np.count_nonzero(reference_peak != actual_peak)),
        "integratedPowerAbsoluteErrorDb": distribution(total_error),
        "integratedPowerRelativeErrorPercent": distribution(total_relative),
    }


def measure(source, encode, decode, repeats):
    encode_times = []
    revisit_times = []
    encoded = encode(source)
    active = decode(encoded, source.shape)
    for _ in range(repeats):
        started = perf_counter_ns()
        encoded = encode(source)
        encoded_at = perf_counter_ns()
        active = decode(encoded, source.shape)
        restored_at = perf_counter_ns()
        encode_times.append((encoded_at - started) / 1e6)
        revisit_times.append((restored_at - encoded_at) / 1e6)

    parts = encoded if isinstance(encoded, tuple) else (encoded,)
    payload_bytes = sum(part.nbytes if isinstance(part, np.ndarray) else len(part)
                        for part in parts)
    held_bytes = sum(sys.getsizeof(part) for part in parts)
    if isinstance(encoded, tuple):
        held_bytes += sys.getsizeof(encoded)
    revisit = distribution(revisit_times)
    return {
        "encodedPayloadBytes": payload_bytes,
        "approxHeldBytes": held_bytes,
        "encodeMs": distribution(encode_times),
        "decodeMs": revisit,
        "coldRevisitMs": revisit,
        "accuracy": accuracy(source, active),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="linear-power.f32 export")
    parser.add_argument("--frames", type=positive_int)
    parser.add_argument("--bins", type=positive_int)
    parser.add_argument("--report", type=Path,
                        help="native report with cacheExperiment.frames/bins; defaults to its sibling")
    parser.add_argument("--output", required=True, type=Path, help="output JSON report")
    parser.add_argument("--repeats", type=positive_int, default=12)
    args = parser.parse_args()
    try:
        shape, report = load_shape(args)
        output = args.output.resolve()
        if output == args.input.resolve() or (report and output == report.resolve()):
            raise ValueError("output must be distinct from the input data and capture report")
        expected_bytes = shape[0] * shape[1] * FP32.itemsize
        if args.input.stat().st_size != expected_bytes:
            raise ValueError(f"FP32 input size does not match {shape[0]} frames × {shape[1]} bins "
                             f"({expected_bytes} bytes)")
        data = args.input.read_bytes()
        source = np.frombuffer(data, dtype=FP32).reshape(shape)
        if not np.isfinite(source).all() or np.any(source < 0):
            raise ValueError("input must contain finite non-negative linear power")
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))

    fp32 = measure(source, lambda array: array.tobytes(),
                   lambda encoded, dimensions: np.frombuffer(encoded, dtype=FP32).reshape(dimensions).copy(),
                   args.repeats)
    lossless = measure(source, encode_lossless, decode_lossless, args.repeats)
    quantized = measure(source, encode_db16, decode_db16, args.repeats)
    for case in (fp32, lossless, quantized):
        case["heldByteReductionFraction"] = 1 - case["approxHeldBytes"] / fp32["approxHeldBytes"]
    lossless_gate = {
        "bitExact": lossless["accuracy"]["bitExact"],
        "meetsSizeReduction": lossless["heldByteReductionFraction"] >= COLD_MIN_REDUCTION,
        "meetsDecodeP95": lossless["decodeMs"]["p95"] <= MAX_DECODE_P95_MS,
    }
    result = {
        "input": str(args.input.resolve()),
        "captureReport": str(report.resolve()) if report else None,
        "frames": shape[0],
        "bins": shape[1],
        "inputBytes": expected_bytes,
        "trialsPerRepresentation": args.repeats,
        "environment": {
            "python": platform.python_version(),
            "numpy": np.__version__,
            "zlib": zlib.ZLIB_RUNTIME_VERSION,
        },
        "method": {
            "size": "Encoded container and owned payload in Python; shared spectral metadata is excluded.",
            "timing": "One untimed warm-up per case. Decode and cold revisit measure restoration to "
                      "an owning FP32 matrix from an encoded snapshot already in memory.",
            "binDbFloor": POWER_FLOOR,
            "peakTieRule": "First maximum bin.",
        },
        "fp32": fp32,
        "zlibChunks": {"chunkBytes": CHUNK_BYTES, "level": ZLIB_LEVEL, **lossless},
        "frameDb16": {"experimental": True, "zeroCode": 0, **quantized},
        "losslessGate": {
            "minimumHeldByteReductionFraction": COLD_MIN_REDUCTION,
            "maximumDecodeP95Ms": MAX_DECODE_P95_MS,
            **lossless_gate,
            "offlineChecksPassed": all(lossless_gate.values()),
            "nativeRevisit": "Requires separate native harness validation.",
        },
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                      encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
