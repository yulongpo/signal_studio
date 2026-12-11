"""Read IQ and export an XLSX label workbook and spectrogram for a Python or C++ run."""

import argparse
import hashlib
import json
from pathlib import Path

import matplotlib
import numpy as np
from openpyxl import Workbook, load_workbook
from scipy import fft

matplotlib.use("Agg")
from matplotlib import font_manager, pyplot as plt
from matplotlib.patches import Rectangle

HEADERS = (
    "序号", "信号中心频率(MHz)", "信号带宽(kHz)", "信号起始时间(ms)",
    "信号截至时间(ms)", "信号持续时间(ms)", "信号规格类型",
)
WIDTHS = (4.90625, 18, 13.1796875, 16.6328125, 16.6328125, 16.6328125, 12.90625)


def read_iq(path, samples):
    """Return the validated interleaved little-endian int16 sample prefix."""
    if not path.is_file() or path.stat().st_size < samples * 4:
        raise ValueError(f"DAT is shorter than {samples} complex samples: {path}")
    return np.memmap(path, mode="r", dtype="<i2", shape=(samples, 2))


def activity(result):
    regions = []
    for record in result["records"]:
        boxes = [record["observation"]] if result.get("bandwidthMode") == "coarse-only" else record["segments"]
        for start, end, low, high in boxes:
            if not (0 <= start < end <= result["samples"] and low < high):
                raise ValueError(f'Invalid activity geometry for {record["recordId"]}')
            regions.append((start, end, low, high, record["scoreMean"]))
    return sorted(regions, key=lambda r: ((r[2] + r[3]) / 2, r[0], r[1], r[3] - r[2]))


def export_labels(regions, fs, destination):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Sheet1"
    sheet.append(HEADERS)
    for column, width in zip("ABCDEFG", WIDTHS, strict=True):
        sheet.column_dimensions[column].width = width
    ms = 1000 / fs
    expected = []
    for i, (start, end, low, high, _) in enumerate(regions, 1):
        row = (i, (low + high) / 2e6, (high - low) / 1000,
               start * ms, end * ms, (end - start) * ms, None)
        sheet.append(row)
        expected.append(row[:-1])
    workbook.save(destination)
    with destination.open("rb") as source:
        check = load_workbook(source, read_only=True)
        saved = list(check["Sheet1"].values)
        check.close()
    if saved[0] != HEADERS or len(saved) != len(regions) + 1 or any(row[-1] is not None for row in saved[1:]):
        raise ValueError("Saved XLSX label layout or blank type check failed")
    np.testing.assert_allclose(
        np.asarray([row[:-1] for row in saved[1:]]).reshape(-1, 6),
        np.asarray(expected).reshape(-1, 6), rtol=1e-14, atol=1e-10,
    )


