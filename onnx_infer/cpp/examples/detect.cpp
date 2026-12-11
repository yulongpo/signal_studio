// Define this macro in exactly one translation unit.
#define FFSCN_INFER_IMPLEMENTATION
#include "ffscn_infer.hpp"

#include <iostream>
#include <stdexcept>
#include <string_view>

int wmain(int argc, wchar_t** argv) {
    if (argc < 4 || argc > 6) {
        std::cerr << "Usage: ffscn_example <IQ.dat> <model.onnx> <ORT DLL dir> [auto|cuda|cpu] [CUDA DLL dir]\n";
        return 2;
    }
    try {
        ffscn::api::Request request{argv[1], argv[2], argv[3]};
        if (argc >= 5) {
            const std::wstring_view device = argv[4];
            if (device == L"cuda") request.device = ffscn::api::Device::Cuda;
            else if (device == L"cpu") request.device = ffscn::api::Device::Cpu;
            else if (device != L"auto") throw std::invalid_argument("Invalid device");
        }
        if (argc == 6) request.cudaDirectory = argv[5];
        const auto result = ffscn::api::detect(request);
        const auto activityCount = [](const auto& detections) {
            std::size_t count = 0;
            for (const auto& detection : detections) count += detection.activity.size();
            return count;
        };
        std::cout << "ORT " << result.runtime.version
                  << ", device " << (result.runtime.device == ffscn::api::Device::Cuda ? "CUDA" : "CPU")
                  << ", windows " << result.processedWindows << '\n';
        if (!result.runtime.fallbackReason.empty()) std::cout << result.runtime.fallbackReason << '\n';
        std::cout << "Coarse tracks: " << result.coarse.size()
                  << "\nRefined records: " << result.refined.size()
                  << ", activities: " << activityCount(result.refined)
                  << "\nCoarse-bandwidth records: " << result.coarseBandwidthRefined.size()
                  << ", activities: " << activityCount(result.coarseBandwidthRefined) << '\n';
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
