#Requires -Version 7.0
[CmdletBinding()]
param(
    [switch]$Clean,
    [string]$BoxPcXsRoot,
    [string]$VsInstallPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$toolDir = $PSScriptRoot
$buildDir = Join-Path $toolDir 'build'
$srcFile = Join-Path $toolDir 'precompile_shaders.cpp'
$exeFile = Join-Path $buildDir 'precompile_shaders.exe'
$pdbFile = Join-Path $buildDir 'precompile_shaders.pdb'

$resolvedBoxPcXsRoot = $BoxPcXsRoot
if (-not $resolvedBoxPcXsRoot) { $resolvedBoxPcXsRoot = $env:BOXPCXS_ROOT }
if (-not $resolvedBoxPcXsRoot) {
    $resolvedBoxPcXsRoot = Join-Path $toolDir '..\..\..\boxpcxs'
}
if (-not (Test-Path -LiteralPath $resolvedBoxPcXsRoot -PathType Container)) {
    throw "BoxPCXS root not found: $resolvedBoxPcXsRoot"
}
$d3dRoot = (Resolve-Path -LiteralPath $resolvedBoxPcXsRoot).ProviderPath
$vsHelper = Join-Path $d3dRoot 'tools\Import-VsDevEnv.ps1'
if (-not (Test-Path -LiteralPath (Join-Path $d3dRoot 'd3d12_xs\scarlett_translated_shader_cache.h') -PathType Leaf)) {
    throw "BoxPCXS source tree is incomplete: $d3dRoot"
}
if (-not (Test-Path -LiteralPath $vsHelper -PathType Leaf)) {
    throw "Missing VS environment helper: $vsHelper"
}

$vsArgs = @{ PassThru = $true }
if ($VsInstallPath) { $vsArgs.VsInstallPath = $VsInstallPath }
$vsInfo = & $vsHelper @vsArgs

if ($Clean -and (Test-Path -LiteralPath $buildDir -PathType Container)) {
    Get-ChildItem -LiteralPath $buildDir -File | Remove-Item -Force
}
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null

$d3d12XsDir = Join-Path $d3dRoot 'd3d12_xs'

$clArgs = @(
    '/nologo'
    '/std:c++20'
    '/EHsc'
    '/O2'
    '/W4'
    '/WX'
    '/utf-8'
    '/Zi'
    "/I$d3d12XsDir"
    "/Fo$buildDir\"
    "/Fd$pdbFile"
    $srcFile
    (Join-Path $d3d12XsDir 'translated\translated_shader_cache.cpp')
    (Join-Path $d3d12XsDir 'translated\translated_root_signature_cache.cpp')
    (Join-Path $d3d12XsDir 'translated\translated_pipeline_library.cpp')
    (Join-Path $d3d12XsDir 'translated\translated_pso_scheduler.cpp')
    '/link'
    "/OUT:$exeFile"
    '/SUBSYSTEM:CONSOLE'
    'kernel32.lib'
    'user32.lib'
)

Write-Host "[precompile_shaders] Compiling $srcFile -> $exeFile"
$env:BOXPCXS_ROOT = $d3dRoot
& $vsInfo.ClPath @clArgs
if ($LASTEXITCODE -ne 0) {
    throw "cl.exe failed with exit code $LASTEXITCODE"
}

Get-ChildItem -LiteralPath $buildDir -Filter '*.obj' -File | Remove-Item -Force
Get-ChildItem -LiteralPath $buildDir -Filter '*.ilk' -File | Remove-Item -Force

$info = Get-Item -LiteralPath $exeFile
Write-Host ("[precompile_shaders] Built {0} ({1} bytes)" -f $info.FullName, $info.Length)
