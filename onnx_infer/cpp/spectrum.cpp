#include "ffscn.hpp"

#include <numeric>

#include <pocketfft_hdronly.h>

namespace ffscn {
std::vector<float> makeSpectra(const std::vector<std::int16_t>& iq) {
    constexpr int left = (fftSize - hop) / 2;
    std::vector<double> hann(fftSize);
    for (int i = 0; i < fftSize; ++i) {
        hann[i] = 0.5 - 0.5 * std::cos(2 * pi * i / fftSize);
    }
    const double scale = sampleRate * std::inner_product(hann.begin(), hann.end(), hann.begin(), 0.0);
    std::vector<float> spectra(std::size_t{frameCount} * fftSize);
    std::vector<std::complex<double>> cells(fftSize);
    const pocketfft::shape_t shape{fftSize};
    const pocketfft::stride_t stride{sizeof(cells[0])};
    for (int frame = 0; frame < frameCount; ++frame) {
        const int origin = frame * hop - left;
        const int first = std::max(0, origin);
        const int end = std::min(sampleCount, origin + fftSize);
        std::fill(cells.begin(), cells.end(), std::complex<double>{});
        for (int i = first; i < end; ++i) {
            const int index = i - origin;
            cells[index] = std::complex<double>(iq[2 * i], iq[2 * i + 1]) * (hann[index] / 32768);
        }
        pocketfft::c2c(shape, stride, stride, {0}, true, cells.data(), cells.data(), 1.0);
        auto* destination = spectra.data() + std::size_t(frame) * fftSize;
        for (int i = 0; i < fftSize; ++i) {
            const float power = static_cast<float>(std::norm(cells[(i + fftSize / 2) % fftSize]));
            destination[i] = static_cast<float>(
                10 * std::log10(std::max(power, std::numeric_limits<float>::min()) / scale));
        }
    }
    return spectra;
}

std::vector<float> modelInput(const std::vector<float>& spectra, int firstWindow, int batch) {
    constexpr std::size_t length = std::size_t(framesPerWindow) * fftSize;
    std::vector<float> tensor(std::size_t(batch) * length);
    for (int member = 0; member < batch; ++member) {
        const auto* data = spectra.data() + std::size_t(firstWindow + member) * step * fftSize;
        const double mean = std::accumulate(data, data + length, 0.0) / double(length);
        double sum = 0;
        for (std::size_t i = 0; i < length; ++i) {
            const double delta = data[i] - mean;
            sum += delta * delta;
        }
        const double scale = std::max(std::sqrt(sum / double(length - 1)),
                                      double(std::numeric_limits<float>::epsilon()));
        auto* output = tensor.data() + std::size_t(member) * length;
        for (std::size_t i = 0; i < length; ++i) {
            output[i] = static_cast<float>((data[i] - mean) / scale);
        }
    }
    return tensor;
}
}  // namespace ffscn
