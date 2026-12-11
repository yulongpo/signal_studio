"""Compare coarse tracks and the two bandwidth-refinement modes on the same IQ."""

import argparse
import csv
import hashlib
import json
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

from compare_reference import read

IOU_THRESHOLD = 0.5


def export_coarse(coarse, output, fs):
    fields = (
        "trackId", "startSample", "endSample", "startMs", "endMs",
        "lowerHz", "upperHz", "centerHz", "bandwidthHz",
    )
    with (output / "coarse-only.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow(fields)
        for track, (start, end, low, high) in enumerate(coarse, 1):
            writer.writerow((
                f"track-{track}", start, end, 1000 * start / fs, 1000 * end / fs,
                low, high, (low + high) / 2, high - low,
            ))


def read_truth(path, fs, count):
    boxes = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = csv.DictReader(stream)
        for row in rows:
            center, width, begin, end = (float(row[key]) for key in ("频率", "带宽", "起始时间", "截至时间"))
            start = max(0, min(count, round(begin * fs)))
            after = max(0, min(count, round(end * fs)))
            if start < after and width > 0:
                boxes.append((start, after, center - width / 2, center + width / 2))
    return boxes


def match(left, right):
    if not left or not right:
        return {"matched": 0, "leftOnly": len(left), "rightOnly": len(right), "meanMatchedIou": None}
    a = np.asarray(left, dtype=np.float64)
    b = np.asarray(right, dtype=np.float64)
    time = np.maximum(0, np.minimum(a[:, None, 1], b[None, :, 1]) - np.maximum(a[:, None, 0], b[None, :, 0]))
    freq = np.maximum(0, np.minimum(a[:, None, 3], b[None, :, 3]) - np.maximum(a[:, None, 2], b[None, :, 2]))
    intersection = time * freq
    areas_a = (a[:, 1] - a[:, 0]) * (a[:, 3] - a[:, 2])
    areas_b = (b[:, 1] - b[:, 0]) * (b[:, 3] - b[:, 2])
    iou = intersection / (areas_a[:, None] + areas_b[None, :] - intersection)
    valid = iou >= IOU_THRESHOLD
    # Prioritize the number of qualifying pairs, then their total IoU.
    costs = np.where(valid, 1 - iou, len(a) + len(b) + 1)
    ia, ib = linear_sum_assignment(costs)
    mask = valid[ia, ib]
    ia, ib = ia[mask], ib[mask]
    count = len(ia)
    timing = np.abs(a[ia, :2] - b[ib, :2]).ravel()
    widths = np.abs((a[ia, 3] - a[ia, 2]) - (b[ib, 3] - b[ib, 2]))
    return {
        "matched": count, "leftOnly": len(a) - count, "rightOnly": len(b) - count,
        "meanMatchedIou": float(np.mean(iou[ia, ib])) if count else None,
        "medianMatchedTimeEdgeErrorSamples": float(np.median(timing)) if count else None,
        "medianMatchedBandwidthErrorHz": float(np.median(widths)) if count else None,
    }


def summary(boxes, fs):
    width = [box[3] - box[2] for box in boxes]
    duration = [(box[1] - box[0]) * 1000 / fs for box in boxes]
    return {
        "boxes": len(boxes),
        "medianBandwidthKHz": float(np.median(width) / 1000) if width else None,
        "medianDurationMs": float(np.median(duration)) if duration else None,
    }


def preserved_width_error(record, stage):
    band = record["coarseObservationBandHz"]
    observation = record["observation"]
    differences = [(observation[3] - observation[2]) - (band[1] - band[0])]
    for box, coarse in zip(record["segments"], record["coarseSegmentBandsHz"], strict=True):
        differences.append((box[3] - box[2]) - (coarse[1] - coarse[0]))
    if any(abs(value) > 1e-7 for value in differences):
        raise ValueError(f'Bandwidth preservation failed at {stage} for {record["recordId"]}')
    return max(map(abs, differences))


def compare(refined, preserved, truth, output):
    original, revised = (read(path / "result.json") for path in (refined, preserved))
    keys = ("sliceSha256", "onnxSha256", "frames", "windows", "parameters", "sampleRateHz", "samples")
    if any(original[key] != revised[key] for key in keys):
        raise ValueError("A/B runs used different inputs or model parameters")
    if original["bandwidthMode"] != "refined" or revised["bandwidthMode"] != "coarse":
        raise ValueError("Expected original refinement and coarse-bandwidth refinement")
    heads_a, heads_b = (np.memmap(path / "heads.f32", mode="r", dtype="<f4") for path in (refined, preserved))
    windows_a, windows_b = (read(path / "windows.json") for path in (refined, preserved))
    if not np.array_equal(heads_a, heads_b) or windows_a != windows_b:
        raise ValueError("A/B runs produced different heads or model-window candidates")

    tracks_a, tracks_b = (read(path / "pre-fusion.json") for path in (refined, preserved))
    coarse = []
    track_rows = []
    changed_original = 0
    for a, b in zip(tracks_a, tracks_b, strict=True):
        raw = a["coarseObservationBandHz"]
        old = a["observation"]
        new = b["observation"]
        if a["recordId"] != b["recordId"] or old[:2] != new[:2] or raw != b["coarseObservationBandHz"]:
            raise ValueError("A/B runs produced different coarse tracks")
        coarse.append([*old[:2], *raw])
        coarse_width, old_width, new_width = raw[1] - raw[0], old[3] - old[2], new[3] - new[2]
        changed_original += abs(old_width - coarse_width) > 1e-7
        track_rows.append([
            a["recordId"], old[0], old[1], *raw, coarse_width, old_width, new_width,
            old_width - coarse_width, new_width - coarse_width,
            len(a["segments"]), len(b["segments"]), a["refineStatus"], b["refineStatus"],
        ])
    max_width_error = max((
        preserved_width_error(record, label)
        for label, group in (("pre-fusion", tracks_b), ("final", revised["records"]))
        for record in group
    ), default=0)
    original_boxes = [box for record in original["records"] for box in record["segments"]]
    revised_boxes = [box for record in revised["records"] for box in record["segments"]]
    boxes = {"coarse": coarse, "refined": original_boxes, "preservedBandwidth": revised_boxes}
    fs = original["sampleRateHz"]
    metrics = {name: summary(group, fs) for name, group in boxes.items()}
    for key, run in (("refined", original), ("preservedBandwidth", revised)):
        metrics[key]["records"] = len(run["records"])
        metrics[key]["observationOnlyRecords"] = sum(not r["segments"] for r in run["records"])
    report = {
        "modelHeadsIdentical": True, "coarseTracksIdentical": True, "windows": original["windows"],
        "modelWindowCandidates": sum(len(window["candidates"]) for window in windows_a),
        "sampleRateHz": fs, "samples": original["samples"], "sliceSha256": original["sliceSha256"],
        "aBand": "refined", "bBand": "coarse", "iouThreshold": IOU_THRESHOLD, "metrics": metrics,
        "coarseTimeMeaning": "tracked model-window observation; no sample-energy time boundaries",
        "originalRefinementTracksWithChangedBandwidth": changed_original,
        "preservedWidthMaxAbsoluteErrorHz": max_width_error,
        "pairs": {
            "coarseVsRefined": match(coarse, original_boxes),
            "coarseVsPreserved": match(coarse, revised_boxes),
            "refinedVsPreserved": match(original_boxes, revised_boxes),
        },
    }
    if truth:
        truth_boxes = read_truth(truth, fs, original["samples"])
        reference = {"path": str(truth), "boxesIntersectingSlice": len(truth_boxes), "metrics": {}}
        for name, group in boxes.items():
            scored = match(group, truth_boxes)
            tp = scored["matched"]
            reference["metrics"][name] = {
                **scored,
                "precision": tp / len(group) if group else 0,
                "recall": tp / len(truth_boxes) if truth_boxes else 0,
                "f1": 2 * tp / (len(group) + len(truth_boxes)) if group or truth_boxes else 0,
            }
        report["truth"] = reference

    output.mkdir(parents=True, exist_ok=False)
    export_coarse(coarse, output, fs)
    with (output / "per-track.csv").open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.writer(stream)
        writer.writerow([
            "trackId", "nominalStartSample", "nominalEndSample", "coarseLowerHz", "coarseUpperHz",
            "coarseBandwidthHz", "originalBandwidthHz", "preservedBandwidthHz",
            "originalWidthChangeHz", "preservedWidthChangeHz",
            "originalSegments", "preservedSegments", "originalStatus", "preservedStatus",
        ])
        writer.writerows(track_rows)
    with (output / "comparison.json").open("w", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    return report, boxes, original


def render_comparison(boxes, result, output):
    from export_detections import display_spectrogram, draw_boxes, font_manager, plt, read_iq

    fs = result["sampleRateHz"]
    iq = read_iq(Path(result["source"]), result["samples"])
    if hashlib.sha256(memoryview(iq).cast("B")).hexdigest() != result["sliceSha256"]:
        raise ValueError("The plotted IQ prefix differs from the A/B input")
    spectra, frame_ms, _ = display_spectrogram(iq, fs)
    view = spectra.reshape(len(spectra), -1, 8).max(axis=2)
    low, high = np.percentile(view[::4, ::4], [8, 99.7])
    font = Path("C:/Windows/Fonts/msyh.ttc")
    if font.is_file():
        font_manager.fontManager.addfont(font)
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=font).get_name()
    plt.rcParams["axes.unicode_minus"] = False
    fig, axes = plt.subplots(1, 3, figsize=(17, 6.5), sharex=True, sharey=True, layout="constrained")
    xlim, ylim = (0, len(iq) * 1000 / fs), (-fs / 2e6, fs / 2e6)
    titles = ("粗检测（名义时间窗）", "原版精修", "精修保留粗带宽")
    for ax, title, group in zip(axes, titles, boxes.values(), strict=True):
        image = ax.imshow(
            view.T, origin="lower", aspect="auto", cmap="magma",
            extent=(0, len(view) * frame_ms, *ylim), vmin=low, vmax=max(high, low + 1),
            interpolation="nearest",
        )
        draw_boxes(ax, [(*box, None) for box in group], fs, xlim, ylim)
        ax.set(xlim=xlim, ylim=ylim, title=f"{title}（{len(group)}）", xlabel="时间 (ms)")
    axes[0].set_ylabel("频率 (MHz)")
    fig.colorbar(image, ax=list(axes), label="dBFS/Hz", shrink=0.9)
    fig.savefig(output, dpi=145)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refined", type=Path, required=True)
    parser.add_argument("--preserved", type=Path, required=True)
    parser.add_argument("--truth", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--figure", action="store_true")
    args = parser.parse_args()
    report, boxes, result = compare(args.refined, args.preserved, args.truth, args.output)
    if args.figure:
        render_comparison(boxes, result, args.output / "comparison.png")
    print(json.dumps({"metrics": report["metrics"], "pairs": report["pairs"], "truth": report.get("truth")}))
