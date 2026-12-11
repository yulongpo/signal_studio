#include "ffscn.hpp"

#include <windows.h>

#define ORT_API_MANUAL_INIT
#include <onnxruntime_cxx_api.h>

#include <fstream>
#include <iostream>
#include <memory>
#include <mutex>

namespace ffscn {
namespace {
class Runtime {
public:
    explicit Runtime(const fs::path& directory) {
        const auto path = directory / L"onnxruntime.dll";
        module_ = LoadLibraryExW(path.c_str(), nullptr,
                                LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS);
        if (!module_) {
            throw std::runtime_error("Cannot load onnxruntime.dll: Win32 error " +
                                     std::to_string(GetLastError()));
        }
        using ApiFunction = decltype(&OrtGetApiBase);
        const auto getBase = reinterpret_cast<ApiFunction>(GetProcAddress(module_, "OrtGetApiBase"));
        const auto* base = getBase ? getBase() : nullptr;
        const auto* api = base ? base->GetApi(ORT_API_VERSION) : nullptr;
        if (!api) {
            FreeLibrary(module_);
            throw std::runtime_error("ONNX Runtime C API version is incompatible");
        }
        version = base->GetVersionString();
        Ort::InitApi(api);
    }
    ~Runtime() { FreeLibrary(module_); }
    Runtime(const Runtime&) = delete;
    Runtime& operator=(const Runtime&) = delete;
    std::string version;
private:
    HMODULE module_ = nullptr;
};

class ProviderLibrary {
public:
    explicit ProviderLibrary(const fs::path& path)
        : module_(LoadLibraryExW(path.c_str(), nullptr,
                                 LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_DEFAULT_DIRS)) {
        if (!module_) {
            const auto error = GetLastError();
            throw std::runtime_error("Cannot load " + path.filename().u8string() +
                                     ": Win32 error " + std::to_string(error));
        }
    }
    ~ProviderLibrary() { FreeLibrary(module_); }
    ProviderLibrary(const ProviderLibrary&) = delete;
    ProviderLibrary& operator=(const ProviderLibrary&) = delete;
private:
    HMODULE module_;
};

class DllDirectory {
public:
    explicit DllDirectory(const fs::path& path) {
        if (!path.empty()) {
            cookie_ = AddDllDirectory(path.c_str());
            if (!cookie_) {
                throw std::runtime_error("Cannot register DLL directory: " +
                                         std::to_string(GetLastError()));
            }
        }
    }
    ~DllDirectory() { if (cookie_) RemoveDllDirectory(cookie_); }
    DllDirectory(const DllDirectory&) = delete;
    DllDirectory& operator=(const DllDirectory&) = delete;
private:
    DLL_DIRECTORY_COOKIE cookie_ = nullptr;
};

void enableCuda(Ort::SessionOptions& session) {
    const auto& api = Ort::GetApi();
    OrtCUDAProviderOptionsV2* handle = nullptr;
    Ort::ThrowOnError(api.CreateCUDAProviderOptions(&handle));
    const std::unique_ptr<OrtCUDAProviderOptionsV2, decltype(api.ReleaseCUDAProviderOptions)>
        options(handle, api.ReleaseCUDAProviderOptions);
    const char* keys[] = {"device_id", "use_tf32"};
    const char* values[] = {"0", "0"};
    Ort::ThrowOnError(api.UpdateCUDAProviderOptions(options.get(), keys, values, 2));
    session.AppendExecutionProvider_CUDA_V2(*options);
    session.AddConfigEntry("session.disable_cpu_ep_fallback", "1");
}

Forward runForward(const Ort::Env& environment, const fs::path& model, const fs::path& output,
                   const std::vector<float>& spectra, bool cuda, const std::string& version,
                   bool progress) {
    const std::string provider = cuda ? "CUDAExecutionProvider" : "CPUExecutionProvider";
    const fs::path prefix = output / (cuda ? "ort-cuda" : "ort-cpu");
    Ort::SessionOptions options;
    options.SetIntraOpNumThreads(cuda ? 2 : 6);
    options.SetInterOpNumThreads(1);
    options.SetGraphOptimizationLevel(GraphOptimizationLevel::ORT_ENABLE_ALL);
    options.EnableProfiling(prefix.c_str());
    if (cuda) enableCuda(options);
    Ort::Session session(environment, model.c_str(), options);
    Ort::AllocatorWithDefaultOptions allocator;
    if (session.GetInputCount() != 1 ||
        std::string(session.GetInputNameAllocated(0, allocator).get()) != "spectrum") {
        throw std::runtime_error("Unexpected FFSCN ONNX input");
    }
    const auto memory = Ort::MemoryInfo::CreateCpu(OrtArenaAllocator, OrtMemTypeDefault);
    const char* inputs[] = {"spectrum"};
    const char* outputs[] = {"hm", "bw", "off"};
    std::vector<float> heads(std::size_t(windowCount) * 3 * headWidth);
    double inferenceSeconds = 0;
    for (int i = 0; i < windowCount; i += batchSize) {
        const int batch = std::min(batchSize, windowCount - i);
        auto tensor = modelInput(spectra, i, batch);
        const std::array<std::int64_t, 4> shape{batch, 1, framesPerWindow, fftSize};
        auto value = Ort::Value::CreateTensor<float>(memory, tensor.data(), tensor.size(),
                                                      shape.data(), shape.size());
        const auto started = Clock::now();
        auto result = session.Run(Ort::RunOptions{nullptr}, inputs, &value, 1, outputs, 3);
        inferenceSeconds += seconds(started);
        const std::vector<std::int64_t> expected{batch, 1, 1, headWidth};
        for (int head = 0; head < 3; ++head) {
            const auto info = result[head].GetTensorTypeAndShapeInfo();
            if (info.GetElementType() != ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT ||
                info.GetShape() != expected) {
                throw std::runtime_error("Unexpected FFSCN ONNX output shape or type");
            }
            const auto* raw = result[head].GetTensorData<float>();
            for (int j = 0; j < batch; ++j) {
                std::copy_n(raw + j * headWidth, headWidth,
                            heads.data() + (std::size_t(i + j) * 3 + head) * headWidth);
            }
        }
        if (progress && i % 40 == 0) {
            std::cout << provider << " windows " << i + batch << '/' << windowCount << std::endl;
        }
    }
    if (!std::all_of(heads.begin(), heads.end(), [](float v) { return std::isfinite(v); })) {
        throw std::runtime_error("Nonfinite model output");
    }
    auto profileName = session.EndProfilingAllocated(allocator);
    const fs::path profile = fs::u8path(profileName.get());
    std::ifstream profileStream(profile);
    const auto events = Json::parse(profileStream);
    std::map<std::string, int> operators;
    bool convolution = false;
    for (const auto& event : events) {
        if (event.value("cat", "") != "Node" || !event.contains("args")) continue;
        const auto& args = event["args"];
        if (!args.contains("provider")) continue;
        const auto actual = args.at("provider").get<std::string>();
        const auto op = args.at("op_name").get<std::string>();
        if (actual != provider) throw std::runtime_error("The ORT profile contains an unexpected provider: " + actual);
        ++operators[actual + "/" + op];
        convolution |= op.find("Conv") != std::string::npos;
    }
    if (!convolution) throw std::runtime_error("ORT profiling did not verify convolution execution");
    return {std::move(heads), {
        {"version", version}, {"provider", provider}, {"profile", profile.filename().u8string()},
        {"inferenceSeconds", inferenceSeconds}, {"nodeExecutions", operators},
        {"useTf32", false}, {"processedWindows", windowCount},
    }};
}
}  // namespace

Forward infer(const fs::path& model, const fs::path& ortDir, const fs::path& cudaDir,
              const fs::path& output, const std::vector<float>& spectra, Device requested,
              bool progress) {
    // The C++ ORT binding selects its API table globally in this binary.
    static std::mutex ortMutex;
    const std::lock_guard<std::mutex> lock(ortMutex);
    Runtime runtime(ortDir);
    const DllDirectory ortSearch(ortDir);
    const Ort::Env environment(ORT_LOGGING_LEVEL_ERROR, "ffscn_onnx");
    std::string fallback;
    if (requested != Device::Cpu) {
        try {
            const DllDirectory cudaSearch(cudaDir);
            // Load app-local CUDA libraries without changing the host's default
            // DLL search policy. ORT must initialize its own provider DLL.
            std::vector<std::unique_ptr<ProviderLibrary>> cudaLibraries;
            if (!cudaDir.empty()) {
                const wchar_t* names[] = {
                    L"cudart64_13.dll", L"nvJitLink_130_0.dll", L"nvrtc64_130_0.dll",
                    L"cublasLt64_13.dll", L"cublas64_13.dll", L"cufft64_12.dll",
                    L"zlibwapi.dll", L"cudnn64_9.dll", L"cudnn_graph64_9.dll",
                    L"cudnn_ops64_9.dll", L"cudnn_cnn64_9.dll", L"cudnn_adv64_9.dll",
                    L"cudnn_heuristic64_9.dll", L"cudnn_engines_precompiled64_9.dll",
                    L"cudnn_engines_runtime_compiled64_9.dll",
                };
                for (const auto* name : names) {
                    const auto path = cudaDir / name;
                    if (fs::is_regular_file(path)) cudaLibraries.push_back(std::make_unique<ProviderLibrary>(path));
                }
            }
            auto result = runForward(environment, model, output, spectra, true, runtime.version, progress);
            result.evidence["requestedDevice"] = requested == Device::Auto ? "auto" : "cuda";
            result.evidence["fallbackReason"] = nullptr;
            return result;
        } catch (const std::exception& error) {
            if (requested == Device::Cuda) throw;
            fallback = error.what();
            if (progress) {
                std::cerr << "CUDA attempt failed. Restarting inference on CPU: " << fallback << std::endl;
            }
        }
    }
    auto result = runForward(environment, model, output, spectra, false, runtime.version, progress);
    result.evidence["requestedDevice"] = requested == Device::Auto ? "auto" : "cpu";
    result.evidence["fallbackReason"] = fallback.empty() ? Json(nullptr) : Json(fallback);
    return result;
}
}  // namespace ffscn
