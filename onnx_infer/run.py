"""Run one second of 60 MHz DAT through the standalone FFSCN detector."""

import argparse
import csv
from dataclasses import replace
import hashlib
from pathlib import Path
import shutil
import subprocess
from time import perf_counter

import numpy as np

from config import (
    BYTE_COUNT, COUNT, CUDA_DLLS, DAT, FS, HOP, ONNX, ONNX_SHA, PARAMETERS,
    PROFILE, PROFILE_ID, WINDOWS, sha256, write_json,
)
from gpu import infer
from refinement import fuse_events, refine_track
from spectrum import WINDOW_STARTS, read_iq, stft, validate_grid
from tracking import decode, frequency_refine, track_candidates, with_coarse_bandwidth


def range_fields(values):
    start, end, low, high = values
    return {
        "startSample": start, "endSample": end, "startSeconds": start / FS,
        "endSeconds": end / FS, "lowerHz": low, "upperHz": high,
    }


def export_csv(path, records):
    fields = [
        "recordId", "kind", "startSample", "endSample", "startSeconds", "endSeconds",
        "lowerHz", "upperHz", "scoreMean", "scoreMax", "refineStatus", "fallbackReason",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for record in records:
            base = {key: record[key] for key in fields if key in record}
            segments = record["segments"]
            for values in segments or [record["observation"]]:
                writer.writerow({
                    **base, **range_fields(values),
                    "kind": "activity" if segments else "observation",
                })


def refine_mode(tracks, raw_bands, iq, spectra, mode, output, metadata, preprocessing_seconds):
    started = perf_counter()
    refined = []
    print(f"{mode}: refining {len(tracks)} tracks on CPU", flush=True)
    for index, (track, coarse_band) in enumerate(zip(tracks, raw_bands, strict=True)):
        if mode == "coarse":
            track = replace(track, frequency=with_coarse_bandwidth(coarse_band, track.frequency))
        row = refine_track(track, iq, spectra, coarse_band)
        row["recordId"] = f"track-{index + 1}"
        refined.append(row)
        if (index + 1) % 20 == 0:
            print(f"{mode}: refined {index + 1}/{len(tracks)} tracks", flush=True)
    write_json(output / "pre-fusion.json", refined)
    records = fuse_events(refined, preserve_bandwidth=mode == "coarse")
    for index, record in enumerate(records):
        record["recordId"] = f"onnx-{index + 1}"
    export_csv(output / "result.csv", records)
    elapsed = perf_counter() - started
    write_json(output / "result.json", {
        **metadata, "bandwidthMode": mode, "records": records,
        "seconds": {
            **metadata["seconds"], "timeRefinementAndFusion": elapsed,
            "total": preprocessing_seconds + elapsed,
        },
    })
    print(f"{mode}: published {len(records)} records to {output}", flush=True)


def run(source, model, dlls, output, device="auto", mode="coarse"):
    validate_grid()
    if sha256(model) != ONNX_SHA:
        raise ValueError("The ONNX file differs from the active FFSCN model")
    started = perf_counter()
    output.mkdir(parents=True, exist_ok=False)
    iq = read_iq(source)
    data_hash = hashlib.sha256(memoryview(iq).cast("B")).hexdigest()
    print("Computing 1000 CPU STFT frames", flush=True)
    spectra = stft(iq)
    after_stft = perf_counter()
    heads, runtime = infer(spectra, model, dlls, output, device)
    after_forward = perf_counter()
    np.save(output / "heads.npy", heads, allow_pickle=False)
    candidates = [decode(member) for member in heads]
    write_json(output / "windows.json", [
        {
            "windowId": index, "firstFrame": start,
            "candidates": [
                {"lowerBin": band.low, "upperBin": band.high, "score": band.score, "peakIndex": band.peak}
                for band in bands
            ],
        }
        for index, (start, bands) in enumerate(zip(WINDOW_STARTS, candidates, strict=True))
    ])
    tracks = track_candidates(candidates)
    raw_bands = [track.frequency for track in tracks]
    global_floor = frequency_refine(spectra, tracks)
    after_frequency = perf_counter()
    metadata = {
        "source": str(source), "sliceSha256": data_hash, "sampleRateHz": FS,
        "samples": COUNT, "bytes": BYTE_COUNT, "centerFrequencyHz": 0,
        "model": str(model), "onnxSha256": ONNX_SHA, "profileId": PROFILE_ID,
        "profile": PROFILE, "parameters": PARAMETERS, "sampleEnergyMode": "Auto",
        "spectrumMode": "ModelDefault", "frames": COUNT // HOP, "windows": WINDOWS,
        "batchSizes": [2] * (WINDOWS // 2) + [1],
        "globalNoiseFloorDb": global_floor, "runtime": runtime, "gpu": runtime,
        "seconds": {
            "stageStft": after_stft - started, "onnxStage": after_forward - after_stft,
            "trackingAndFrequency": after_frequency - after_forward,
        },
    }
    devices = subprocess.run(
        ["nvidia-smi", "--query-gpu=index,name,driver_version", "--format=csv,noheader"],
        capture_output=True, text=True, check=False,
    ) if shutil.which("nvidia-smi") else None
    if devices and devices.returncode == 0:
        runtime["devices"] = devices.stdout.splitlines()
    coarse = []
    for index, (track, band) in enumerate(zip(tracks, raw_bands, strict=True)):
        scores = track.scores
        coarse.append({
            "recordId": f"track-{index + 1}", "observation": (*track.nominal, *band),
            "coarseObservationBandHz": band, "segments": [],
            "scoreMean": sum(scores.values()) / len(scores), "scoreMax": max(scores.values()),
            "refineStatus": "unrefined", "fallbackReason": "",
        })
    write_json(output / "coarse-only.json", {**metadata, "bandwidthMode": "coarse-only", "records": coarse})
    export_csv(output / "coarse-only.csv", coarse)
    if mode == "all":
        for variant, directory in (("refined", "refined"), ("coarse", "coarse-bandwidth")):
            branch = output / directory
            branch.mkdir()
            refine_mode(tracks, raw_bands, iq, spectra, variant, branch, metadata, after_frequency - started)
    else:
        refine_mode(tracks, raw_bands, iq, spectra, mode, output, metadata, after_frequency - started)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DAT)
    parser.add_argument("--model", type=Path, default=ONNX)
    parser.add_argument("--cuda-dll-dir", type=Path, default=CUDA_DLLS if CUDA_DLLS.is_dir() else None)
    parser.add_argument("--device", choices=("auto", "cuda", "cpu"), default="auto")
    parser.add_argument("--bandwidth-mode", choices=("coarse", "refined", "all"), default="coarse")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    run(args.input.resolve(), args.model.resolve(),
        args.cuda_dll_dir.resolve() if args.cuda_dll_dir else None, args.output.resolve(),
        args.device, args.bandwidth_mode)
