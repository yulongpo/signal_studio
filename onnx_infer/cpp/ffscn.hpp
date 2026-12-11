#pragma once

#include <algorithm>
#include <array>
#include <chrono>
#include <cmath>
#include <complex>
#include <cstdint>
#include <filesystem>
#include <map>
#include <optional>
#include <utility>
#include <vector>

#include <json.hpp>

#include "include/ffscn_infer.hpp"

namespace ffscn {
namespace fs = std::filesystem;
using Json = nlohmann::json;
using Clock = std::chrono::steady_clock;
using Time = std::pair<std::int64_t, std::int64_t>;
using Frequency = std::pair<double, double>;

inline constexpr int sampleRate = 60'000'000;
inline constexpr int sampleCount = sampleRate;
inline constexpr int fftSize = 131'072;
inline constexpr int hop = 60'000;
inline constexpr int frameCount = sampleCount / hop;
inline constexpr int framesPerWindow = 10;
inline constexpr int step = 5;
inline constexpr int windowCount = (frameCount - framesPerWindow) / step + 1;
inline constexpr int headWidth = fftSize / 4;
inline constexpr double binHz = double(sampleRate) / fftSize;
inline constexpr double lowestHz = -sampleRate / 2.0;
inline constexpr double highestHz = sampleRate / 2.0;
inline constexpr double pi = 3.1415926535897932384626433832795;
inline constexpr int batchSize = 2;
inline constexpr float scoreThreshold = 0.2f;
inline constexpr double nmsIou = 0.3;
inline constexpr int topK = 200;
inline constexpr double noiseMarginDb = 4;
inline constexpr int minHits = 1;
inline constexpr std::int64_t minOn = 60'000;
inline constexpr std::int64_t minOff = 60'000;
inline constexpr std::int64_t smooth = 60'000;
inline constexpr const char* modelSha = "d02109da7aa4ade0aa1e9bc0e20f755b7b63a6f11442c1920303014a2ba6a918";

inline double seconds(Clock::time_point start) {
    return std::chrono::duration<double>(Clock::now() - start).count();
}

template <typename T>
std::pair<T, T> envelope(std::pair<T, T> a, std::pair<T, T> b) {
    return {std::min(a.first, b.first), std::max(a.second, b.second)};
}

template <typename T>
T overlap(std::pair<T, T> a, std::pair<T, T> b) {
    return std::min(a.second, b.second) - std::max(a.first, b.first);
}

struct Band {
    Frequency span;
    float score;
    int peak;
};

struct Track {
    Frequency frequency;
    Time nominal;
    std::map<int, std::vector<Band>> windows;
    bool sealed = false;
};

struct Region {
    Time time;
    Frequency band;
    Frequency coarseBand;
};

struct Record {
    Region observation;
    std::vector<Region> segments;
    std::map<int, float> windows;
    std::optional<double> scoreMean;
    std::optional<float> scoreMax;
    std::string reason;
    std::string route;
};

using Device = api::Device;
enum class BandwidthMode { Coarse, Refined };

struct Forward {
    std::vector<float> heads;
    Json evidence;
};

struct PreparedDetection {
    std::vector<std::int16_t> iq;
    std::vector<float> spectra;
    Forward forward;
    std::vector<std::vector<Band>> candidates;
    std::vector<Track> coarseTracks, localizedTracks;
    std::string inputSha256;
    double stftSeconds = 0;
    double forwardSeconds = 0;
    double localizationSeconds = 0;
    double noiseFloorDb = 0;
};

struct RefinedPass {
    std::vector<Record> beforeFusion, records;
};

double iou(Frequency a, Frequency b);
std::optional<std::pair<double, double>> carrierMatch(Frequency a, Frequency b);
Frequency withCoarseBandwidth(Frequency coarse, Frequency localized);
std::vector<float> makeSpectra(const std::vector<std::int16_t>& iq);
std::vector<float> modelInput(const std::vector<float>& spectra, int firstWindow, int batch);
Forward infer(const fs::path& model, const fs::path& ortDir, const fs::path& cudaDir,
              const fs::path& output, const std::vector<float>& spectra, Device requested,
              bool progress);
std::vector<Band> decode(const float* heads);
std::vector<Track> trackCandidates(const std::vector<std::vector<Band>>& windows);
double frequencyRefine(const std::vector<float>& spectra, std::vector<Track>& tracks);
Record refineTrack(const Track& track, Frequency coarseBand, const std::vector<std::int16_t>& iq,
                   const std::vector<float>& spectra);
std::vector<Record> fuseEvents(const std::vector<Record>& records, BandwidthMode mode);
PreparedDetection prepareDetection(const api::Request&, const fs::path& diagnostics, bool progress);
RefinedPass refineDetection(const PreparedDetection&, BandwidthMode, bool progress);

template <typename Float>
double quantile(std::vector<Float>& workspace, double q) {
    const double position = q * double(workspace.size() - 1);
    const auto index = static_cast<std::size_t>(position);
    auto p = workspace.begin() + static_cast<std::ptrdiff_t>(index);
    std::nth_element(workspace.begin(), p, workspace.end());
    const double lower = *p;
    const double fraction = position - double(index);
    if (fraction == 0) return lower;
    const double upper = *std::min_element(p + 1, workspace.end());
    return lower + (upper - lower) * fraction;
}
}  // namespace ffscn
