"""Sample Auto localization, measured Coarse fallback and final fusion."""

from dataclasses import dataclass
from math import ceil, fsum, pi, sqrt

import numpy as np
from scipy import fft

from config import BIN_HZ, COUNT, FFT, FS, HOP, LOWER_HZ, PARAMETERS, UPPER_HZ, WINDOWS
from spectrum import complex_samples
from tracking import carrier_match, envelope, intersection, with_coarse_bandwidth

SMOOTH = int(FS * PARAMETERS["smoothSeconds"])
MIN_ON = int(FS * PARAMETERS["minOnSeconds"])
MIN_OFF = int(FS * PARAMETERS["minOffSeconds"])
MARGIN = int(FS * 0.008)
BLOCK = 131_072
TAIL = 8e-5


def merge_gaps(ranges, limit):
    out = []
    for a, b in ranges:
        if out and a - out[-1][1] < limit:
            out[-1] = out[-1][0], b
        else:
            out.append((a, b))
    return out


def mask_runs(mask, minimum, gap, split=True):
    changes = np.flatnonzero(np.diff(mask, prepend=False, append=False))
    kept = [(a, b) for a, b in zip(changes[::2].tolist(), changes[1::2].tolist(), strict=True)
            if b - a >= minimum]
    if not split and kept:
        return [(kept[0][0], kept[-1][1])]
    return merge_gaps(kept, gap)


def mix(samples, indexes, center):
    phase = np.remainder(-2 * pi * center * indexes / FS, 2 * pi).astype(np.float32)
    oscillator = np.empty(phase.size, dtype=np.complex64)
    oscillator.real = np.cos(phase.astype(np.float64))
    oscillator.imag = np.sin(phase.astype(np.float64))
    samples *= oscillator
    return samples


def float_power(values):
    return values.real * values.real + values.imag * values.imag


def exact_energy(iq, start, end, center, width):
    n = end - start
    samples = complex_samples(iq, start, end, np.complex64)
    for first in range(0, n, BLOCK):
        last = min(first + BLOCK, n)
        mix(samples[first:last], np.arange(first, last, dtype=np.float64), center)
    z = fft.fft(samples, overwrite_x=True, workers=2)
    cutoff, taper = width / 2, max(width / 4, 1)
    for first in range(0, n, BLOCK):
        last = min(first + BLOCK, n)
        indexes = np.arange(first, last)
        f = np.minimum(indexes, n - indexes) * (FS / n)
        transition = np.clip((f - cutoff) / taper, 0, 1)
        z[first:last] *= (0.5 * (1 + np.cos(pi * transition))).astype(np.float32)
    return float_power(fft.ifft(z, overwrite_x=True, workers=2))


def fir_energy(iq, start, end, center, width):
    cutoff, taper = width / 2, max(width / 4, 1)
    if cutoff >= FS / 2:
        radius = 0
        taps = np.ones(1, dtype=np.float32)
    else:
        clipped = cutoff + taper > FS / 2
        radius = ceil(
            FS / (pi * taper * TAIL) if clipped
            else max(FS / taper, FS / taper / sqrt(3 * pi * TAIL))
        )
        if radius > 262_143:
            return None
        d = min(taper, FS / 2 - cutoff)
        upper = cutoff + d
        a = pi / taper
        w = 2 * pi * np.arange(-radius, radius + 1) / FS
        j = lambda beta: d * np.sinc(beta * d / (2 * pi)) * np.cos(beta * (cutoff + d / 2) - a * cutoff)
        taps = ((cutoff * np.sinc(w * cutoff / pi) + upper * np.sinc(w * upper / pi)
                 + 0.5 * (j(a - w) + j(a + w))) / FS).astype(np.float32)
    n = end - start
    block = min(n, BLOCK, (1 << 20) - 2 * radius)
    transform_size = 1 << (block + 2 * radius - 1).bit_length()
    kernel = fft.fft(taps.astype(np.complex64), n=transform_size)
    result = np.empty(n, dtype=np.float32)
    max_amplitude = 0.0
    for first in range(0, n, block):
        count = min(block, n - first)
        idx = np.arange(first - radius, first + count + radius) % n
        values = iq[start + idx]
        mixed = np.empty(len(idx), dtype=np.complex64)
        mixed.real = values[:, 0]
        mixed.imag = values[:, 1]
        mixed *= 1 / 32768
        max_amplitude = max(max_amplitude, float(np.max(np.abs(mixed))))
        mix(mixed, idx.astype(np.float64), center)
        z = fft.fft(mixed, n=transform_size, workers=2)
        z *= kernel
        result[first:first + count] = float_power(
            fft.ifft(z, overwrite_x=True, workers=2)[2 * radius:2 * radius + count]
        )
    return result, max_amplitude, len(taps)


