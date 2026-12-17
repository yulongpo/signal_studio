param(
    [Parameter(Mandatory)][string] $IqFile,
    [Parameter(Mandatory)][string] $BaselineBin,
    [string] $OptimizedBin = "$PSScriptRoot/../out/vs2026-qt611-release_bin",
    [Parameter(Mandatory)][string] $OutputDirectory,
    [ValidateRange(2,1000)][int] $Samples = 100,
    [switch] $DiagnosticScreen
)

$ErrorActionPreference = 'Stop'
$iq = (Resolve-Path -LiteralPath $IqFile).Path
$baseline = (Resolve-Path -LiteralPath $BaselineBin).Path
$optimized = (Resolve-Path -LiteralPath $OptimizedBin).Path
$output = [IO.Path]::GetFullPath($OutputDirectory)
if (Test-Path -LiteralPath $output) { throw "Choose a fresh output directory: $output" }
$savedSamples = $env:SS_SPECTRAL_PERF_SAMPLES
$env:SS_SPECTRAL_PERF_SAMPLES = $Samples
$summary = [ordered]@{ samplesPerOperation = $Samples; runs = @() }
try {
    foreach ($build in @(@{ name = 'baseline'; bin = $baseline }, @{ name = 'optimized'; bin = $optimized })) {
        foreach ($renderer in @('d3d11', 'software')) {
            $folder = Join-Path $output "$($build.name)-$renderer"
            $arguments = @('--spectral-performance', $folder, $iq)
            if ($DiagnosticScreen) { $arguments += '--diagnostic-screen' }
            if ($renderer -eq 'software') { $arguments += '--software-renderer' }
            Push-Location -LiteralPath $build.bin
            try {
                & ./SignalStudioUiCapture.exe @arguments
                if ($LASTEXITCODE -ne 0) { throw "Capture failed. Inspect $folder/native-capture-report.json" }
            } finally { Pop-Location }
            $result = Get-Content -LiteralPath "$folder/native-capture-report.json" -Raw -Encoding UTF8 | ConvertFrom-Json
            $summary.runs += [ordered]@{
                build = $build.name
                renderer = $renderer
                requiredNativeMode = $result.requiredNativeMode
                report = "$folder/native-capture-report.json"
                p95Milliseconds = @($result.scenarios | ForEach-Object {
                    [ordered]@{
                        scene = $_.name
                        hover = $_.hover.p95Ms
                        drag = $_.drag.p95Ms
                        wheel = $_.wheel.p95Ms
                        refine = $_.wheelRefine.p95Ms
                    }
                })
            }
        }
    }
} finally {
    $env:SS_SPECTRAL_PERF_SAMPLES = $savedSamples
    if (Test-Path -LiteralPath $output) {
        $summary | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath "$output/summary.json" -Encoding utf8
    }
}
