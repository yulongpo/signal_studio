[CmdletBinding()]
param(
    [string]$Preset,
    [string]$ModelBin,
    [string]$GpuDspRoot,
    [string]$NoticesDirectory,
    [ValidateRange(1,32)][int]$Jobs = 8
)
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
$work = Join-Path $repo 'out/tasks/portable-green'
$build = Join-Path $work 'build'
$bin = Join-Path $work 'runtime-release_bin'
if (!$ModelBin) { $ModelBin = Join-Path $repo 'out/vs2026-qt611-release_bin' }
if (!$GpuDspRoot) { $GpuDspRoot = Join-Path $repo 'out/toolchains/gpu-dsp-cu124/runtime' }
if (!$NoticesDirectory) { $NoticesDirectory = Join-Path $repo 'resources/portable-notices' }
if (!$Preset) {
    $Preset = 'vs2026-qt611-release'
    $local = Join-Path $repo 'CMakeUserPresets.json'
    if ((Test-Path $local) -and ((Get-Content $local -Raw | ConvertFrom-Json).configurePresets.name -contains 'local-release')) {
        $Preset = 'local-release'
    }
}
function Invoke-Checked([string]$Exe, [string[]]$Arguments) {
    & $Exe @Arguments | ForEach-Object { Write-Host $_ }
    if ($LASTEXITCODE -ne 0) { throw "$Exe exited with $LASTEXITCODE" }
}
function Stage-File($Source, $Destination) {
    if (!(Test-Path -LiteralPath $Source -PathType Leaf)) { throw "Missing runtime input: $Source" }
    [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($Destination)) | Out-Null
    [IO.File]::Copy($Source,$Destination,$false)
}

[IO.Directory]::CreateDirectory($work) | Out-Null
$lock = [IO.File]::Open((Join-Path $work 'pack.lock'),'OpenOrCreate','ReadWrite','None')
Push-Location $repo
try {
    $stamp = [DateTimeOffset]::Now.ToString('yyyyMMdd-HHmmss')
    Invoke-Checked cmake @('--preset',$Preset,'-B',$build,'-DSS_BUILD_TESTS=OFF','-DSS_DEPLOY_RUNTIME=ON',
        '-DSS_OUTPUT_PREFIX=tasks/portable-green/runtime',"-DSS_GPU_DSP_RUNTIME_ROOT=$GpuDspRoot")
    Invoke-Checked cmake @('--build',$build,'--config','Release','--target','SignalStudio','--parallel',"$Jobs")
    $name = "SignalStudio-Windows-x64-Green-$stamp"
    $stage = Join-Path $work "stage/$name"
    [IO.Directory]::CreateDirectory($stage) | Out-Null
    foreach ($file in @('SignalStudio.exe','SignalStudioDetectionWorker.exe','qt.conf','Qt6Core.dll','Qt6Gui.dll','Qt6Widgets.dll',
        'msvcp140.dll','vcruntime140.dll','vcruntime140_1.dll','mkl_rt.3.dll','mkl_core.3.dll','mkl_def.3.dll','mkl_intel_thread.3.dll',
        'libiomp5md.dll','libimalloc.dll','SignalStudioGpuDspCuda.dll','cufft64_11.dll','nvJitLink_120_0.dll','platforms/qwindows.dll')) {
        Stage-File (Join-Path $bin $file) (Join-Path $stage $file)
    }
    # Include runtime libraries deployed by windeployqt/MKL, never test tools or historical engines.
    foreach ($file in Get-ChildItem $bin -File -Filter '*.dll') {
        if ($file.Name -match '^(Qt6(Network|OpenGL|Svg)|mkl_[a-zA-Z0-9_.]+|msvcp140[a-zA-Z0-9_]*|vcruntime140[a-zA-Z0-9_]*|vccorlib140|concrt140|opengl32sw|D3Dcompiler_47|dxcompiler|dxil)\.dll$' -and
            !(Test-Path (Join-Path $stage $file.Name))) { Stage-File $file.FullName (Join-Path $stage $file.Name) }
    }
    foreach ($directory in @('platforms','generic','iconengines','imageformats','styles','networkinformation','tls')) {
        $pluginDir = Join-Path $bin $directory
        if (Test-Path $pluginDir) {
            foreach ($file in Get-ChildItem $pluginDir -File -Filter '*.dll') {
                $destination = Join-Path $stage "$directory/$($file.Name)"
                if (!(Test-Path $destination)) { Stage-File $file.FullName $destination }
            }
        }
    }
    foreach ($file in @('nvinfer_10.dll','cudart64_12.dll','detection-models/LICENSE.TensorRT.txt','detection-models/LICENSE.CUDA.txt')) {
        Stage-File (Join-Path $ModelBin $file) (Join-Path $stage $file)
    }
    foreach ($id in @('ffscn-gui-iq-v1','scn-max-psd-v1')) {
        $relative = "detection-models/$id"
        $manifest = Join-Path $ModelBin "$relative/manifest.json"
        $model = Get-Content $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
        $engine = $model.engine.path
        if ($model.profileId -ne $id -or $engine -notmatch '^[a-zA-Z0-9_.-]+\.engine$') { throw "Invalid model manifest: $id" }
        $source = Join-Path $ModelBin "$relative/$engine"
        if ((Get-FileHash -LiteralPath $source -Algorithm SHA256).Hash -ne $model.engine.sha256) { throw "Model integrity check failed: $id" }
        Stage-File $manifest (Join-Path $stage "$relative/manifest.json")
        Stage-File $source (Join-Path $stage "$relative/$engine")
    }
    foreach ($notice in @('Qt.txt','Qt-LGPL-3.0.txt','Qt-GPL-3.0.txt','Intel-MKL.txt','OpenMP.txt','CUDA-DSP.txt')) {
        Stage-File (Join-Path $NoticesDirectory $notice) (Join-Path $stage "licenses/$notice")
    }
    $guide = [IO.File]::ReadAllText((Join-Path $repo 'docs/portable-release/使用说明.md'))
    [IO.File]::WriteAllText((Join-Path $stage '使用说明.txt'),$guide,[Text.UTF8Encoding]::new($true))
    $delivery = Join-Path $repo "out/deliverables/portable-release/$name"
    [IO.Directory]::CreateDirectory($delivery) | Out-Null
    Stage-File (Join-Path $stage '使用说明.txt') (Join-Path $delivery '使用说明.txt')
    $archive = Join-Path $delivery "$name.zip"
    Invoke-Checked tar @('-a','-cf',"$archive.partial.zip",'-C',(Split-Path $stage),$name)
    [IO.File]::Move("$archive.partial.zip",$archive)
    [ordered]@{archive=$archive;stage=$stage} |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $delivery 'package.json') -Encoding utf8
    Write-Output $archive
} finally {
    Pop-Location
    $lock.Dispose()
}
