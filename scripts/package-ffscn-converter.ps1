# Build and assemble the portable (green) FFSCN converter bundle.
#
# The bundle contains only the Qt Widgets tool, its Qt/CRT runtime and the
# Python conversion scripts. Python, PyTorch, TensorRT, the CUDA runtime and an
# NVIDIA GPU stay external, exactly as documented for the converter.
[CmdletBinding()]
param(
    [ValidateSet('Debug', 'Release')]
    [string]$Configuration = 'Release',
    [string]$QtRoot = $env:SS_QT_ROOT,
    [string]$OutputRoot = '',
    [switch]$SkipBuild,
    [switch]$SkipZip
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$preset = if ($Configuration -eq 'Release') { 'local-release' } else { 'local-debug' }
$buildDirectory = Join-Path $repo "out/vs2026-qt611-$($Configuration.ToLower())"
$outputPrefix = 'vs2026-qt611'
$binaryDirectory = Join-Path $repo "out/$outputPrefix-$($Configuration.ToLower())_bin"
$exe = Join-Path $binaryDirectory 'SignalStudioFfscnConverter.exe'

if ([string]::IsNullOrWhiteSpace($OutputRoot)) {
    $OutputRoot = Join-Path $repo 'out/tasks/ffscn-converter/portable'
}
$staging = Join-Path $OutputRoot 'FFSCN-Converter'
$archive = Join-Path $OutputRoot 'FFSCN-Converter-portable.zip'

if (-not $SkipBuild) {
    Write-Host "Configuring and building $Configuration converter..."
    cmake --preset $preset | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'cmake configure failed' }
    cmake --build $buildDirectory --config $Configuration --target SignalStudioFfscnConverter | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'cmake build failed' }
}
if (-not (Test-Path $exe)) {
    throw "Converter executable not found: $exe"
}

if ([string]::IsNullOrWhiteSpace($QtRoot)) {
    throw 'Qt root is unknown. Pass -QtRoot <Qt 6.11.1 prefix> or set SS_QT_ROOT.'
}
$windeployqt = Get-ChildItem -Path (Join-Path $QtRoot 'bin') -Filter 'windeployqt.exe' -ErrorAction Stop |
    Select-Object -First 1
if (-not $windeployqt) { throw "windeployqt.exe not found under $QtRoot\bin" }

if (Test-Path $staging) { Remove-Item -Recurse -Force $staging }
New-Item -ItemType Directory -Force -Path $staging | Out-Null
New-Item -ItemType Directory -Force -Path (Join-Path $staging 'tools/detection') | Out-Null

Write-Host 'Deploying Qt runtime...'
$deployArgs = @(
    '--release', '--no-translations', '--compiler-runtime',
    '--include-plugins', 'qoffscreen,qminimal',
    '--dir', $staging, $exe
)
& $windeployqt.FullName @deployArgs | Out-Host
if ($LASTEXITCODE -ne 0) { throw 'windeployqt failed' }

Copy-Item -LiteralPath $exe -Destination $staging

# The build already staged the exact Debug/Release CRT selected from the
# installed Visual Studio; reuse those files so the bundle never relies on a
# machine-wide VC runtime.
$crt = Get-ChildItem -Path $binaryDirectory -Filter '*.dll' |
    Where-Object { $_.Name -match '^(msvcp|vcruntime|concrt|vccorlib|ucrtbase)' }
foreach ($dll in $crt) {
    Copy-Item -LiteralPath $dll.FullName -Destination $staging -Force
}

$scripts = @(
    'ffscn_convert.py', 'ffscn_architecture.py', 'ffscn_onnx.py',
    'model_ffscn.py', 'model_dynamic_package.py', 'model_probe.py'
)
foreach ($name in $scripts) {
    $source = Join-Path $repo "tools/detection/$name"
    if (-not (Test-Path $source)) { throw "Missing conversion script: $source" }
    Copy-Item -LiteralPath $source -Destination (Join-Path $staging 'tools/detection')
}

$readme = @"
FFSCN 引擎转换工具（绿色免安装版）
==================================

运行：双击 SignalStudioFfscnConverter.exe。无需安装；整个目录可复制到任意路径。
本包已包含 Qt 运行库与 MSVC 运行库，不包含 Python / PyTorch / TensorRT。

运行转换前请准备（外部环境）：
1. Python 3.12（建议），并在其中安装：
   pip install torch --index-url https://download.pytorch.org/whl/cu128
   pip install onnx onnxruntime tensorrt==10.11.0.33 numpy
   仅转换现成 ONNX 时可不装 PyTorch；onnxruntime 用于 CPU 对照。
2. TensorRT 10.11 Python 绑定目录（工具会自动探测本机常见位置）。
3. NVIDIA RTX 5060 Laptop GPU、驱动与 CUDA 12.9 运行时（与生产契约一致）。

使用：
- 模型文件支持 PyTorch 权重（.pth/.pt）或 ONNX 模型（.onnx）。
- PyTorch 转换成功后只保留 ONNX、TensorRT 引擎、manifest.json 与转换报告，
  时序缓存、参考张量和中间清单会自动清理。
- 产物默认写在模型同一目录；也可另选输出目录。
- 需要上传到主程序时，在安装步骤选择主程序部署目录（其下含 detection-models）。

限制：应用加载器只接受 down_nums=11（ffscn-gui-iq-v1）与
down_nums=13（ffscn-hy-131072-v1）；其它架构可检查，但不能转换或安装。
"@
Set-Content -LiteralPath (Join-Path $staging 'README-绿色版.txt') -Value $readme -Encoding UTF8

$total = (Get-ChildItem -Recurse -File $staging | Measure-Object -Property Length -Sum).Sum
Write-Host ("Portable directory: {0} ({1:N1} MiB)" -f $staging, ($total / 1MB))

if (-not $SkipZip) {
    if (Test-Path $archive) { Remove-Item -Force $archive }
    Compress-Archive -Path (Join-Path $staging '*') -DestinationPath $archive -CompressionLevel Optimal
    $archiveSize = (Get-Item $archive).Length
    Write-Host ("Archive: {0} ({1:N1} MiB)" -f $archive, ($archiveSize / 1MB))
}
