#requires -Version 7.2
[CmdletBinding()]
param(
    [ValidateSet('Both', 'Example', 'Cli')]
    [string] $Target = 'Both',
    [string] $OutputRoot = './build-bundled-sdk'
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $false
$package = Split-Path -Parent $PSScriptRoot
$vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
$vs = & $vswhere -latest -products '*' -version '[16.0,17.0)' -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if ($LASTEXITCODE -or -not $vs) { throw 'Visual Studio 2019 C++ x64 tools were not found' }
$msvc = Get-ChildItem -Directory (Join-Path $vs 'VC/Tools/MSVC') -Filter '14.29.*' |
    Sort-Object { [version] $_.Name } -Descending | Select-Object -First 1
if (-not $msvc) { throw 'The v142 14.29 toolset was not found' }
$toolDir = Join-Path $msvc.FullName 'bin/HostX64/x64'
$cl = Join-Path $toolDir 'cl.exe'
$link = Join-Path $toolDir 'link.exe'
if (-not (Test-Path -LiteralPath $cl) -or -not (Test-Path -LiteralPath $link)) {
    throw 'The v142 HostX64/x64 compiler or linker was not found'
}

$OutputRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutputRoot)
if (Test-Path -LiteralPath $OutputRoot) { throw "Choose a new output directory: $OutputRoot" }
New-Item -ItemType Directory -Path $OutputRoot | Out-Null
$sdkCommon = Join-Path $OutputRoot 'sdk-common'
$sdkX64 = Join-Path $OutputRoot 'sdk-x64'
[IO.Compression.ZipFile]::ExtractToDirectory((Join-Path $PSScriptRoot 'microsoft.windows.sdk.cpp.10.0.19041.4.nupkg'), $sdkCommon)
[IO.Compression.ZipFile]::ExtractToDirectory((Join-Path $PSScriptRoot 'microsoft.windows.sdk.cpp.x64.10.0.19041.4.nupkg'), $sdkX64)
$sdkIncludes = Join-Path $sdkCommon 'c/Include/10.0.19041.0'
$includeDirs = @((Join-Path $package 'include'), (Join-Path $msvc.FullName 'include'))
$includeDirs += 'ucrt', 'shared', 'um', 'winrt' | ForEach-Object { Join-Path $sdkIncludes $_ }
$libDirs = @((Join-Path $msvc.FullName 'lib/x64'), (Join-Path $sdkX64 'c/um/x64'), (Join-Path $sdkX64 'c/ucrt/x64'))
$compileOptions = @('/nologo', '/c', '/O2', '/MD', '/DNDEBUG', '/DNOMINMAX', '/DWIN32_LEAN_AND_MEAN',
    '/std:c++17', '/EHsc', '/utf-8', '/permissive-', '/fp:precise')
$compileOptions += $includeDirs | ForEach-Object { '/I' + $_ }
$linkOptions = @('/nologo', '/MACHINE:X64', '/SUBSYSTEM:CONSOLE', 'kernel32.lib', 'bcrypt.lib')
$linkOptions += $libDirs | ForEach-Object { '/LIBPATH:' + $_ }

function Build-Executable([string] $Name, [string[]] $Sources) {
    & $cl @compileOptions @Sources
    if ($LASTEXITCODE) { throw "Compilation failed for $Name" }
    $objects = @($Sources | ForEach-Object { [IO.Path]::GetFileNameWithoutExtension($_) + '.obj' })
    & $link @linkOptions "/OUT:$Name" @objects
    if ($LASTEXITCODE) { throw "Link failed for $Name" }
}

Push-Location -LiteralPath $OutputRoot
try {
    if ($Target -in 'Both', 'Example') {
        Build-Executable 'ffscn_example.exe' @((Join-Path $package 'examples/detect.cpp'))
    }
    if ($Target -in 'Both', 'Cli') {
        $sources = 'main.cpp', 'pipeline.cpp', 'ort_runner.cpp', 'spectrum.cpp', 'tracking.cpp', 'refinement.cpp' |
            ForEach-Object { Join-Path $package ('src/' + $_) }
        Build-Executable 'ffscn_onnx.exe' $sources
    }
    Copy-Item (Join-Path $package 'runtime/crt/*.dll') -Destination $OutputRoot
}
finally { Pop-Location }
Write-Host "Built $Target with the bundled Windows C++ SDK: $OutputRoot"
