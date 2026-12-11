#requires -Version 7.2
[CmdletBinding()]
param(
    [ValidateSet('Package', 'Cuda', 'CpuFallback', 'Parity')]
    [string] $Mode = 'Package',
    [string] $OutputRoot,
    [string] $PythonExe,
    [string] $CppExe
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$package = Split-Path -Parent $PSScriptRoot
$manifest = Get-Content -LiteralPath (Join-Path $package 'manifest.json') -Raw | ConvertFrom-Json -AsHashtable
$fixture = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'fixture.json') -Raw | ConvertFrom-Json
$sample = Join-Path $package $fixture.file
$model = Join-Path $package $manifest.model
$example = Join-Path $package 'bin/ffscn_example.exe'
$ort = Join-Path $package 'runtime/ort'
$cuda = Join-Path $package 'runtime/cuda'

function Assert-FileHash($Path, $Expected) {
    $actual = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
    if ($actual -ne $Expected) { throw "SHA-256 mismatch: $Path" }
}

function Invoke-Checked($Executable, [string[]] $CommandArgs) {
    & $Executable @CommandArgs
    if ($LASTEXITCODE -ne 0) { throw "Exit code $LASTEXITCODE from $Executable" }
}

function Test-ExampleOutput($Device, [string[]] $Lines) {
    $expected = @(
        "ORT $($manifest.ortVersion), device $Device, windows $($fixture.windows)"
        "Coarse tracks: $($fixture.coarseTracks)"
        "Refined records: $($fixture.refinedRecords), activities: $($fixture.refinedActivities)"
        "Coarse-bandwidth records: $($fixture.preservedRecords), activities: $($fixture.preservedActivities)"
    )
    foreach ($line in $expected) {
        if ($line -cnotin $Lines) { throw "Missing expected example output: $line" }
    }
}

if ((Get-Item -LiteralPath $sample).Length -ne $fixture.bytes) { throw 'Incorrect fixture byte count' }
Assert-FileHash $sample $fixture.sha256
Assert-FileHash $model $manifest.modelSha256

if ($Mode -eq 'Package') {
    foreach ($entry in $manifest.files.GetEnumerator()) {
        if ((Get-Item -LiteralPath (Join-Path $package $entry.Key)).Length -ne $entry.Value) {
            throw "Manifest size mismatch: $($entry.Key)"
        }
    }
    $usage = & $example 2>&1
    if ($LASTEXITCODE -ne 2 -or ($usage -join ' ') -notmatch 'Usage: ffscn_example') {
        throw 'Packaged C++ example failed its startup check'
    }
    Write-Host "PASS Package. $($manifest.files.Count) files, model and IQ hashes, executable startup."
    exit 0
}

if (-not $OutputRoot) { $OutputRoot = Join-Path $package ('runs/{0}-{1}' -f (Get-Date -Format 'yyyyMMdd-HHmmssfff'), $Mode) }
$OutputRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputRoot)
if (Test-Path -LiteralPath $OutputRoot) { throw "Choose a new output directory: $OutputRoot" }
New-Item -ItemType Directory -Path $OutputRoot | Out-Null

switch ($Mode) {
    'Cuda' {
        $lines = & $example $sample $model $ort cuda $cuda 2>&1 | ForEach-Object { [string] $_ }
        $code = $LASTEXITCODE
        $lines | Set-Content -LiteralPath (Join-Path $OutputRoot 'cuda-example.log')
        $lines | Write-Host
        if ($code -ne 0) { throw "C++ CUDA example failed with exit code $code" }
        Test-ExampleOutput CUDA $lines
    }
    'CpuFallback' {
        $cpuOrt = Join-Path $OutputRoot 'ort-without-provider'
        New-Item -ItemType Directory -Path $cpuOrt | Out-Null
        Copy-Item -LiteralPath @((Join-Path $ort 'onnxruntime.dll'), (Join-Path $ort 'onnxruntime_providers_shared.dll')) -Destination $cpuOrt
        $strict = & $example $sample $model $cpuOrt cuda 2>&1 | ForEach-Object { [string] $_ }
        $code = $LASTEXITCODE
        $strict | Set-Content -LiteralPath (Join-Path $OutputRoot 'strict-cuda-rejected.log')
        if ($code -ne 1 -or ($strict -join ' ') -notmatch 'onnxruntime_providers_cuda\.dll') {
            throw 'Strict CUDA did not reject the missing provider as expected'
        }
        $lines = & $example $sample $model $cpuOrt auto 2>&1 | ForEach-Object { [string] $_ }
        $code = $LASTEXITCODE
        $lines | Set-Content -LiteralPath (Join-Path $OutputRoot 'cpu-fallback.log')
        $lines | Write-Host
        if ($code -ne 0 -or ($lines -join ' ') -notmatch 'onnxruntime_providers_cuda\.dll') {
            throw "CPU fallback did not complete with a recorded reason, exit code $code"
        }
        Test-ExampleOutput CPU $lines
    }
    'Parity' {
        if (-not $PythonExe) { $PythonExe = Join-Path $package '.venv/Scripts/python.exe' }
        if (-not $CppExe) { $CppExe = Join-Path $package 'bin/ffscn_onnx.exe' }
        $pyRoot = Join-Path $package 'python'
        $pyResults = Join-Path $OutputRoot 'python'
        $cppCommon = @('--input', $sample, '--model', $model, '--ort-dir', $ort, '--cuda-dll-dir', $cuda, '--device', 'cuda')
        Invoke-Checked $PythonExe @('-B', (Join-Path $pyRoot 'run.py'), '--input', $sample, '--model', $model,
            '--cuda-dll-dir', $cuda, '--device', 'cuda', '--bandwidth-mode', 'all', '--output', $pyResults)
        foreach ($run in @(
            @{ Mode = 'refined'; Folder = 'refined'; Activities = $fixture.refinedActivities; Records = $fixture.refinedRecords }
            @{ Mode = 'coarse'; Folder = 'coarse-bandwidth'; Activities = $fixture.preservedActivities; Records = $fixture.preservedRecords }
        )) {
            $cppResult = Join-Path $OutputRoot ('cpp-' + $run.Folder)
            $pyResult = Join-Path $pyResults $run.Folder
            Invoke-Checked $CppExe ($cppCommon + @('--bandwidth-mode', $run.Mode, '--output', $cppResult))
            $report = Join-Path $OutputRoot ('parity-' + $run.Folder + '.json')
            Invoke-Checked $PythonExe @('-B', (Join-Path $pyRoot 'compare_reference.py'), '--cpp', $cppResult,
                '--python', $pyResult, '--output', $report)
            $parity = Get-Content -LiteralPath $report -Raw | ConvertFrom-Json
            if (-not $parity.pass -or $parity.windows -ne $fixture.windows -or
                $parity.coarse.matched -ne $fixture.coarseTracks -or $parity.activity.matched -ne $run.Activities -or
                $parity.cppRecords -ne $run.Records -or $parity.pythonRecords -ne $run.Records -or
                $parity.cppRuntime.provider -ne 'CUDAExecutionProvider' -or $parity.pythonRuntime.provider -ne 'CUDAExecutionProvider') {
                throw "Unexpected parity result: $report"
            }
        }
        Invoke-Checked $PythonExe @('-B', (Join-Path $pyRoot 'export_detections.py'), '--result',
            (Join-Path $pyResults 'coarse-bandwidth/result.json'), '--iq', $sample, '--output',
            (Join-Path $OutputRoot 'exports'))
    }
}
Write-Host "PASS $Mode. Output: $OutputRoot"
