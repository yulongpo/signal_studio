"""FFSCN peak decoding, online association and frequency refinement."""

from dataclasses import dataclass
from math import ceil, floor, fsum

import numpy as np
from scipy.ndimage import maximum_filter1d

from config import BIN_HZ, FFT, FRAMES, FS, HOP, LOWER_HZ, PARAMETERS
from spectrum import WINDOW_STARTS

MATCH_IOU = 0.3
FRAGMENT_GAP = ceil(FS * PARAMETERS["minOffSeconds"])


def intersection(a, b):
    return min(a[1], b[1]) - max(a[0], b[0])


def iou(a, b):
    return max(0.0, intersection(a, b)) / max(1e-9, max(a[1], b[1]) - min(a[0], b[0]))


def envelope(a, b):
    return min(a[0], b[0]), max(a[1], b[1])


def with_coarse_bandwidth(coarse, localized):
    width = coarse[1] - coarse[0]
    if width >= FS:
        return LOWER_HZ, -LOWER_HZ
    center = (localized[0] + localized[1]) / 2
    lower = max(LOWER_HZ, min(-LOWER_HZ - width, center - width / 2))
    return lower, lower + width


def carrier_match(a, b):
    overlap = intersection(a, b)
    if overlap <= 0:
        return None
    narrow = min(a[1] - a[0], b[1] - b[0])
    containment = overlap / max(narrow, 1e-9)
    distance = abs((a[0] + a[1] - b[0] - b[1]) * 0.5)
    similarity = iou(a, b)
    if similarity >= MATCH_IOU or (containment >= MATCH_IOU and distance <= narrow / 2 + 2 * BIN_HZ):
        return max(similarity, containment), distance
    return None


@dataclass(frozen=True)
class Band:
    low: float
    high: float
    score: float
    peak: int

    @property
    def range(self):
        return self.low, self.high


def decode(heads):
    hm, bw, off = heads
    if (
        np.any((hm < 0) | (hm > 1)) or np.any((off < 0) | (off > 1))
        or np.any(bw < 0)
    ):
        raise ValueError("Invalid activated FFSCN heads")
    eligible = np.flatnonzero(
        (hm > np.float32(PARAMETERS["scoreThreshold"]))
        & (hm == maximum_filter1d(hm, size=7, mode="nearest"))
    )
    order = eligible[np.argsort(-hm[eligible], kind="stable")][:PARAMETERS["topK"]]
    centers = (order.astype(np.float32) + off[order]) * np.float32(4)
    radii = (bw[order] * np.float32(4)) * np.float32(0.5)
    lows = np.clip(centers - radii, 0, FFT - 1)
    highs = np.clip(centers + radii, 0, FFT - 1)
    kept = []
    for index, low, high in zip(order.tolist(), lows.tolist(), highs.tolist(), strict=True):
        interval = low, high
        if low < high and all(iou(interval, other.range) <= PARAMETERS["nmsIou"] for other in kept):
            kept.append(Band(low, high, float(hm[index]), index))
    return kept


@dataclass
class Track:
    frequency: tuple[float, float]
    nominal: tuple[int, int]
    windows: dict[int, list[Band]]
    sealed: bool = False

    @property
    def scores(self):
        return {key: max(b.score for b in bands) for key, bands in self.windows.items()}

    @property
    def mean_frequency(self):
        return tuple(
            fsum(fsum(b.range[side] for b in bands) / len(bands) for bands in self.windows.values())
            / len(self.windows)
            for side in (0, 1)
        )

    def hit(self, index, band, nominal):
        self.windows[index] = [band]
        self.nominal = envelope(self.nominal, nominal)
        if any(len(bands) > 1 for bands in self.windows.values()):
            self.frequency = envelope(self.frequency, band.range)
        else:
            self.frequency = self.mean_frequency

    def absorb(self, other):
        self.frequency = envelope(self.frequency, other.frequency)
        self.nominal = envelope(self.nominal, other.nominal)
        for key, bands in other.windows.items():
            self.windows.setdefault(key, []).extend(bands)


