cmake_minimum_required(VERSION 3.21)
project(FfscnHeaderExample LANGUAGES CXX)

add_executable(ffscn_example detect.cpp)
target_include_directories(ffscn_example PRIVATE "${CMAKE_CURRENT_SOURCE_DIR}/../include")
target_compile_features(ffscn_example PRIVATE cxx_std_17)
if(MSVC)
    target_compile_options(ffscn_example PRIVATE /utf-8 /permissive- /fp:precise)
endif()

add_custom_command(TARGET ffscn_example POST_BUILD
    COMMAND "${CMAKE_COMMAND}" -E copy_directory
            "${CMAKE_CURRENT_SOURCE_DIR}/../runtime/crt"
            "$<TARGET_FILE_DIR:ffscn_example>")
