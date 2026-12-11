#include "ffscn.hpp"

#include <windows.h>
#include <bcrypt.h>

#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <sstream>
#include <stdexcept>

namespace ffscn {
namespace {
std::string hexBytes(const unsigned char* values, std::size_t count) {
    std::ostringstream hex;
    hex << std::hex << std::setfill('0');
    for (std::size_t i = 0; i < count; ++i) hex << std::setw(2) << int(values[i]);
    return hex.str();
}

std::string sha256(const void* bytes, std::size_t size) {
    if (size > std::numeric_limits<ULONG>::max()) throw std::runtime_error("SHA-256 input too large");
    BCRYPT_ALG_HANDLE provider = nullptr;
    if (BCryptOpenAlgorithmProvider(&provider, BCRYPT_SHA256_ALGORITHM, nullptr, 0) < 0) {
        throw std::runtime_error("Cannot open SHA-256 provider");
    }
    std::array<unsigned char, 32> digest{};
    const auto status = BCryptHash(provider, nullptr, 0,
        const_cast<unsigned char*>(static_cast<const unsigned char*>(bytes)),
        static_cast<ULONG>(size), digest.data(), static_cast<ULONG>(digest.size()));
    BCryptCloseAlgorithmProvider(provider, 0);
    if (status < 0) throw std::runtime_error("SHA-256 failed");
    return hexBytes(digest.data(), digest.size());
}

template <typename Value>
std::vector<Value> readPrefix(const fs::path& path, std::size_t count) {
    std::vector<Value> values(count);
    std::ifstream input(path, std::ios::binary);
    if (!input.read(reinterpret_cast<char*>(values.data()), static_cast<std::streamsize>(count * sizeof(Value)))) {
        throw std::runtime_error("Cannot read the required bytes from " + path.u8string());
    }
    return values;
}

class DiagnosticScratch {
public:
    DiagnosticScratch() {
        std::array<unsigned char, 16> random{};
        if (BCryptGenRandom(nullptr, random.data(), static_cast<ULONG>(random.size()),
                            BCRYPT_USE_SYSTEM_PREFERRED_RNG) < 0) {
            throw std::runtime_error("Cannot allocate a private diagnostics directory");
        }
        path = fs::temp_directory_path() / ("ffscn-" + hexBytes(random.data(), random.size()));
        if (!fs::create_directory(path)) throw std::runtime_error("Diagnostics directory already exists");
    }

    ~DiagnosticScratch() {
        std::error_code ignored;
        fs::remove_all(path, ignored);
    }

    DiagnosticScratch(const DiagnosticScratch&) = delete;
    DiagnosticScratch& operator=(const DiagnosticScratch&) = delete;

