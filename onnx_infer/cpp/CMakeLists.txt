cmake_minimum_required(VERSION 3.21)
project(FfscnOnnx LANGUAGES CXX)

if(NOT CMAKE_GENERATOR STREQUAL "Visual Studio 16 2019"
   OR NOT CMAKE_VS_PLATFORM_TOOLSET STREQUAL "v142"
   OR NOT CMAKE_SIZEOF_VOID_P EQUAL 8
   OR NOT MSVC_VERSION EQUAL 1929
   OR NOT CMAKE_VS_PLATFORM_TOOLSET_HOST_ARCHITECTURE STREQUAL "x64")
    message(FATAL_ERROR "Use the local VS 2019 x64 compiler: -G \"Visual Studio 16 2019\" -A x64 -T v142,host=x64")
endif()

set(FFSCN_DEPS "${CMAKE_CURRENT_SOURCE_DIR}/../../out/toolchains/onnx-infer-cpp"
    CACHE PATH "Directory containing the pinned ONNX Runtime, pocketfft and JSON headers")

add_executable(ffscn_onnx main.cpp pipeline.cpp ort_runner.cpp spectrum.cpp tracking.cpp refinement.cpp)
target_compile_features(ffscn_onnx PRIVATE cxx_std_17)
target_compile_options(ffscn_onnx PRIVATE /W4 /permissive- /utf-8 /fp:precise)
target_compile_definitions(ffscn_onnx PRIVATE NOMINMAX WIN32_LEAN_AND_MEAN)
target_include_directories(ffscn_onnx SYSTEM PRIVATE "${FFSCN_DEPS}/include")
target_link_libraries(ffscn_onnx PRIVATE bcrypt)
