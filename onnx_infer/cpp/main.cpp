#include "ffscn.hpp"

#include <fstream>
#include <iomanip>
#include <iostream>
#include <stdexcept>
#include <string_view>

namespace ffscn {
namespace {
struct Options {
    fs::path input, model, output, ortDir, cudaDir;
    Device device = Device::Auto;
    BandwidthMode bandwidth = BandwidthMode::Coarse;
};

void usage() {
    std::cout << "ffscn_onnx --input <DAT> --model <ONNX> --output <new directory> "
                 "--ort-dir <ONNX Runtime DLL directory> [--cuda-dll-dir <directory>] "
                 "[--device auto|cuda|cpu] [--bandwidth-mode coarse|refined]\n";
}

Options arguments(int argc, wchar_t** argv) {
    Options options;
    if (argc <= 1 || argc % 2 != 1) throw std::runtime_error("Missing or incomplete arguments");
    for (int i = 1; i < argc; i += 2) {
        const std::wstring_view key = argv[i], value = argv[i + 1];
        if (key == L"--input") options.input = value;
        else if (key == L"--model") options.model = value;
        else if (key == L"--output") options.output = value;
        else if (key == L"--ort-dir") options.ortDir = value;
        else if (key == L"--cuda-dll-dir") options.cudaDir = value;
        else if (key == L"--device") {
            if (value == L"auto") options.device = Device::Auto;
            else if (value == L"cuda") options.device = Device::Cuda;
            else if (value == L"cpu") options.device = Device::Cpu;
            else throw std::runtime_error("Invalid device. Select auto, cuda or cpu");
        } else if (key == L"--bandwidth-mode") {
            if (value == L"coarse") options.bandwidth = BandwidthMode::Coarse;
            else if (value == L"refined") options.bandwidth = BandwidthMode::Refined;
            else throw std::runtime_error("Invalid bandwidth mode. Select coarse or refined");
        } else {
            throw std::runtime_error("Unknown argument: " + fs::path(key).u8string());
        }
    }
    if (options.input.empty() || options.model.empty() || options.output.empty() || options.ortDir.empty()) {
        throw std::runtime_error("Input, model, output and ORT DLL directory are required");
    }
    options.input = fs::absolute(options.input);
    options.model = fs::absolute(options.model);
    options.output = fs::absolute(options.output);
    options.ortDir = fs::absolute(options.ortDir);
    if (!options.cudaDir.empty()) options.cudaDir = fs::absolute(options.cudaDir);
    return options;
}

void writeJson(const fs::path& path, const Json& json) {
    std::ofstream out(path, std::ios::binary);
    out << json.dump(2, ' ', false, Json::error_handler_t::replace) << '\n';
    if (!out) throw std::runtime_error("Cannot write " + path.u8string());
}

Json regionJson(const Region& item) {
    return Json::array({item.time.first, item.time.second, item.band.first, item.band.second});
}

Json bandJson(Frequency band) {
    return Json::array({band.first, band.second});
}

Json recordsJson(const std::vector<Record>& records, std::string_view prefix) {
    Json all = Json::array();
    for (std::size_t i = 0; i < records.size(); ++i) {
        const auto& row = records[i];
        Json segments = Json::array();
        Json coarseBands = Json::array();
        for (const auto& segment : row.segments) {
            segments.push_back(regionJson(segment));
            coarseBands.push_back(bandJson(segment.coarseBand));
        }
        Json windows = Json::object();
        for (const auto& [id, score] : row.windows) windows[std::to_string(id)] = score;
        all.push_back({
            {"recordId", std::string(prefix) + std::to_string(i + 1)},
            {"observation", regionJson(row.observation)},
            {"segments", std::move(segments)}, {"windows", std::move(windows)},
            {"coarseObservationBandHz", bandJson(row.observation.coarseBand)},
            {"coarseSegmentBandsHz", std::move(coarseBands)},
            {"scoreMean", row.scoreMean ? Json(*row.scoreMean) : Json(nullptr)},
            {"scoreMax", row.scoreMax ? Json(*row.scoreMax) : Json(nullptr)},
            {"refineStatus", row.reason.empty() ? "applied" : "fallback"},
            {"fallbackReason", row.reason}, {"sampleRoute", row.route},
        });
    }
    return all;
}

void writeCsv(const fs::path& path, const std::vector<Record>& records) {
    std::ofstream out(path, std::ios::binary);
    out << "\xEF\xBB\xBF"
        << "recordId,kind,startSample,endSample,startSeconds,endSeconds,lowerHz,upperHz,"
           "scoreMean,scoreMax,refineStatus,fallbackReason\n"
        << std::setprecision(17);
    for (std::size_t i = 0; i < records.size(); ++i) {
        const auto& record = records[i];
        const auto emit = [&](const Region& region, const char* kind) {
            out << "cpp-" << i + 1 << ',' << kind << ',' << region.time.first << ',' << region.time.second << ','
                << double(region.time.first) / sampleRate << ',' << double(region.time.second) / sampleRate << ','
                << region.band.first << ',' << region.band.second << ',';
            if (record.scoreMean) out << *record.scoreMean;
            out << ',';
            if (record.scoreMax) out << *record.scoreMax;
            out << ',' << (record.reason.empty() ? "applied" : "fallback") << ',' << record.reason << '\n';
        };
        if (record.segments.empty()) emit(record.observation, "observation");
        for (const auto& segment : record.segments) emit(segment, "activity");
    }
    if (!out) throw std::runtime_error("Cannot write " + path.u8string());
}

void run(const Options& config) {
    const auto start = Clock::now();
    if (!fs::create_directories(config.output)) throw std::runtime_error("Output directory already exists");
    const api::Request request{config.input, config.model, config.ortDir, config.cudaDir, config.device};
    auto prepared = prepareDetection(request, config.output, true);
    {
        std::ofstream out(config.output / "heads.f32", std::ios::binary);
        out.write(reinterpret_cast<const char*>(prepared.forward.heads.data()),
                  static_cast<std::streamsize>(prepared.forward.heads.size() * sizeof(float)));
        if (!out) throw std::runtime_error("Cannot write heads.f32");
    }
    Json windows = Json::array();
    for (int i = 0; i < windowCount; ++i) {
        Json bands = Json::array();
        for (const auto& band : prepared.candidates[i]) {
            bands.push_back({{"lowerBin", band.span.first}, {"upperBin", band.span.second},
                             {"score", band.score}, {"peakIndex", band.peak}});
        }
        windows.push_back({{"windowId", i}, {"firstFrame", i * step}, {"candidates", std::move(bands)}});
    }
    writeJson(config.output / "windows.json", windows);
    const auto refineStart = Clock::now();
    const auto refined = refineDetection(prepared, config.bandwidth, true);
    writeJson(config.output / "pre-fusion.json", recordsJson(refined.beforeFusion, "track-"));
    writeCsv(config.output / "result.csv", refined.records);
    const Json parameters{
        {"scoreThreshold", 0.2}, {"nmsIou", nmsIou}, {"topK", topK}, {"bandwidthMarginDb", noiseMarginDb},
        {"timeStrategy", "sample"}, {"splitBursts", true}, {"sampleEdgeRatio", 0.6}, {"smoothSeconds", 0.001},
        {"minOnSeconds", 0.001}, {"minOffSeconds", 0.001}, {"batchSize", batchSize}, {"minHits", minHits},
        {"maxMiss", 1}, {"mergeFrequencyHz", 0}, {"coarseSplitGapSeconds", 0.02}, {"coarseMinBurstSeconds", 0.01},
    };
    std::vector<int> batches(windowCount / batchSize, batchSize);
    if constexpr (windowCount % batchSize != 0) batches.push_back(windowCount % batchSize);
    const double totalSeconds = seconds(start);
    writeJson(config.output / "result.json", {
        {"source", config.input.u8string()}, {"sliceSha256", prepared.inputSha256},
        {"sampleRateHz", sampleRate}, {"samples", sampleCount}, {"centerFrequencyHz", 0},
        {"bytes", prepared.iq.size() * sizeof(std::int16_t)}, {"model", config.model.u8string()},
        {"onnxSha256", modelSha}, {"profileId", "ffscn-hy-131072-v1"},
        {"frames", frameCount}, {"windows", windowCount}, {"batchSizes", batches},
        {"parameters", parameters}, {"sampleEnergyMode", "Auto"},
        {"bandwidthMode", config.bandwidth == BandwidthMode::Coarse ? "coarse" : "refined"},
        {"spectrumMode", "ModelDefault"}, {"globalNoiseFloorDb", prepared.noiseFloorDb},
        {"runtime", std::move(prepared.forward.evidence)}, {"compilerMsvcFullVersion", _MSC_FULL_VER},
        {"seconds", {{"stageStft", prepared.stftSeconds}, {"onnxStage", prepared.forwardSeconds},
                     {"trackingAndFrequency", prepared.localizationSeconds}, {"total", totalSeconds},
                     {"timeRefinementAndFusion", seconds(refineStart)}}},
        {"records", recordsJson(refined.records, "cpp-")},
    });
    std::cout << "Published " << refined.records.size() << " records" << std::endl;
}
}  // namespace
}  // namespace ffscn

int wmain(int argc, wchar_t** argv) {
    static_assert(sizeof(void*) == 8 && _MSC_VER == 1929, "Requires Visual Studio 2019 x64");
    if (argc == 2 && std::wstring_view(argv[1]) == L"--help") {
        ffscn::usage();
        return 0;
    }
    try {
        ffscn::run(ffscn::arguments(argc, argv));
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        ffscn::usage();
        return 1;
    }
}
