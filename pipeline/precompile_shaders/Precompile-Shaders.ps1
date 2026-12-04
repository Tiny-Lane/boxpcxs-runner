#Requires -Version 7.0
[CmdletBinding()]
param(
    [string]$PackPath,
    [string]$OutDir,
    [ValidateRange(0, 64)]
    [int]$Jobs = 0,
    [ValidateRange(0, 64)]
    [int]$Processes = 0,
    [ValidateRange(1, 100)]
    [int]$BatchSize = 40,
    [ValidateRange(1, 3600)]
    [int]$BatchTimeout = 180,
    [int]$Adapter = -1,
    [switch]$Warp,
    [switch]$Force,
    [switch]$ForceSave,
    [switch]$IncludeStaticSamplers,
    [switch]$WarmDriverCache,
    [switch]$KnownCompute,
    [switch]$StaticOnly,
    [switch]$NativeHost,
    [string]$BoxPcXsRoot,
    [switch]$Graphics,
    [string]$GprSourceDir,
    [ValidateRange(0, 2147483647)]
    [int]$StartIndex = 0,
    [int]$Limit = 0,
    [int]$MaxRecordBytes = 0,
    [switch]$Inspect,
    [switch]$Quiet,
    [switch]$BuildOnly,
    [switch]$RebuildTool
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

if ($Graphics) {
    if ($KnownCompute -or $StaticOnly -or $MaxRecordBytes -gt 0 -or $BuildOnly) {
        throw '-Graphics requires captured native states without Compute filters.'
    }
    if (-not $PackPath) { throw '-Graphics requires -PackPath.' }
    if ($Jobs -gt 1) { throw 'Graphics workers compile serially within each independent process; use -Processes.' }
    $NativeHost = $true
}
if ($Jobs -le 0) {
    # Native-host parallelism comes primarily from independent processes.
    # Do not multiply the default CPU worker count by every child.
    $Jobs = if ($NativeHost) { 1 } else {
        [Math]::Clamp([int][Math]::Floor([Environment]::ProcessorCount / 2), 2, 32)
    }
}

$toolDir = $PSScriptRoot
$buildScript = Join-Path $toolDir 'build.ps1'
$exePath = Join-Path $toolDir 'build\precompile_shaders.exe'
$srcPath = Join-Path $toolDir 'precompile_shaders.cpp'
$d3dRoot = $BoxPcXsRoot
if (-not $d3dRoot) { $d3dRoot = $env:BOXPCXS_ROOT }
if (-not $d3dRoot) { $d3dRoot = Join-Path $toolDir '..\..\..\boxpcxs' }
if (-not (Test-Path -LiteralPath $d3dRoot -PathType Container)) {
    throw "BoxPCXS root not found: $d3dRoot"
}
$d3dRoot = (Resolve-Path -LiteralPath $d3dRoot).ProviderPath
if (-not (Test-Path -LiteralPath (Join-Path $d3dRoot 'd3d12_xs\scarlett_translated_shader_cache.h') -PathType Leaf)) {
    throw "BoxPCXS source tree is incomplete: $d3dRoot"
}
$env:BOXPCXS_ROOT = $d3dRoot

# Track all local and shared boxpcxs sources/headers compiled by build.ps1 so
# ABI or pipeline-library updates trigger an automatic rebuild of precompile_shaders.exe.
$trackedInputs = @(
    $srcPath
    $buildScript
    (Join-Path $d3dRoot 'd3d12_xs\scarlett_translated_shader_cache.h')
    (Join-Path $d3dRoot 'd3d12_xs\translated\pipeline_cache_file.h')
    (Join-Path $d3dRoot 'd3d12_xs\translated\translated_pipeline_library.h')
    (Join-Path $d3dRoot 'd3d12_xs\translated\translated_root_signature_cache.h')
    (Join-Path $d3dRoot 'd3d12_xs\translated\graphics_warm_record.h')
    (Join-Path $d3dRoot 'd3d12_xs\translated\translated_runtime_helpers.h')
    (Join-Path $d3dRoot 'd3d12_xs\translated\translated_shader_cache.cpp')
    (Join-Path $d3dRoot 'd3d12_xs\translated\translated_root_signature_cache.cpp')
    (Join-Path $d3dRoot 'd3d12_xs\translated\translated_pipeline_library.cpp')
    (Join-Path $d3dRoot 'd3d12_xs\translated\translated_pso_scheduler.cpp')
)

$needsBuild = $RebuildTool -or (-not (Test-Path -LiteralPath $exePath -PathType Leaf))
if (-not $needsBuild) {
    $exeTime = (Get-Item -LiteralPath $exePath).LastWriteTimeUtc
    foreach ($inputPath in $trackedInputs) {
        if ((Test-Path -LiteralPath $inputPath -PathType Leaf) -and
            ((Get-Item -LiteralPath $inputPath).LastWriteTimeUtc -gt $exeTime)) {
            $needsBuild = $true
            break
        }
    }
}

if ($needsBuild -and -not $Graphics) {
    & $buildScript -BoxPcXsRoot $d3dRoot
    if ($LASTEXITCODE -ne 0) {
        throw "precompile_shaders build failed with exit code $LASTEXITCODE"
    }
}

if ($BuildOnly) {
    return
}

$cliArgs = @('--jobs', $Jobs.ToString())
if (-not [string]::IsNullOrWhiteSpace($PackPath)) {
    $cliArgs += @('--pack', $PackPath)
}
if (-not [string]::IsNullOrWhiteSpace($OutDir)) {
    $cliArgs += @('--out-dir', $OutDir)
}
if ($Adapter -ge 0) {
    $cliArgs += @('--adapter', $Adapter.ToString())
}
if ($Warp) {
    $cliArgs += '--warp'
}
if ($Force) {
    $cliArgs += '--force'
}
if ($ForceSave) {
    $cliArgs += '--force-save'
}
if ($IncludeStaticSamplers) {
    $cliArgs += '--include-static-samplers'
}
if ($WarmDriverCache) {
    $cliArgs += '--warm-driver-cache'
}
if ($KnownCompute) {
    $cliArgs += '--known-compute'
}
if ($StaticOnly) {
    $cliArgs += '--static-only'
}
if ($StartIndex -gt 0) {
    $cliArgs += @('--start-index', $StartIndex.ToString())
}
if ($Limit -gt 0) {
    $cliArgs += @('--limit', $Limit.ToString())
}
if ($MaxRecordBytes -gt 0) {
    $cliArgs += @('--max-record-bytes', $MaxRecordBytes.ToString())
}
if ($Inspect) {
    $cliArgs += '--inspect'
}
if ($Quiet) {
    $cliArgs += '--quiet'
}

if ($NativeHost -and $Processes -eq 0) { $Processes = 4 }
if ($Processes -gt 0) {
    if ($Force -or $ForceSave -or $IncludeStaticSamplers -or $Inspect) {
        throw 'Independent driver-cache workers cannot write or inspect the shared PSO library.'
    }
    $workerArgs = @('--exe', $exePath, '--processes', $Processes.ToString(),
        '--batch-size', $BatchSize.ToString(), '--timeout', $BatchTimeout.ToString())
    if ($PackPath) { $workerArgs += @('--pack', $PackPath) }
    if ($OutDir) { $workerArgs += @('--out-dir', $OutDir) }
    if ($Adapter -ge 0) { $workerArgs += @('--adapter', $Adapter.ToString()) }
    if ($Warp) { $workerArgs += '--warp' }
    if ($Graphics) { $workerArgs += '--graphics' }
    if ($GprSourceDir) { $workerArgs += @('--gpr-source-dir', $GprSourceDir) }
    if ($KnownCompute) { $workerArgs += '--known-compute' }
    if ($StaticOnly) { $workerArgs += '--static-only' }
    if ($NativeHost) {
        $workerArgs += @('--host-jobs', ([Math]::Min(16, $Jobs)).ToString())
    }
    if ($NativeHost) {
        $hostExe = Join-Path $d3dRoot 'bin/boxpcxs-host.exe'
        if (-not (Test-Path -LiteralPath $hostExe -PathType Leaf)) {
            throw 'Build and deploy the BoxPCXS host before using -NativeHost.'
        }
        $workerArgs += @('--host-exe', $hostExe)
    }
    if ($StartIndex -gt 0) { $workerArgs += @('--start-index', $StartIndex.ToString()) }
    if ($Limit -gt 0) { $workerArgs += @('--limit', $Limit.ToString()) }
    if ($MaxRecordBytes -gt 0) { $workerArgs += @('--max-record-bytes', $MaxRecordBytes.ToString()) }
    & python (Join-Path $toolDir 'warm_processes.py') @workerArgs
    exit $LASTEXITCODE
}
& $exePath @cliArgs
exit $LASTEXITCODE
