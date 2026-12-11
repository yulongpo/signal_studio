"""Compare a standalone C++ run with the saved Python reference."""

import argparse
import json
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

TOLERANCE = np.array([3000, 3000, 60_000_000 / 131_072, 60_000_000 / 131_072, 0.001, 0.001])


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def coarse_tracks(records):
    return [{**record, "observation": [*record["observation"][:2], *record["coarseObservationBandHz"]],
             "refineStatus": "unrefined"} for record in records]


def flatten(records, kind):
    result = []
    for record in records:
        segments = record["segments"]
        if kind == "activity":
            bounds = segments
        elif kind == "preFusion" or not segments:
            bounds = [record["observation"]]
        else:
            bounds = []
        for i, item in enumerate(bounds):
            result.append({
                "id": f'{record["recordId"]}/{i}', "bounds": item,
                "scoreMean": record["scoreMean"], "scoreMax": record["scoreMax"],
                "status": record["refineStatus"],
            })
    return result


def compare_rows(a, b):
    if not a or not b:
        return {"pass": not a and not b, "matched": 0, "cppOnly": a, "pythonOnly": b}
    matrix = lambda rows: np.array(
        [item["bounds"] + [item["scoreMean"], item["scoreMax"]] for item in rows], dtype=np.float64
    )
    cpp, python = matrix(a), matrix(b)
    delta = np.abs(cpp[:, None] - python[None, :])
    absent_in_both = np.isnan(cpp[:, None]) & np.isnan(python[None, :])
    compared = np.where(absent_in_both, 0, np.nan_to_num(delta, nan=np.inf))
    same_status = np.equal.outer([r["status"] for r in a], [r["status"] for r in b])
    valid = np.all(compared <= TOLERANCE, axis=-1) & same_status
    cost = np.where(valid, np.mean(compared / TOLERANCE, axis=-1), len(a) + len(b) + 1)
    first, second = linear_sum_assignment(cost)
    matches = [(i, j) for i, j in zip(first.tolist(), second.tolist(), strict=True) if valid[i, j]]
    matched_cpp, matched_py = {i for i, _ in matches}, {j for _, j in matches}
    maximum = [
        float(max((compared[i, j, k] for i, j in matches), default=0))
        for k in range(TOLERANCE.size)
    ]
    return {
        "pass": len(matches) == len(a) == len(b),
        "matched": len(matches),
        "maxErrors": dict(zip(
            ["startSamples", "endSamples", "lowerHz", "upperHz", "scoreMean", "scoreMax"], maximum,
            strict=True,
        )),
        "matches": [{"cpp": a[i]["id"], "python": b[j]["id"]} for i, j in matches],
        "matchedWithoutScore": sum(a[i]["scoreMean"] is None for i, _ in matches),
        "cppOnly": [row for i, row in enumerate(a) if i not in matched_cpp],
        "pythonOnly": [row for j, row in enumerate(b) if j not in matched_py],
    }


