param(
    [string]$Destination = (Join-Path $PSScriptRoot '../../out/toolchains/onnx-infer-cpp')
)

$ErrorActionPreference = 'Stop'
$include = Join-Path $Destination 'include'
New-Item -ItemType Directory -Path $include -Force | Out-Null

$ort = 'https://raw.githubusercontent.com/microsoft/onnxruntime/v1.27.0/include/onnxruntime/core/session'
$pocketfft = 'https://raw.githubusercontent.com/mreineck/pocketfft/2b80f5e8f323e5c5f5aa8f4f579265d9c364728d'
$sources = [ordered]@{
    'onnxruntime_c_api.h' = "$ort/onnxruntime_c_api.h"
    'onnxruntime_ep_c_api.h' = "$ort/onnxruntime_ep_c_api.h"
    'onnxruntime_cxx_api.h' = "$ort/onnxruntime_cxx_api.h"
    'onnxruntime_cxx_inline.h' = "$ort/onnxruntime_cxx_inline.h"
    'onnxruntime_float16.h' = "$ort/onnxruntime_float16.h"
    'pocketfft_hdronly.h' = "$pocketfft/pocketfft_hdronly.h"
    'json.hpp' = 'https://raw.githubusercontent.com/nlohmann/json/v3.12.0/single_include/nlohmann/json.hpp'
}

foreach ($item in $sources.GetEnumerator()) {
    $path = Join-Path $include $item.Key
    $temporary = "$path.partial"
    Invoke-WebRequest -Uri $item.Value -OutFile $temporary
    Move-Item -LiteralPath $temporary -Destination $path -Force
}