    fs::path path;
};

api::FrequencyBand apiBand(Frequency band) { return {band.first, band.second}; }
api::SampleInterval apiTime(Time range) { return {range.first, range.second}; }

std::vector<api::RefinedDetection> publicRecords(const std::vector<Record>& records) {
    std::vector<api::RefinedDetection> out;
    out.reserve(records.size());
    for (const auto& record : records) {
        api::RefinedDetection result;
        result.nominalWindow = apiTime(record.observation.time);
        result.localizedBand = apiBand(record.observation.band);
        result.coarseBand = apiBand(record.observation.coarseBand);
        result.meanConfidence = record.scoreMean;
        result.maximumConfidence = record.scoreMax;
        result.fallbackReason = record.reason;
        result.activity.reserve(record.segments.size());
        for (const auto& segment : record.segments) {
            result.activity.push_back({apiTime(segment.time), apiBand(segment.band), apiBand(segment.coarseBand)});
        }
        out.push_back(std::move(result));
    }
    return out;
}
}  // namespace

PreparedDetection prepareDetection(const api::Request& request, const fs::path& diagnostics, bool progress) {
    if (request.datFile.empty() || request.onnxFile.empty() || request.ortDirectory.empty()) {
        throw std::invalid_argument("DAT, ONNX model and ONNX Runtime directory are required");
    }
    PreparedDetection result;
    const auto start = Clock::now();
    const auto model = fs::absolute(request.onnxFile);
    const auto modelSize = fs::file_size(model);
    if (modelSize > std::numeric_limits<ULONG>::max()) throw std::runtime_error("ONNX model is too large");
    {
        const auto modelBytes = readPrefix<unsigned char>(model, static_cast<std::size_t>(modelSize));
        if (sha256(modelBytes.data(), modelBytes.size()) != modelSha) {
            throw std::runtime_error("Unexpected ONNX model SHA-256 for FFSCN 13-stage");
        }
    }
    result.iq = readPrefix<std::int16_t>(request.datFile, std::size_t(sampleCount) * 2);
    result.inputSha256 = sha256(result.iq.data(), result.iq.size() * sizeof(std::int16_t));
    if (progress) std::cout << "Computing " << frameCount << " CPU STFT frames" << std::endl;
    result.spectra = makeSpectra(result.iq);
    result.stftSeconds = seconds(start);
    const auto forwardStart = Clock::now();
    const auto cudaDir = request.cudaDirectory.empty() ? fs::path{} : fs::absolute(request.cudaDirectory);
    result.forward = infer(model, fs::absolute(request.ortDirectory), cudaDir,
                           fs::absolute(diagnostics), result.spectra, request.device, progress);
    result.forwardSeconds = seconds(forwardStart);
    const auto localizationStart = Clock::now();
    result.candidates.reserve(windowCount);
    for (int i = 0; i < windowCount; ++i) {
        result.candidates.push_back(decode(result.forward.heads.data() + std::size_t(i) * 3 * headWidth));
    }
    result.coarseTracks = trackCandidates(result.candidates);
    result.localizedTracks = result.coarseTracks;
    result.noiseFloorDb = frequencyRefine(result.spectra, result.localizedTracks);
    result.localizationSeconds = seconds(localizationStart);
    return result;
}

RefinedPass refineDetection(const PreparedDetection& input, BandwidthMode mode, bool progress) {
    RefinedPass pass;
    pass.beforeFusion.reserve(input.coarseTracks.size());
    if (progress) std::cout << "Refining " << input.coarseTracks.size() << " tracks on CPU" << std::endl;
    for (std::size_t i = 0; i < input.coarseTracks.size(); ++i) {
        const auto coarseBand = input.coarseTracks[i].frequency;
        auto track = input.localizedTracks[i];
        if (mode == BandwidthMode::Coarse) track.frequency = withCoarseBandwidth(coarseBand, track.frequency);
        pass.beforeFusion.push_back(refineTrack(track, coarseBand, input.iq, input.spectra));
        if (progress && pass.beforeFusion.size() % 20 == 0) {
            std::cout << "Refined " << pass.beforeFusion.size() << '/' << input.coarseTracks.size() << std::endl;
        }
    }
    pass.records = fuseEvents(pass.beforeFusion, mode);
    return pass;
}

api::DetectionResults api::detect(const Request& request) {
    const DiagnosticScratch scratch;
    auto prepared = prepareDetection(request, scratch.path, false);
    DetectionResults output;
    output.sampleRateHz = sampleRate;
    output.samplesRead = sampleCount;
    output.processedWindows = windowCount;
    output.inputSha256 = std::move(prepared.inputSha256);
    output.modelSha256 = modelSha;
    const auto& evidence = prepared.forward.evidence;
    output.runtime.device = evidence.at("provider") == "CUDAExecutionProvider" ? Device::Cuda : Device::Cpu;
    output.runtime.version = evidence.at("version").get<std::string>();
    if (evidence.at("fallbackReason").is_string()) {
        output.runtime.fallbackReason = evidence.at("fallbackReason").get<std::string>();
    }
    std::vector<float>{}.swap(prepared.forward.heads);
    std::vector<std::vector<Band>>{}.swap(prepared.candidates);
    output.coarse.reserve(prepared.coarseTracks.size());
    for (const auto& track : prepared.coarseTracks) {
        double total = 0;
        float highest = 0;
        for (const auto& [id, bands] : track.windows) {
            const auto best = std::max_element(bands.begin(), bands.end(),
                                               [](const Band& a, const Band& b) { return a.score < b.score; });
            total += best->score;
            highest = std::max(highest, best->score);
        }
        output.coarse.push_back({apiTime(track.nominal), apiBand(track.frequency),
                                 total / double(track.windows.size()), highest});
    }
    output.refined = publicRecords(refineDetection(prepared, BandwidthMode::Refined, false).records);
    output.coarseBandwidthRefined = publicRecords(refineDetection(prepared, BandwidthMode::Coarse, false).records);
    return output;
}
}  // namespace ffscn