def causal_smooth(energy):
    integral = np.cumsum(energy, dtype=np.float64)
    # Work backwards in blocks so the delayed left-hand prefix is still intact.
    for end in range(len(integral), SMOOTH, -BLOCK):
        start = max(SMOOTH, end - BLOCK)
        integral[start:end] -= integral[start - SMOOTH:end - SMOOTH].copy()
    integral *= 1 / SMOOTH
    return integral.astype(np.float32)


@dataclass
class SampleGate:
    noise: float
    burst: float
    threshold: float
    split: bool
    ranges: list
    reason: str


def sample_gate(smoothed, continuous):
    noise, burst = map(float, np.quantile(smoothed, [0.005, 0.5]))
    edge = PARAMETERS["sampleEdgeRatio"] * (0.5 / 0.6 if continuous else 1)
    threshold = noise + edge * (burst - noise)
    mask = smoothed > np.float32(threshold)
    ranges = []
    if burst <= noise * 1.3:
        reason = "sample-burst-noise-ratio-too-low"
    elif np.mean(mask) < 0.03:
        reason = "sample-on-fraction-too-low"
    else:
        ranges = mask_runs(mask, MIN_ON, MIN_OFF, not continuous)
        reason = "" if ranges else "sample-no-sustained-on-run"
    return SampleGate(noise, burst, threshold, not continuous, ranges, reason)


def precision_guard(smoothed, gate, max_power, peak_input, width):
    if width / FS < 0.002:
        return False
    if peak_input == 0:
        return True
    u32, u64 = 2.0**-24, 2.0**-53
    g3 = 3 * u32 / (1 - 3 * u32)
    delta = 2e-4 * peak_input
    y = sqrt(max_power / (1 - g3))
    power_error = 2 * y * delta + delta**2 + g3 * (y**2 + (y + delta)**2)
    gamma = 2 * len(smoothed) * u64 / (1 - 2 * len(smoothed) * u64)
    rolling = gamma * (SMOOTH + 2) / SMOOTH * (max_power + (y + delta)**2 * (1 + g3))
    peak_smooth = float(np.max(smoothed))
    err = power_error + rolling + 8 * u32 * (peak_smooth + power_error + rolling)
    qerr = err + 8 * u32 * (peak_smooth + err)
    if gate.burst + qerr <= 1.3 * (gate.noise - qerr):
        return True
    if gate.burst - qerr <= 1.3 * (gate.noise + qerr) or abs(gate.threshold) <= 2 * qerr:
        return False
    lo = float(np.nextafter(np.float32(gate.threshold - qerr), np.float32(-np.inf)))
    hi = float(np.nextafter(np.float32(gate.threshold + qerr), np.float32(np.inf)))
    may = smoothed > np.float64(lo - err)
    if np.mean(may) < 0.03:
        return True
    must = smoothed > np.float64(hi + err)
    if np.mean(must) < 0.03:
        return False
    lower = mask_runs(must, MIN_ON, MIN_OFF, gate.split)
    upper = mask_runs(may, MIN_ON, MIN_OFF, gate.split)
    tolerance = int(FS * min(0.00005, 0.05 * PARAMETERS["smoothSeconds"]))
    return len(lower) == len(upper) and all(
        0 <= a - c <= tolerance and 0 <= d - b <= tolerance
        for (a, b), (c, d) in zip(lower, upper, strict=True)
    )


def coarse(spectra, nominal, frequency):
    first, end = (ceil(x / HOP) for x in nominal)
    indices = [min(FFT - 1, ceil((x - LOWER_HZ) / BIN_HZ)) for x in frequency]
    cells = spectra[first:end, indices[0]:indices[1] + 1]
    strongest = max(1, ceil(cells.shape[1] / 20))
    top = np.partition(cells, cells.shape[1] - strongest, axis=1)[:, -strongest:]
    profile = np.mean(top, axis=1, dtype=np.float64)
    threshold = np.quantile(profile, 0.2) + 6
    runs = mask_runs(profile > threshold, 1, 20)
    return [((first + a) * HOP, (first + b) * HOP) for a, b in runs if b - a >= 10]


