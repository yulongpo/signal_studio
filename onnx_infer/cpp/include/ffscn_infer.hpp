#pragma once

#include <cstdint>
#include <filesystem>
#include <optional>
#include <string>
#include <vector>

namespace ffscn::api {

enum class Device { Auto, Cuda, Cpu };

struct Request {
    std::filesystem::path datFile;
    std::filesystem::path onnxFile;
    std::filesystem::path ortDirectory;
    std::filesystem::path cudaDirectory;  // Optional; defaults to the native DLL search directories.
    Device device = Device::Auto;
};

struct SampleInterval {
    std::int64_t begin = 0;
    std::int64_t end = 0;  // Exclusive, in samples relative to the start of the DAT.
};

struct FrequencyBand {
    double lowerHz = 0;
    double upperHz = 0;
};

struct CoarseDetection {
    SampleInterval nominalWindow;  // Model-window evidence, with approximate time boundaries.
    FrequencyBand band;
    double meanConfidence = 0;
    float maximumConfidence = 0;
};

struct Activity {
    SampleInterval time;
    FrequencyBand band;
    FrequencyBand coarseBand;
};

struct RefinedDetection {
    SampleInterval nominalWindow;
    FrequencyBand localizedBand;
    FrequencyBand coarseBand;
    std::vector<Activity> activity;
    std::optional<double> meanConfidence;
    std::optional<float> maximumConfidence;
    std::string fallbackReason;  // Empty when refinement applied normally.
};

struct RuntimeInfo {
    Device device = Device::Cpu;  // Actual execution provider.
    std::string version;
    std::string fallbackReason;
};

struct DetectionResults {
    std::uint32_t sampleRateHz = 0;
    std::uint64_t samplesRead = 0;
    std::uint32_t processedWindows = 0;
    std::string inputSha256;
    std::string modelSha256;
    RuntimeInfo runtime;
    std::vector<CoarseDetection> coarse;
    std::vector<RefinedDetection> refined;
    std::vector<RefinedDetection> coarseBandwidthRefined;
};

// Reads the first second of interleaved little-endian int16 IQ at 60 MHz.
// All three result sets share one successful ONNX forward pass. Auto may
// retry the entire forward pass on CPU. A failed call throws std::exception.
DetectionResults detect(const Request& request);

}  // namespace ffscn::api
