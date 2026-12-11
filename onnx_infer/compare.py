"""Compare the standalone GPU results to a completed Signal Studio project."""

import argparse
import json
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

from config import (
    BIN_HZ, COUNT, ENGINE_SHA, FS, ONNX_SHA, PARAMETERS, PROFILE_ID, WINDOWS,
    read_json, write_json,
)
from run import export_csv
from spectrum import WINDOW_STARTS

MAX_SAMPLES = 3000
MAX_SCORE = 0.001


def native_range(item):
    return [int(item["start"]), int(item["end"]), item["lowerHz"], item["upperHz"]]


def native_records(publication):
    result = []
    for record in publication["records"]:
        annotation = record["annotation"]
        origin = annotation["originEvidence"]
        row = {
            "recordId": annotation["id"], "observation": native_range(annotation["observation"]),
            "segments": [native_range(s["range"]) for s in annotation["segments"]],
            "refineStatus": origin["refineStatus"].lower(),
            "refineMethod": origin["refineMethod"].lower(),
            "fallbackReason": origin["fallbackReason"],
            "scoreMean": origin["scoreMean"], "scoreMax": origin["scoreMax"],
        }
        result.append(row)
    return result


def native_parents(publication):
    parents = []
    for entry in publication["records"]:
        annotation = entry["annotation"]
        fields = json.loads(annotation["originEvidence"]["originalFieldsJson"])
        fusion = fields.get("refinedFusion")
        members = fusion["parents"] if fusion else [annotation]
        parents.extend({"annotation": value} for value in members)
    return native_records({"records": parents})


def rows(records):
    groups = {"activity": [], "observation": []}
    for record in records:
        kind = "activity" if record["segments"] else "observation"
        for ordinal, bounds in enumerate(record["segments"] or [record["observation"]]):
            groups[kind].append({
                "id": f'{record["recordId"]}/{ordinal}', "bounds": bounds,
                "scoreMean": record["scoreMean"], "scoreMax": record["scoreMax"],
                "refineStatus": record["refineStatus"], "fallbackReason": record["fallbackReason"],
            })
    return groups


def observation_rows(records):
    return [
        {"id": record["recordId"], "bounds": record["observation"],
         **{key: record[key] for key in ("scoreMean", "scoreMax", "refineStatus", "fallbackReason")}}
        for record in records
    ]


def score_difference(a, b, key):
    left = np.array([row[key] for row in a], dtype=np.float64)
    right = np.array([row[key] for row in b], dtype=np.float64)
    both_absent = np.isnan(left[:, None]) & np.isnan(right[None, :])
    difference = np.abs(left[:, None] - right[None, :])
    return difference, both_absent | (difference <= MAX_SCORE)


