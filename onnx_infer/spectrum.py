"""Independent sample grid, spectral density and model input."""

import numpy as np
from scipy import fft

from config import BYTE_COUNT, COUNT, FFT, FRAMES, FS, HOP, STEP, WINDOWS

LEFT = (FFT - HOP) // 2
WINDOW_STARTS = tuple(range(0, COUNT // HOP - FRAMES + 1, STEP))


def read_iq(path):
    if path.stat().st_size < BYTE_COUNT:
        raise ValueError("DAT is shorter than 1 second at 60 MHz")
    return np.memmap(path, dtype="<i2", mode="r", shape=(COUNT, 2))


def complex_samples(iq, start, end, dtype):
    result = np.empty(end - start, dtype=dtype)
    result.real = iq[start:end, 0]
    result.imag = iq[start:end, 1]
    result *= 1 / 32768
    return result


def stft(iq):
    hann = 0.5 - 0.5 * np.cos((2 * np.pi / FFT) * np.arange(FFT))
    scale = FS * np.sum(hann * hann)
    power_floor = np.finfo(np.float32).tiny
    spectra = np.empty((COUNT // HOP, FFT), dtype=np.float32)
    padded = np.empty(FFT, dtype=np.complex128)
    for row, output in enumerate(spectra):
        origin = row * HOP - LEFT
        a, b = max(origin, 0), min(origin + FFT, COUNT)
        padded.fill(0)
        padded[a - origin:b - origin] = complex_samples(iq, a, b, np.complex128)
        z = fft.fftshift(fft.fft(padded * hann, workers=1))
        power = (z.real * z.real + z.imag * z.imag).astype(np.float32)
        output[:] = 10 * np.log10(np.maximum(power, power_floor).astype(np.float64) / scale)
    return spectra


def model_input(spectra, starts):
    batch = np.empty((len(starts), 1, FRAMES, FFT), dtype=np.float32)
    for destination, first in zip(batch[:, 0], starts, strict=True):
        view = spectra[first:first + FRAMES].astype(np.float64)
        mean = np.mean(view)
        floor = np.finfo(np.float32).eps
        destination[:] = (view - mean) / max(np.std(view, ddof=1), floor)
    return batch


def validate_grid():
    if COUNT % HOP or WINDOW_STARTS[-1] + FRAMES != COUNT // HOP:
        raise ValueError("The fixed 1-second grid does not cover the final frame")
    if len(WINDOW_STARTS) != WINDOWS:
        raise ValueError("Unexpected model window count")