def display_spectrogram(iq, fs):
    """Compute an independent display-only STFT on the same sample prefix."""
    nfft = 32768
    hop = max(1, round(fs / 1000))
    frames = (len(iq) + hop - 1) // hop
    hann = (0.5 - 0.5 * np.cos(2 * np.pi * np.arange(nfft) / nfft)).astype(np.float32)
    density_scale = fs * np.sum(hann.astype(np.float64) ** 2)
    spectra = np.empty((frames, nfft), dtype=np.float32)
    z = np.zeros(nfft, dtype=np.complex64)
    for frame in range(frames):
        center = min(frame * hop + hop // 2, len(iq) - 1)
        origin = center - nfft // 2
        start, end = max(0, origin), min(len(iq), origin + nfft)
        z.fill(0)
        target = z[start - origin:end - origin]
        target.real = iq[start:end, 0]
        target.imag = iq[start:end, 1]
        target *= 1 / 32768
        field = fft.fftshift(fft.fft(z * hann))
        power = np.maximum(field.real**2 + field.imag**2, np.finfo(np.float32).tiny)
        spectra[frame] = 10 * np.log10(power / density_scale)
    return spectra, hop / fs * 1000, fs / nfft / 1e6


def draw_boxes(ax, regions, fs, xlim, ylim):
    count = 0
    for start, end, low, high, _ in regions:
        a, b = 1000 * start / fs, 1000 * end / fs
        c, d = low / 1e6, high / 1e6
        if a < xlim[1] and b > xlim[0] and c < ylim[1] and d > ylim[0]:
            box = Rectangle((a, c), b - a, d - c, fill=False, edgecolor="#61eaf2", linewidth=0.8)
            ax.add_patch(box)
            count += 1
    return count


def render(iq, regions, fs, provider, output, coarse_windows=False):
    windows_font = Path("C:/Windows/Fonts/msyh.ttc")
    if windows_font.is_file():
        font_manager.fontManager.addfont(windows_font)
        plt.rcParams["font.family"] = font_manager.FontProperties(fname=windows_font).get_name()
        title, detail, time_label, freq_label = "检测时频图", "局部放大", "时间 (ms)", "频率 (MHz)"
    else:
        title, detail, time_label, freq_label = "Detection spectrogram", "Detail", "Time (ms)", "Frequency (MHz)"
    if coarse_windows:
        title = "粗检测（名义时间窗）" if windows_font.is_file() else "Coarse detection (nominal windows)"
    plt.rcParams["axes.unicode_minus"] = False
    spectra, frame_ms, bin_mhz = display_spectrogram(iq, fs)
    low_mhz, high_mhz = -fs / 2e6, fs / 2e6
    xlim, ylim = (0, len(iq) * 1000 / fs), (low_mhz, high_mhz)
    view = spectra.reshape(len(spectra), -1, 8).max(axis=2)
    low, high = np.percentile(view[::4, ::4], [8, 99.7])
    high = max(high, low + 1)
    figure, axes = plt.subplots(1, 2 if regions else 1, figsize=(14, 7), squeeze=False, layout="constrained")
    overview = axes[0, 0]
    image = overview.imshow(view.T, origin="lower", aspect="auto", cmap="magma",
                            extent=(0, frame_ms * len(view), low_mhz, high_mhz),
                            vmin=low, vmax=high, interpolation="nearest")
    overview.set(xlim=xlim, ylim=ylim, xlabel=time_label, ylabel=freq_label,
                 title=f"{title} ({len(regions)})")
    assert draw_boxes(overview, regions, fs, xlim, ylim) == len(regions)
    if regions:
        region = max(regions, key=lambda r: (-1 if r[4] is None else r[4], r[1] - r[0]))
        a, b, c, d, _ = region
        a, b, c, d = 1000 * a / fs, 1000 * b / fs, c / 1e6, d / 1e6
        t_margin, f_margin = max(10, (b - a) / 4), max(0.08, (d - c))
        xz = max(0, a - t_margin), min(xlim[1], b + t_margin)
        yz = max(low_mhz, c - f_margin), min(high_mhz, d + f_margin)
        first, past = max(0, int(xz[0] / frame_ms)), min(len(spectra), int(np.ceil(xz[1] / frame_ms)))
        left = max(0, int((yz[0] - low_mhz) / bin_mhz))
        right = min(spectra.shape[1], int(np.ceil((yz[1] - low_mhz) / bin_mhz)))
        zoom = axes[0, 1]
        zoom.imshow(spectra[first:past, left:right].T, origin="lower", aspect="auto", cmap="magma",
                    extent=(first * frame_ms, past * frame_ms,
                            low_mhz + left * bin_mhz, low_mhz + right * bin_mhz),
                    vmin=low, vmax=high, interpolation="nearest")
        zoom.set(xlim=xz, ylim=yz, xlabel=time_label, ylabel=freq_label, title=detail)
        draw_boxes(zoom, regions, fs, xz, yz)
    figure.suptitle(f"FFSCN 131072 / {provider.removesuffix('ExecutionProvider')}")
    figure.colorbar(image, ax=list(axes[0]), shrink=0.88, label="dBFS/Hz")
    figure.savefig(output, dpi=155)
    plt.close(figure)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--iq", type=Path, help="Override the DAT path in result.json")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = json.loads(args.result.read_text(encoding="utf-8"))
    path = args.iq or Path(result["source"])
    iq = read_iq(path, result["samples"])
    if hashlib.sha256(memoryview(iq).cast("B")).hexdigest() != result["sliceSha256"]:
        raise ValueError("The IQ prefix differs from the data used for detection")
    regions = activity(result)
    args.output.mkdir(parents=True, exist_ok=False)
    fs = result["sampleRateHz"]
    export_labels(regions, fs, args.output / "labels.xlsx")
    runtime = result.get("runtime") or result["gpu"]
    render(iq, regions, fs, runtime["provider"], args.output / "detections.png",
           coarse_windows=result.get("bandwidthMode") == "coarse-only")
    print(f"Exported {len(regions)} labels and the matching IQ spectrogram to {args.output}")


if __name__ == "__main__":
    main()