def compare_rows(py, trt):
    if not py or not trt:
        return {
            "passed": not py and not trt, "pythonCount": len(py), "softwareCount": len(trt),
            "matches": [], "pythonOnly": py, "softwareOnly": trt,
        }
    a = np.array([item["bounds"] for item in py], dtype=np.float64)
    b = np.array([item["bounds"] for item in trt], dtype=np.float64)
    errors = np.abs(a[:, None, :] - b[None, :, :])
    limit = np.array([MAX_SAMPLES, MAX_SAMPLES, BIN_HZ, BIN_HZ])
    normalized = errors / limit
    within_geo = np.all(normalized <= 1, axis=-1)
    mean_diff, mean_ok = score_difference(py, trt, "scoreMean")
    max_diff, max_ok = score_difference(py, trt, "scoreMax")
    status_ok = np.equal.outer([r["refineStatus"] for r in py], [r["refineStatus"] for r in trt])
    good = within_geo & status_ok & mean_ok & max_ok
    # Invalid edges cost more than all valid edges combined, so the assignment
    # maximizes the number of valid matches before preferring smaller errors.
    distance = normalized.mean(axis=-1)
    cost = np.where(good, distance, len(py) + len(trt) + np.minimum(distance, 100))
    first, second = linear_sum_assignment(cost)
    matches, deviations = [], []
    used_py, used_trt = set(), set()
    for i, j in zip(first.tolist(), second.tolist(), strict=True):
        pair = {
            "python": py[i]["id"], "software": trt[j]["id"],
            "startSamples": int(errors[i, j, 0]), "endSamples": int(errors[i, j, 1]),
            "lowerHz": float(errors[i, j, 2]), "upperHz": float(errors[i, j, 3]),
            "scoreMean": float(mean_diff[i, j]) if np.isfinite(mean_diff[i, j]) else None,
            "scoreMax": float(max_diff[i, j]) if np.isfinite(max_diff[i, j]) else None,
            "scorePresenceMatch": (py[i]["scoreMean"] is None) == (trt[j]["scoreMean"] is None)
            and (py[i]["scoreMax"] is None) == (trt[j]["scoreMax"] is None),
            "statusMatch": bool(status_ok[i, j]),
        }
        if good[i, j]:
            matches.append(pair)
            used_py.add(i)
            used_trt.add(j)
        elif within_geo[i, j] or distance[i, j] <= 10:
            deviations.append(pair)
    keys = ("startSamples", "endSamples", "lowerHz", "upperHz", "scoreMean", "scoreMax")
    return {
        "passed": len(matches) == len(py) == len(trt), "pythonCount": len(py),
        "softwareCount": len(trt), "matches": matches,
        "maxMatchedErrors": {
            key: max((item[key] for item in matches if item[key] is not None), default=None)
            for key in keys
        },
        "matchedWithoutScore": sum(item["scoreMean"] is None for item in matches),
        "pythonOnly": [row for i, row in enumerate(py) if i not in used_py],
        "softwareOnly": [row for i, row in enumerate(trt) if i not in used_trt],
        "nearbyDeviations": deviations,
    }


def inspect_windows(python_dir, software_dir):
    manifests = list(software_dir.glob("benchmark.ssproj.assets/*/detections/*/manifest.json"))
    if len(manifests) != 1:
        raise ValueError("Expected one baseline detection manifest")
    manifest = manifests[0]
    asset_root = manifest.parents[2]
    raw = np.load(python_dir / "heads.npy", mmap_mode="r", allow_pickle=False)
    windows = read_json(python_dir / "windows.json")
    max_errors = np.zeros(3)
    seen = set()
    candidate_differences = []
    first_window = None
    for entry in read_json(manifest)["chunks"]:
        chunk = read_json(asset_root / entry["relativePath"])
        for mapping, native in zip(chunk["mappings"], chunk["results"]):
            i = int(mapping["windowId"])
            target = windows[i]
            if i in seen or target["windowId"] != i or int(mapping["firstFrameIndex"]) != WINDOW_STARTS[i]:
                raise ValueError("Signal Studio window mapping differs from the software profile")
            seen.add(i)
            evidence = mapping["headEvidence"]
            width = raw.shape[-1]
            tensor = np.fromfile(asset_root / evidence["path"], dtype="<f4").reshape(3, width)
            delta = np.max(np.abs(tensor - raw[i]), axis=1).astype(float)
            max_errors = np.maximum(max_errors, delta)
            if i == 0:
                first_window = {"maxHeadError": delta.tolist(), "nativeMeanDb": mapping["normalizationMeanDb"],
                                "nativeStdDb": mapping["normalizationStdDb"]}
            a = {int(b["peakIndex"]): b for b in target["candidates"]}
            b = {int(c["peakIndex"]): c for c in native["candidates"]}
            if a.keys() != b.keys():
                candidate_differences.append({
                    "windowId": i, "pythonOnlyPeakIndex": sorted(a.keys() - b.keys()),
                    "softwareOnlyPeakIndex": sorted(b.keys() - a.keys()),
                    "maxHeadError": delta.tolist(),
                })
    if seen != set(range(WINDOWS)):
        raise ValueError("Missing native head evidence in one or more windows")
    return {
        "windowsCompared": len(seen), "headOrder": ["hm", "bw", "off"],
        "maxHeadError": max_errors.tolist(), "firstWindow": first_window,
        "candidatePeakDifferences": candidate_differences,
    }


