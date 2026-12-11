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

if ($Graphics -and ($KnownCompute -or $StaticOnly -or $MaxRecordBytes -gt 0 -or $BuildOnly -or
    $Force -or $ForceSave -or $Inspect -or $IncludeStaticSamplers)) {
    throw '-Graphics requires captured native states without Compute filters or diagnostic modes.'
}
if ($Graphics -and $Jobs -gt 1) {
    throw 'Graphics workers compile serially within each independent process; use -Processes.'
}
if ($Warp -and $Adapter -ge 0) { throw 'Select -Warp or a DXGI -Adapter index.' }
if ($Inspect -and ($Force -or $ForceSave -or $WarmDriverCache)) {
    throw '-Inspect opens an existing cache without compiling or writing.'
}
if ($Force -and ($StartIndex -gt 0 -or $Limit -gt 0)) {
    throw '-Force requires the full target window. Resume with the existing library.'
}
$d3dRoot = $BoxPcXsRoot
if (-not $d3dRoot) { $d3dRoot = $env:BOXPCXS_ROOT }
if (-not $d3dRoot) { $d3dRoot = Join-Path $PSScriptRoot '..\..\..\boxpcxs' }
$d3dRoot = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($d3dRoot)
$jobBudget = Join-Path $d3dRoot 'tools\BuildJobBudget.ps1'
$workerLimit = if (Test-Path -LiteralPath $jobBudget -PathType Leaf) {
    . $jobBudget
    [Math]::Min(8, (Get-BoxPcXsBuildJobLimit))
} else {
    # The deployed runtime can prewarm without a BoxPCXS checkout.
    [Math]::Clamp([int][Math]::Floor([Environment]::ProcessorCount / 3), 1, 8)
}
$defaultBin = Join-Path $d3dRoot 'bin'
$nativeBin = if ($RuntimeBin) { $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($RuntimeBin) }
    else { $defaultBin }
$hostExe = Join-Path $nativeBin 'boxpcxs-host.exe'
$runtimeDll = Join-Path $nativeBin 'd3d12_xs.dll'

if ($BuildOnly -or $RebuildTool) {
    # These modes build the same two artifacts used by gameplay and prewarm.
    $buildJobs = if ($Jobs -eq 0) { $workerLimit } else { [Math]::Min($Jobs, $workerLimit) }
    foreach ($module in @('host', 'd3d12_xs')) {
        & pwsh -NoProfile -File (Join-Path $d3dRoot "$module\build.ps1") -Jobs $buildJobs -SkipTests -Deploy
        if ($LASTEXITCODE -ne 0) { throw "$module build failed with exit code $LASTEXITCODE" }
    }
    if ($nativeBin -ne $defaultBin) {
        New-Item -ItemType Directory -Path $nativeBin -Force | Out-Null
        foreach ($artifact in @('boxpcxs-host.exe', 'd3d12_xs.dll')) {
            Copy-Item -LiteralPath (Join-Path $defaultBin $artifact) -Destination $nativeBin -Force
        }
    }
    if ($BuildOnly) { return }
}

if (-not (Test-Path -LiteralPath $hostExe -PathType Leaf) -or
    -not (Test-Path -LiteralPath $runtimeDll -PathType Leaf)) {
    throw "Build and deploy boxpcxs-host.exe and d3d12_xs.dll before prewarming: $nativeBin"
}
if (-not $PackPath) { $PackPath = $env:PC_COMPAT_D3D12_TRANSLATED_SHADER_PACK }
if (-not $PackPath -and $env:PC_COMPAT_D3D12_SHADER_CACHE_DIR) {
    $PackPath = Join-Path $env:PC_COMPAT_D3D12_SHADER_CACHE_DIR 'shaders_rtx4070.pcshp'
}
if (-not $PackPath) {
    $PackPath = @(
        Join-Path $d3dRoot 'cache\translated_shaders_rtx4070\shaders_rtx4070.pcshp'
        Join-Path $nativeBin 'shaders_rtx4070.pcshp'
    ) |
        Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
}
if (-not $PackPath -or -not (Test-Path -LiteralPath $PackPath -PathType Leaf)) {
    throw 'A translated shader pack is required. Set -PackPath or select a manifest that provides it.'
}

$singleLibraryOperation = $Force -or $ForceSave -or $IncludeStaticSamplers
if (($singleLibraryOperation -or $Inspect) -and $Processes -gt 1) {
    throw 'Cache inspection and write operations require a single host process.'
}
$persistLibrary = $singleLibraryOperation -or
    (-not ($NativeHost -or $Graphics -or $Warp -or $WarmDriverCache -or $Inspect) -and $Processes -eq 0)
if ($Processes -eq 0) {
    $Processes = if ($persistLibrary -or $Inspect) { 1 } else { [Math]::Min(4, $workerLimit) }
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
if ($Adapter -ge 0) { $workerArgs += @('--adapter', $Adapter.ToString()) }
if ($Warp) { $workerArgs += '--warp' }
if ($Inspect) { $workerArgs += @('--operation', 'inspect') }
elseif ($Force) { $workerArgs += @('--operation', 'force') }
elseif ($ForceSave) { $workerArgs += @('--operation', 'force-save') }
if ($IncludeStaticSamplers) { $workerArgs += '--include-static-samplers' }
if ($Quiet) { $workerArgs += '--quiet' }
# Normal persistent runs follow Compute with captured Graphics on the same pack.
if ($persistLibrary -and -not ($singleLibraryOperation -or $KnownCompute -or $StaticOnly -or
    $StartIndex -gt 0 -or $Limit -gt 0 -or $MaxRecordBytes -gt 0)) {
    $workerArgs += '--graphics-after-compute'
}
& python (Join-Path $PSScriptRoot 'warm_processes.py') @workerArgs
exit $LASTEXITCODE