def refine_track(track, iq, spectra, coarse_band=None):
    start = max(0, track.nominal[0] - MARGIN)
    end = min(COUNT, track.nominal[1] + MARGIN)
    center = sum(track.frequency) / 2
    width = track.frequency[1] - track.frequency[0]
    continuous = len(track.windows) / WINDOWS >= 0.7
    gate = None
    route = "fir"
    if end - start > 1 << 20 and width / FS >= 0.002:
        filtered = fir_energy(iq, start, end, center, width)
        if filtered is not None:
            power, amplitude, _ = filtered
            smoothed = causal_smooth(power)
            gate = sample_gate(smoothed, continuous)
            if not precision_guard(smoothed, gate, float(np.max(power)), amplitude, width):
                gate = None
            del filtered, power, smoothed
    if gate is None:
        route = "legacy-exact"
        smoothed = causal_smooth(exact_energy(iq, start, end, center, width))
        gate = sample_gate(smoothed, continuous)
    ranges = [(start + a, start + b) for a, b in gate.ranges]
    fallback_reason = gate.reason
    if gate.reason:
        ranges = coarse(spectra, track.nominal, track.frequency)
        if ranges:
            fallback_reason += "; measured-coarse-fallback"
    band = max(LOWER_HZ, track.frequency[0]), min(UPPER_HZ, track.frequency[1])
    if coarse_band is None:
        coarse_band = track.frequency
    scores = track.scores
    return {
        "observation": (*track.nominal, *band),
        "coarseObservationBandHz": coarse_band,
        # A sealed track retains its summary, while formal fusion only uses
        # per-window evidence that the online tracker kept until completion.
        "windows": {} if track.sealed else scores,
        "scoreMean": fsum(scores.values()) / len(scores),
        "scoreMax": max(scores.values()),
        "segments": [(*time, *band) for time in ranges],
        "coarseSegmentBandsHz": [coarse_band for _ in ranges],
        "refineStatus": "fallback" if gate.reason else "applied",
        "fallbackReason": fallback_reason, "sampleRoute": route,
    }


def fuse_events(records, preserve_bandwidth=False):
    events = [
        (segment, {i}, coarse_band)
        for i, record in enumerate(records)
        for segment, coarse_band in zip(record["segments"], record["coarseSegmentBandsHz"], strict=True)
    ]
    while True:
        best = None
        order = sorted(range(len(events)), key=lambda i: (events[i][0][2], i))
        for rank, left in enumerate(order):
            a, _, _ = events[left]
            for right in order[rank + 1:]:
                b, _, _ = events[right]
                if b[2] >= a[3]:
                    break
                if intersection(a[:2], b[:2]) < 0:
                    continue
                match = carrier_match(a[2:], b[2:])
                if match is not None:
                    similarity, distance = match
                    i, j = sorted((left, right))
                    key = -similarity, distance, min(a[0], b[0]), i, j
                    if best is None or key < best:
                        best = key
        if best is None:
            break
        i, j = best[-2:]
        a, parents, coarse_a = events[i]
        b, absorbed, coarse_b = events.pop(j)
        events[i] = (
            (*envelope(a[:2], b[:2]), *envelope(a[2:], b[2:])),
            parents | absorbed, envelope(coarse_a, coarse_b),
        )
    roots = list(range(len(records)))

    def root(i):
        while roots[i] != i:
            i = roots[i]
        return i

    for _, parents, _ in events:
        first = root(min(parents))
        for parent in parents:
            roots[root(parent)] = first
    groups = {}
    for i in range(len(records)):
        groups.setdefault(root(i), []).append(i)
    output = []
    for key, indexes in groups.items():
        original = [records[i] for i in indexes]
        row = dict(original[0])
        if len(original) > 1:
            starts, ends, lows, highs = zip(*(item["observation"] for item in original), strict=True)
            row["observation"] = min(starts), max(ends), min(lows), max(highs)
            coarse_bands = [item["coarseObservationBandHz"] for item in original]
            row["coarseObservationBandHz"] = min(b[0] for b in coarse_bands), max(b[1] for b in coarse_bands)
            row["windows"] = {}
            for item in original:
                for window, score in item["windows"].items():
                    row["windows"][window] = max(row["windows"].get(window, 0), score)
            scores = row["windows"].values()
            row["scoreMean"] = fsum(scores) / len(scores) if scores else None
            row["scoreMax"] = max(scores, default=None)
            row["sampleRoute"] = "fused"
            if any(item["refineStatus"] == "fallback" for item in original):
                row["refineStatus"] = "fallback"
                row["fallbackReason"] = "fused activity includes fallback"
        segments = []
        for segment, parents, coarse_band in events:
            if root(min(parents)) != key:
                continue
            if preserve_bandwidth:
                segment = (*segment[:2], *with_coarse_bandwidth(coarse_band, segment[2:]))
            segments.append((segment, coarse_band))
        if preserve_bandwidth:
            observation = row["observation"]
            band = with_coarse_bandwidth(row["coarseObservationBandHz"], observation[2:])
            row["observation"] = (*observation[:2], *band)
        segments.sort(key=lambda pair: (pair[0][0], pair[0][1], pair[0][2]))
        row["segments"] = [segment for segment, _ in segments]
        row["coarseSegmentBandsHz"] = [coarse_band for _, coarse_band in segments]
        output.append(row)
    return output
