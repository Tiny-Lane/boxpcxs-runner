#Requires -Version 7.0
[CmdletBinding()]
param(
    [switch]$Clean,
    [string]$BoxPcXsRoot,
    [string]$VsInstallPath
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$diagDir = $PSScriptRoot
$buildDir = Join-Path $diagDir 'build'
$source = Join-Path $diagDir 'launch_diag.cpp'
$resolvedRoot = $BoxPcXsRoot
if (-not $resolvedRoot) { $resolvedRoot = $env:BOXPCXS_ROOT }
if (-not $resolvedRoot) { $resolvedRoot = Join-Path $diagDir '..\..\boxpcxs' }
if (-not (Test-Path -LiteralPath $resolvedRoot -PathType Container)) {
    throw "BoxPCXS root not found: $resolvedRoot"
}
$resolvedRoot = (Resolve-Path -LiteralPath $resolvedRoot).ProviderPath
$auditHeader = Join-Path $resolvedRoot 'page_audit_ring.h'
$vsHelper = Join-Path $resolvedRoot 'tools\Import-VsDevEnv.ps1'
foreach ($requiredFile in @($auditHeader, $vsHelper)) {
    if (-not (Test-Path -LiteralPath $requiredFile -PathType Leaf)) {
        throw "Required BoxPCXS file not found: $requiredFile"
    }
}

$vsArgs = @{ PassThru = $true }
if ($VsInstallPath) { $vsArgs.VsInstallPath = $VsInstallPath }
$vsInfo = & $vsHelper @vsArgs

New-Item -ItemType Directory -Force -Path $buildDir | Out-Null
if ($Clean) {
    Get-ChildItem -LiteralPath $buildDir -File | Remove-Item -Force
}

$exe = Join-Path $buildDir 'launch_diag.exe'
$pdb = Join-Path $buildDir 'launch_diag.pdb'
$objectDir = $buildDir.TrimEnd('\') + '\'
$clArgs = @(
    '/nologo'
    '/std:c++20'
    '/EHsc'
    '/O2'
    '/W4'
    '/WX'
    '/utf-8'
    '/Zi'
    "/I$resolvedRoot"
    "/Fo$objectDir"
    "/Fd$pdb"
    $source
    '/link'
    "/OUT:$exe"
    '/SUBSYSTEM:CONSOLE'
    'dbghelp.lib'
    'user32.lib'
)

$env:BOXPCXS_ROOT = $resolvedRoot
Write-Host "[diag] Compiling $source -> $exe"
& $vsInfo.ClPath @clArgs
if ($LASTEXITCODE -ne 0) {
    throw "cl.exe failed with exit code $LASTEXITCODE"
}

Get-ChildItem -LiteralPath $buildDir -Filter '*.obj' -File | Remove-Item -Force
Get-ChildItem -LiteralPath $buildDir -Filter '*.ilk' -File | Remove-Item -Force

$built = Get-Item -LiteralPath $exe
Write-Host ("[diag] Built {0} ({1} bytes)" -f $built.FullName, $built.Length)
