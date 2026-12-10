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
    [string]$RuntimeBin,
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

$toolDir = $PSScriptRoot
$buildScript = Join-Path $toolDir 'build.ps1'
$exePath = Join-Path $toolDir 'build\precompile_shaders.exe'
$srcPath = Join-Path $toolDir 'precompile_shaders.cpp'
$d3dRoot = $BoxPcXsRoot
if (-not $d3dRoot) { $d3dRoot = $env:BOXPCXS_ROOT }
if (-not $d3dRoot) { $d3dRoot = Join-Path $toolDir '..\..\..\boxpcxs' }
$d3dRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($d3dRoot)
$jobBudget = Join-Path $d3dRoot 'tools\BuildJobBudget.ps1'
$workerLimit = if (Test-Path -LiteralPath $jobBudget -PathType Leaf) {
    . $jobBudget
    [Math]::Min(8, (Get-BoxPcXsBuildJobLimit))
} else {
    # NativeHost can run from a deployed runtime without the BoxPCXS sources.
    [Math]::Clamp([int][Math]::Floor([Environment]::ProcessorCount / 3), 1, 8)
}

# Normal precompile uses the runtime binaries. Keep the standalone CLI for
# its adapter, force, inspect and build-only diagnostic workflows.
$standaloneOnly = $BuildOnly -or $RebuildTool -or $Force -or $ForceSave -or $Inspect -or
    $IncludeStaticSamplers -or $Warp -or $Adapter -ge 0
if (-not $PackPath -and $env:PC_COMPAT_D3D12_TRANSLATED_SHADER_PACK) {
    $PackPath = $env:PC_COMPAT_D3D12_TRANSLATED_SHADER_PACK
}
if (($NativeHost -and -not $BuildOnly) -or ($PackPath -and -not $standaloneOnly)) {
    if ($standaloneOnly) { throw 'Native prewarm does not support the standalone diagnostic switches.' }
    if (-not $PackPath) { throw 'Native prewarm requires -PackPath.' }
    $nativeBin = if ($RuntimeBin) { $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($RuntimeBin) }
        else { Join-Path $d3dRoot 'bin' }
    $hostExe = Join-Path $nativeBin 'boxpcxs-host.exe'
    if (-not (Test-Path -LiteralPath $hostExe -PathType Leaf) -or
        -not (Test-Path -LiteralPath (Join-Path $nativeBin 'd3d12_xs.dll') -PathType Leaf)) {
        throw "Build and deploy boxpcxs-host.exe and d3d12_xs.dll before prewarming: $nativeBin"
    }
    $persistLibrary = -not $NativeHost -and -not $WarmDriverCache -and $Processes -eq 0
    if ($Processes -eq 0) {
        $Processes = if ($persistLibrary) { 1 } else { [Math]::Min(4, $workerLimit) }
    }
    if ($Jobs -eq 0) {
        $Jobs = if ($Graphics) { 1 } else { [Math]::Max(1, [int][Math]::Floor($workerLimit / $Processes)) }
    }
    if ($Jobs * $Processes -gt $workerLimit) { throw "Total prewarm job budget is $workerLimit workers." }
    $workerArgs = @('--host-exe', $hostExe, '--pack', $PackPath, '--host-jobs', $Jobs.ToString(),
        '--processes', $Processes.ToString(), '--batch-size', $BatchSize.ToString(), '--timeout', $BatchTimeout.ToString())
    if ($OutDir) { $workerArgs += @('--out-dir', $OutDir) }
    if ($Graphics) { $workerArgs += '--graphics' }
    if ($GprSourceDir) { $workerArgs += @('--gpr-source-dir', $GprSourceDir) }
    if ($persistLibrary) { $workerArgs += '--persist-library' }
    if ($KnownCompute) { $workerArgs += '--known-compute' }
    if ($StaticOnly) { $workerArgs += '--static-only' }
    if ($StartIndex -gt 0) { $workerArgs += @('--start-index', $StartIndex.ToString()) }
    if ($Limit -gt 0) { $workerArgs += @('--limit', $Limit.ToString()) }
    if ($MaxRecordBytes -gt 0) { $workerArgs += @('--max-record-bytes', $MaxRecordBytes.ToString()) }
    # A normal GUI/CLI request reuses the native pack plan for both stages.
    if ($persistLibrary -and -not ($KnownCompute -or $StaticOnly -or
        $StartIndex -gt 0 -or $Limit -gt 0 -or $MaxRecordBytes -gt 0)) {
        $workerArgs += '--graphics-after-compute'
    }
    & python (Join-Path $toolDir 'warm_processes.py') @workerArgs
    exit $LASTEXITCODE
}

if ($Processes -gt $workerLimit) { throw "Total prewarm job budget is $workerLimit workers." }
$Jobs = if ($Jobs -eq 0) { $workerLimit } else { [Math]::Min($Jobs, $workerLimit) }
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

if ($needsBuild) {
    & $buildScript -BoxPcXsRoot $d3dRoot
    if ($LASTEXITCODE -ne 0) {
        throw "precompile_shaders build failed with exit code $LASTEXITCODE"
    }
}

if ($BuildOnly) {
    return
}

$selectionArgs = @()
if (-not [string]::IsNullOrWhiteSpace($PackPath)) {
    $selectionArgs += @('--pack', $PackPath)
}
if (-not [string]::IsNullOrWhiteSpace($OutDir)) {
    $selectionArgs += @('--out-dir', $OutDir)
}
if ($Adapter -ge 0) {
    $selectionArgs += @('--adapter', $Adapter.ToString())
}
if ($Warp) {
    $selectionArgs += '--warp'
}
if ($KnownCompute) {
    $selectionArgs += '--known-compute'
}
if ($StaticOnly) {
    $selectionArgs += '--static-only'
}
if ($StartIndex -gt 0) {
    $selectionArgs += @('--start-index', $StartIndex.ToString())
}
if ($Limit -gt 0) {
    $selectionArgs += @('--limit', $Limit.ToString())
}
if ($MaxRecordBytes -gt 0) {
    $selectionArgs += @('--max-record-bytes', $MaxRecordBytes.ToString())
}

if ($Processes -gt 0) {
    if ($Force -or $ForceSave -or $IncludeStaticSamplers -or $Inspect) {
        throw 'Independent driver-cache workers cannot write or inspect the shared PSO library.'
    }
    $workerArgs = @('--exe', $exePath, '--processes', $Processes.ToString(),
        '--batch-size', $BatchSize.ToString(), '--timeout', $BatchTimeout.ToString()) + $selectionArgs
    & python (Join-Path $toolDir 'warm_processes.py') @workerArgs
    exit $LASTEXITCODE
}

$cliArgs = @('--jobs', $Jobs.ToString()) + $selectionArgs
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
if ($Inspect) {
    $cliArgs += '--inspect'
}
if ($Quiet) {
    $cliArgs += '--quiet'
}
& $exePath @cliArgs
exit $LASTEXITCODE