def compare(cpp_dir, python_dir):
    cpp, python = (read(p / "result.json") for p in (cpp_dir, python_dir))
    keys = (
        "sliceSha256", "sampleRateHz", "samples", "centerFrequencyHz", "onnxSha256", "profileId",
        "windows", "frames", "batchSizes", "parameters", "sampleEnergyMode", "spectrumMode",
    )
    mismatches = [key for key in keys if cpp[key] != python[key]]
    if cpp.get("bandwidthMode", "refined") != python.get("bandwidthMode", "refined"):
        mismatches.append("bandwidthMode")
    if mismatches or cpp["windows"] != 199:
        raise ValueError(f"Different input or configuration: {mismatches}")
    cpp_heads = np.fromfile(cpp_dir / "heads.f32", dtype="<f4").reshape(199, 3, 32768)
    python_evidence = python_dir if (python_dir / "heads.npy").is_file() else python_dir.parent
    python_heads = np.load(python_evidence / "heads.npy", mmap_mode="r", allow_pickle=False)
    delta = np.abs(cpp_heads - python_heads)
    head_checks = {}
    for i, name in enumerate(("hm", "bw", "off")):
        atol = 1e-4 if name == "bw" else 1e-3
        thresholds = atol + 1e-3 * np.abs(python_heads[:, i])
        strict_count = int(np.count_nonzero(delta[:, i] > thresholds))
        # One bandwidth-head unit represents four input FFT bins. Check that
        # width error stays within one input bin, then check both decoded edges.
        tolerance = 0.25 if name == "bw" else thresholds
        exceeds = int(np.count_nonzero(delta[:, i] > tolerance))
        report = {
            "pass": exceeds == 0, "maxAbs": float(delta[:, i].max()),
            "outsideTolerance": exceeds, "outsideNumericalDiagnostic": strict_count,
        }
        if name == "bw":
            report["maxWidthErrorBins"] = 4 * report["maxAbs"]
        head_checks[name] = report
    candidate_differences = []
    windows = [read(folder / "windows.json") for folder in (cpp_dir, python_evidence)]
    if any(len(group) != 199 for group in windows):
        raise ValueError("Missing window evidence")
    for c, p in zip(*windows, strict=True):
        key = c["windowId"]
        if key != p["windowId"] or c["firstFrame"] != p["firstFrame"]:
            raise ValueError("Different window identities")
        left, right = ({v["peakIndex"]: v for v in window["candidates"]} for window in (c, p))
        off = [
            peak for peak in left.keys() & right.keys()
            if any(abs(left[peak][edge] - right[peak][edge]) > tolerance
                   for edge, tolerance in (("lowerBin", 1), ("upperBin", 1), ("score", 0.001)))
        ]
        if left.keys() != right.keys() or off:
            candidate_differences.append({
                "window": key, "cppOnly": sorted(left.keys() - right.keys()),
                "pythonOnly": sorted(right.keys() - left.keys()), "differentBoundsOrScore": sorted(off),
            })
    groups = {
        kind: compare_rows(flatten(cpp["records"], kind), flatten(python["records"], kind))
        for kind in ("activity", "observation")
    }
    cpp_tracks, python_tracks = (read(folder / "pre-fusion.json") for folder in (cpp_dir, python_dir))
    groups["preFusion"] = compare_rows(flatten(cpp_tracks, "preFusion"), flatten(python_tracks, "preFusion"))
    coarse_result = python_evidence / "coarse-only.json"
    if coarse_result.is_file():
        coarse = read(coarse_result)
        if any(coarse[key] != cpp[key] for key in keys) or coarse["bandwidthMode"] != "coarse-only":
            raise ValueError("The coarse output uses different input or configuration")
        groups["coarse"] = compare_rows(flatten(coarse_tracks(cpp_tracks), "preFusion"),
                                        flatten(coarse["records"], "preFusion"))
    return {
        "pass": not candidate_differences and all(v["pass"] for v in head_checks.values())
        and all(v["pass"] for v in groups.values()),
        "windows": cpp["windows"], "sampleRateHz": cpp["sampleRateHz"], "sampleCount": cpp["samples"],
        "modelSha256": cpp["onnxSha256"], "inputSha256": cpp["sliceSha256"],
        "cppRecords": len(cpp["records"]), "pythonRecords": len(python["records"]),
        "cppRuntime": cpp["runtime"], "pythonRuntime": python.get("runtime") or python["gpu"],
        "cppCompiler": cpp["compilerMsvcFullVersion"],
        "cppSeconds": cpp["seconds"], "pythonSeconds": python["seconds"],
        "heads": head_checks, "candidateDifferences": candidate_differences, **groups,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cpp", type=Path, required=True)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = compare(args.cpp, args.python)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    for key in ("coarse", "activity", "observation", "preFusion"):
        if key in result:
            print(f"{key}: {result[key]['matched']} matched, pass={result[key]['pass']}")
    print(f"Parity passed: {result['pass']}")
    raise SystemExit(0 if result["pass"] else 1)