def compare(python_dir, native_parent, output):
    software_dir = native_parent / "software"
    software = read_json(software_dir / "measurement.json")
    source = read_json(native_parent / "input.json")
    python = read_json(python_dir / "result.json")
    request = software["run"]["request"]
    if not all((
        software["pass"], software["formalCommitPerformed"], software["formalProjectReopened"],
        int(software["run"]["completedWindows"]) == python["windows"] == WINDOWS,
        int(software["run"]["eligibleWindows"]) == WINDOWS,
        request["sourceIdentity"]["sampleRateHz"] == python["sampleRateHz"] == source["sampleRateHz"] == FS,
        int(request["sourceIdentity"]["physicalSamples"]) == python["samples"] == source["samples"] == COUNT,
        request["parameters"] == python["parameters"] == PARAMETERS,
        request["modelSha256"] == ENGINE_SHA, python["onnxSha256"] == ONNX_SHA,
        request["profile"]["id"] == python["profileId"] == PROFILE_ID,
        request["sampleEnergyMode"] == 1, python["sampleEnergyMode"] == "Auto",
        python["sliceSha256"] == source["sliceSha256"],
        python["gpu"]["provider"] == "CUDAExecutionProvider",
    )):
        raise ValueError("Baseline completion, input, runtime or configuration does not match")
    publication = read_json(software_dir / "publication.json")
    software_records = native_records(publication)
    py_rows, software_rows = rows(python["records"]), rows(software_records)
    groups = {key: compare_rows(py_rows[key], software_rows[key]) for key in py_rows}
    pre_fusion = compare_rows(
        observation_rows(read_json(python_dir / "pre-fusion.json")),
        observation_rows(native_parents(publication)),
    )
    window_report = inspect_windows(python_dir, software_dir)
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "software-results.json", software_records)
    export_csv(output / "software-results.csv", software_records)
    result = {
        "passed": all(group["passed"] for group in groups.values()) and pre_fusion["passed"],
        "sampleRateHz": FS, "samples": COUNT, "windows": WINDOWS,
        "parameters": PARAMETERS, "profileId": PROFILE_ID,
        "sliceSha256": source["sliceSha256"], "onnxSha256": ONNX_SHA, "engineSha256": ENGINE_SHA,
        "pythonRecords": len(python["records"]), "softwareRecords": len(software_records),
        "activity": groups["activity"], "observation": groups["observation"],
        "preFusion": pre_fusion,
        "recordsWithoutScore": {
            "python": sum(record["scoreMean"] is None for record in python["records"]),
            "software": sum(record["scoreMean"] is None for record in software_records),
        },
        "tolerances": {"samples": MAX_SAMPLES, "frequencyHz": BIN_HZ, "score": MAX_SCORE},
        "pythonSeconds": python["seconds"], "pythonGpu": python["gpu"],
        "softwareElapsedMs": software["elapsedMs"], "softwareReopened": True,
        "softwareTensorRtInference": software["run"].get("performance", {}).get("tensorRtInference"),
        "windowsDiagnostic": window_report,
    }
    write_json(output / "comparison.json", result)
    print(f'Parity {"PASS" if result["passed"] else "FAIL"}: {output / "comparison.json"}')
    for key, group in groups.items():
        print(f'{key}: {len(group["matches"])} matched, Python {group["pythonCount"]}, software {group["softwareCount"]}')
    print(f'pre-fusion: {len(pre_fusion["matches"])} tracks matched')
    return result["passed"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    raise SystemExit(0 if compare(args.python, args.reference, args.output) else 1)