def fuse_open(active):
    while len(active) > 1:
        best = None
        order = sorted(range(len(active)), key=lambda i: (active[i].frequency[0], i))
        for position, left in enumerate(order):
            a = active[left]
            for right in order[position + 1:]:
                b = active[right]
                if b.frequency[0] >= a.frequency[1]:
                    break
                gap = max(a.nominal[0], b.nominal[0]) - min(a.nominal[1], b.nominal[1])
                if gap > FRAGMENT_GAP:
                    continue
                match = carrier_match(a.frequency, b.frequency)
                if match is None:
                    continue
                i, j = sorted((left, right))
                similarity, distance = match
                key = max(gap, 0), -similarity, distance, min(a.nominal[0], b.nominal[0]), i, j
                if best is None or key < best:
                    best = key
        if best is None:
            break
        i, j = best[-2:]
        active[i].absorb(active.pop(j))


def track_candidates(candidates):
    active, sealed = [], []
    for index, (first, decoded) in enumerate(zip(WINDOW_STARTS, candidates, strict=True)):
        nominal = first * HOP, (first + FRAMES) * HOP
        # For positive fragment gap, the software seals by physical time;
        # the miss counter gates only the zero-fragment-gap mode.
        for i in range(len(active) - 1, -1, -1):
            if nominal[0] - active[i].nominal[1] > FRAGMENT_GAP:
                closed = active.pop(i)
                closed.sealed = True
                sealed.append(closed)
        bands = [
            Band(LOWER_HZ + b.low * BIN_HZ, LOWER_HZ + b.high * BIN_HZ, b.score, b.peak)
            for b in decoded
        ]
        matches = []
        for i, track in enumerate(active):
            for j, band in enumerate(bands):
                measure = iou(track.frequency, band.range)
                if measure >= MATCH_IOU:
                    matches.append((-measure, -band.score, i, j))
        used_tracks, used_bands = set(), set()
        for _, _, i, j in sorted(matches):
            if i not in used_tracks and j not in used_bands:
                active[i].hit(index, bands[j], nominal)
                used_tracks.add(i)
                used_bands.add(j)
        for j, band in enumerate(bands):
            if j not in used_bands:
                active.append(Track(band.range, nominal, {index: [band]}))
        fuse_open(active)
    tracks = [item for item in sealed + active if len(item.windows) >= PARAMETERS["minHits"]]
    return sorted(tracks, key=lambda t: (t.frequency[0], *t.nominal, t.frequency[1]))


def frequency_refine(spectra, tracks):
    if not tracks:
        return None
    global_floor = float(np.percentile(spectra, 10))
    threshold = global_floor + PARAMETERS["bandwidthMarginDb"]
    centers = LOWER_HZ + BIN_HZ * np.arange(FFT)
    for track in tracks:
        first, after = (ceil(value / HOP) for value in track.nominal)
        if after - first < 3:
            continue
        a, b = np.minimum(np.searchsorted(centers, track.frequency), FFT - 1).tolist()
        values = np.mean(spectra[first:after, a:b + 1], axis=0, dtype=np.float64)
        peak = int(np.argmax(values))
        if values[peak] > threshold:
            left = right = peak
            while left > 0 and values[left - 1] > threshold:
                left -= 1
            while right + 1 < len(values) and values[right + 1] > threshold:
                right += 1
            width = right - left + 1
            if width < len(values) * 0.5:
                keep = max(width, ceil(len(values) * 0.1))
                start = max(0, floor((left + right) / 2 - (keep - 1) / 2))
                end = min(len(values) - 1, start + keep - 1)
                base = a
                a, b = base + max(0, end - keep + 1), base + end
        track.frequency = float(centers[a] - BIN_HZ / 2), float(centers[b] + BIN_HZ / 2)
    return global_floor
