#Requires -Version 7.0
# Generic manifest-driven GDKX mapped-package runner for BoxPCXS.
# Stages a read-only Xbox Scarlett layout onto a temporary subst drive, applies
# compatibility DLLs, title hooks, shader pack / INI configuration, and launches
# the target under launch_diag.exe (optionally hosted by boxpcxs-host.exe).
[CmdletBinding()]
param(
    [Parameter(Mandatory)]
    [string]$Manifest,
    [ValidateRange(0, 600000)]
    [int]$TimeoutMs = 0,
    [switch]$Playable,
    [switch]$EnableMouseLook,
    [switch]$EnableDebug,
    [string]$Preset,
    [string]$DiagnosticRunner,
    [string]$ReportPath,
    [string]$DllDirectory,
    [string]$Keys,
    [string]$GameInputScript,
    [string]$GameInputScriptFile,
    [string]$GameInputLiveFile,
    [switch]$DisableVSync,
    [switch]$DisableXgrShim,
    [switch]$DisableFsrXboxShim,
    [switch]$KeepTrace,
    [switch]$NoTrace,
    [switch]$NoDebugLayer,
    [switch]$NoDebugger,
    [switch]$NativeHost,
    [string]$TelemetryPath,
    [ValidateSet('XSX', 'XSS', 'Auto')]
    [string]$ConsoleProfile,
    [ValidateSet('Auto', 'Off', 'FSR')]
    [string]$UpscalerMode,
    [switch]$LockUpscalerOff,
    [ValidateSet('Native', 'Quality', 'Balanced', 'Performance', 'UltraPerformance')]
    [string]$UpscalerQuality,
    [string]$FsrSharpness,
    [ValidateSet('auto', '1', '0', 'cold_only')]
    [string]$MenuPrewarm,
    [switch]$DryRun
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$runnerRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).ProviderPath
. (Join-Path $runnerRoot 'runner/manifest.ps1')
$manifestInfo = Read-RunnerManifest $Manifest
$manifestPath = $manifestInfo.Path
$manifestDir = $manifestInfo.Directory
$cfg = $manifestInfo.Config
if (-not $cfg.PSObject.Properties['mapped'] -or -not $cfg.mapped) {
    throw "Manifest '$manifestPath' does not define a 'mapped' configuration block."
}
$mappedCfg = $cfg.mapped

function Resolve-DefaultDllDirectory {
    if ($DllDirectory) {
        return (Resolve-Path -LiteralPath $DllDirectory).ProviderPath
    }
    $runtimeCfg = Get-OptionalProp $cfg 'runtime' $null
    $manifestBin = Resolve-ManifestPath (Get-OptionalProp $runtimeCfg 'default_runtime_bin') $manifestDir
    if ($manifestBin -and (Test-Path -LiteralPath $manifestBin -PathType Container)) {
        return $manifestBin
    }
    if (-not [string]::IsNullOrWhiteSpace($env:BOXPCXS_ROOT)) {
        $envBin = Join-Path $env:BOXPCXS_ROOT 'bin'
        if (Test-Path -LiteralPath $envBin -PathType Container) {
            return (Resolve-Path -LiteralPath $envBin).ProviderPath
        }
    }
    $siblingBin = [System.IO.Path]::GetFullPath((Join-Path $runnerRoot '..\boxpcxs\bin'))
    if (Test-Path -LiteralPath $siblingBin -PathType Container) {
        return $siblingBin
    }
    throw 'Compatibility DLL directory not found. Pass -DllDirectory, set BOXPCXS_ROOT, or configure runtime.default_runtime_bin in the manifest.'
}

function Test-PcshPackHeaderAbi([string]$PackFile, [object]$AbiCheck) {
    if (-not (Test-Path -LiteralPath $PackFile -PathType Leaf)) {
        throw "Preset shader pack does not exist: $PackFile"
    }
    $packStream = [IO.File]::OpenRead($PackFile)
    try {
        $packHeader = [byte[]]::new(48)
        if ($packStream.Read($packHeader, 0, $packHeader.Length) -ne $packHeader.Length) {
            throw "Shader pack header truncated (<48 bytes): $PackFile"
        }
        $expectedMagic = [string](Get-OptionalProp $AbiCheck 'magic' 'PCSHPK01')
        $actualMagic = [Text.Encoding]::ASCII.GetString($packHeader, 0, 8)
        if ($actualMagic -ne $expectedMagic) {
            throw "Expected shader pack magic '$expectedMagic' (found '$actualMagic') in $PackFile"
        }
        $expectedVersion = Get-OptionalProp $AbiCheck 'version' $null
        if ($null -ne $expectedVersion) {
            $actualVersion = [BitConverter]::ToUInt32($packHeader, 8)
            if ($actualVersion -ne [uint32]$expectedVersion) {
                throw "Expected shader pack version $expectedVersion (found $actualVersion) in $PackFile"
            }
        }
        $expectedViewLimit = Get-OptionalProp $AbiCheck 'view_heap_limit' $null
        if ($null -ne $expectedViewLimit) {
            $actualViewLimit = [BitConverter]::ToUInt32($packHeader, 20)
            if ($actualViewLimit -ne [uint32]$expectedViewLimit) {
                throw "Expected viewHeapLimit=$expectedViewLimit (found $actualViewLimit) in $PackFile"
            }
        }
        $expectedRawBase = Get-OptionalProp $AbiCheck 'raw_views_base' $null
        if ($null -ne $expectedRawBase) {
            $actualRawBase = [BitConverter]::ToUInt32($packHeader, 24)
            if ($actualRawBase -ne [uint32]$expectedRawBase) {
                throw "Expected rawBase=$expectedRawBase (found $actualRawBase) in $PackFile"
            }
        }
    } finally {
        $packStream.Dispose()
    }
}

# Playable profile mirrors a one-click gameplay launch unless -EnableDebug overrides it.
if ($Playable -and -not $EnableDebug) {
    $NoDebugger = $true
    $NoDebugLayer = $true
    $NoTrace = $true
}

# Resolve timeout (Playable defaults to 600s; otherwise manifest default or 15s).
if ($TimeoutMs -le 0) {
    if ($Playable) {
        $TimeoutMs = [int](Get-OptionalProp $mappedCfg 'playable_timeout_ms' 600000)
    } else {
        $defaultsCfg = Get-OptionalProp $cfg 'defaults' $null
        $manifestTimeoutMs = Get-OptionalProp $mappedCfg 'timeout_ms' $null
        if ($null -ne $manifestTimeoutMs) {
            $TimeoutMs = [int]$manifestTimeoutMs
        } elseif ($null -ne (Get-OptionalProp $defaultsCfg 'timeout_seconds' $null)) {
            $TimeoutMs = [int]$defaultsCfg.timeout_seconds * 1000
        } else {
            $TimeoutMs = 15000
        }
    }
}
if ($TimeoutMs -lt 1 -or $TimeoutMs -gt 600000) {
    throw "Effective TimeoutMs ($TimeoutMs) must be within [1, 600000]."
}

# Resolve optional named preset (e.g., locked benchmark shader pack + ABI check).
$presetPack = $null
$presetPsoCacheDir = $null
$presetEnv = [ordered]@{}
if (-not [string]::IsNullOrWhiteSpace($Preset)) {
    $presetCfg = Get-ManifestPreset $mappedCfg $Preset $manifestPath
    $reqProfile = Get-OptionalProp $presetCfg 'require_console_profile' $null
    if ($reqProfile -and $ConsoleProfile -ne [string]$reqProfile) {
        throw "-Preset $Preset requires -ConsoleProfile $reqProfile."
    }
    $reqUpscaler = Get-OptionalProp $presetCfg 'require_upscaler_mode' $null
    if ($reqUpscaler -and $UpscalerMode -ne [string]$reqUpscaler) {
        throw "-Preset $Preset requires -UpscalerMode $reqUpscaler."
    }
    if ([bool](Get-OptionalProp $presetCfg 'lock_upscaler_off' $false)) {
        $LockUpscalerOff = $true
    }
    $presetPackRel = Get-OptionalProp $presetCfg 'shader_pack' $null
    if ($presetPackRel) {
        $presetPack = Resolve-ManifestPath $presetPackRel $manifestDir
        $abiCheck = Get-OptionalProp $presetCfg 'pack_abi_check' $null
        if ($abiCheck -and -not $DryRun) {
            Test-PcshPackHeaderAbi -PackFile $presetPack -AbiCheck $abiCheck
        }
    }
    $presetPsoCacheDirRel = Get-OptionalProp $presetCfg 'pso_cache_dir' $null
    if ($presetPsoCacheDirRel) {
        $presetPsoCacheDir = Resolve-ManifestPath $presetPsoCacheDirRel $manifestDir
    }
    $presetEnvObj = Get-OptionalProp $presetCfg 'env' $null
    if ($presetEnvObj) {
        foreach ($prop in $presetEnvObj.PSObject.Properties) {
            $presetEnv[$prop.Name] = [string]$prop.Value
        }
    }
}

if ($LockUpscalerOff -and ($UpscalerMode -ne 'Off' -or $DisableFsrXboxShim)) {
    throw '-LockUpscalerOff requires -UpscalerMode Off and the compatibility FSR shim.'
}

$gameRootRel = Get-OptionalProp $mappedCfg 'game_root' $null
if (-not $gameRootRel) {
    throw "Manifest '$manifestPath' requires mapped.game_root."
}
$gameRoot = Resolve-ManifestPath $gameRootRel $manifestDir
$targetName = [string](Get-OptionalProp $mappedCfg 'target_exe' '')
if ([string]::IsNullOrWhiteSpace($targetName)) {
    throw "Manifest '$manifestPath' requires mapped.target_exe."
}
$layoutGlob = [string](Get-OptionalProp $mappedCfg 'layout_glob' 'layout_*_xs.xml')
$extraEntries = @(Get-OptionalProp $mappedCfg 'extra_entries' @())
$archiveExts = @(Get-OptionalProp $mappedCfg 'archive_extensions' @())
$substDrive = ([string](Get-OptionalProp $mappedCfg 'subst_drive' 'G:')).TrimEnd('\')
if ($substDrive -notmatch '^[A-Za-z]:$') {
    throw "Invalid mapped.subst_drive '$substDrive' (expected drive letter like 'G:')."
}
$substRoot = $substDrive + '\'
$packageId = [string](Get-OptionalProp $mappedCfg 'package_id' '')
$titleHooksDefault = Resolve-ManifestPath (Get-OptionalProp $mappedCfg 'title_hooks_dll') $manifestDir
$configIniDefault = Resolve-ManifestPath (Get-OptionalProp $mappedCfg 'config_ini') $manifestDir
$defaultShaderPack = Resolve-ManifestPath (Get-OptionalProp $mappedCfg 'default_shader_pack') $manifestDir
$defaultPsoCacheDir = Resolve-ManifestPath (Get-OptionalProp $mappedCfg 'default_pso_cache_dir') $manifestDir
$defaultBcpackCacheDir = Resolve-ManifestPath (Get-OptionalProp $mappedCfg 'default_bcpack_cache_dir') $manifestDir
$resolvedPsoCacheDir = if ($presetPsoCacheDir) { $presetPsoCacheDir } else { $defaultPsoCacheDir }
$fallbackShaderPackName = [string](Get-OptionalProp $mappedCfg 'fallback_shader_pack_name' '')
if (-not $fallbackShaderPackName -and $defaultShaderPack) {
    $fallbackShaderPackName = [System.IO.Path]::GetFileName($defaultShaderPack)
}
$defaultWorkDir = Resolve-ManifestPath (Get-OptionalProp $mappedCfg 'work_dir' 'work') $manifestDir
$workOverrideRoot = Resolve-ManifestPath (Get-OptionalProp $mappedCfg 'work_override_root' 'build') $manifestDir
$defaultReportDir = Resolve-ManifestPath (Get-OptionalProp $mappedCfg 'report_dir' 'build') $manifestDir
$playSessionsDir = Resolve-ManifestPath (Get-OptionalProp $mappedCfg 'play_sessions_dir' 'build/play_sessions') $manifestDir
$sessionPrefix = [string](Get-OptionalProp $mappedCfg 'session_prefix' 'session')

$dllPath = Resolve-DefaultDllDirectory
if ($LockUpscalerOff) {
    foreach ($fsrName in @('amd_fidelityfx_loader_xbox.dll', 'amd_fidelityfx_upscaler_xbox.dll')) {
        if (-not (Test-Path -LiteralPath (Join-Path $dllPath $fsrName) -PathType Leaf)) {
            throw "Benchmark Off lock requires the compatibility shim DLL: $fsrName"
        }
    }
}
if ($Playable -and -not $DryRun) {
    $requiredPlayable = @(Get-OptionalProp $mappedCfg 'required_playable_dlls' @(
        'GameInput.dll', 'd3d12_xs.dll', 'xmem.dll', 'AcpHal.dll',
        'xapu.dll', 'chad.dll', 'XCRDAPI.dll', 'xg_xs.dll'
    ))
    if (-not $DisableXgrShim -and ('xgameruntime.dll' -notin $requiredPlayable)) {
        $requiredPlayable += 'xgameruntime.dll'
    }
    $missingDlls = @()
    foreach ($dll in $requiredPlayable) {
        $dp = Join-Path $dllPath $dll
        if (-not (Test-Path -LiteralPath $dp -PathType Leaf)) {
            $missingDlls += $dp
        }
    }
    if ($missingDlls.Count -gt 0) {
        $nl = [Environment]::NewLine
        throw ("Missing required compatibility DLL(s) under {0}:{1} - {2}" -f $dllPath, $nl, ($missingDlls -join ($nl + ' - ')))
    }
}

$workOverride = [Environment]::GetEnvironmentVariable('PC_COMPAT_RUNNER_WORK_ROOT', 'Process')
if ([string]::IsNullOrWhiteSpace($workOverride)) {
    $work = $defaultWorkDir
} else {
    $allowedRoot = [IO.Path]::GetFullPath($workOverrideRoot).TrimEnd('\') + '\'
    $requestedWork = [IO.Path]::GetFullPath($workOverride)
    if (-not $requestedWork.StartsWith($allowedRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw "PC_COMPAT_RUNNER_WORK_ROOT must stay under $allowedRoot"
    }
    $work = $requestedWork
}
$stage = Join-Path $work 'mapped_root'

$diag = if ($DiagnosticRunner) {
    $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DiagnosticRunner)
} else {
    Join-Path $runnerRoot 'diag\build\launch_diag.exe'
}

$timestamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$report = if ($ReportPath) {
    $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($ReportPath)
} elseif ($Playable) {
    Join-Path $playSessionsDir ("{0}_{1}.txt" -f $sessionPrefix, $timestamp)
} else {
    Join-Path $defaultReportDir 'launch_mapped_report.txt'
}

$effectiveTelemetryFile = $null
if ($TelemetryPath) {
    $effectiveTelemetryFile = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($TelemetryPath)
} elseif ($Playable -and -not $EnableDebug) {
    $effectiveTelemetryFile = Join-Path $playSessionsDir ("{0}_{1}_telemetry.txt" -f $sessionPrefix, $timestamp)
} elseif ($NoDebugger -or $NoTrace) {
    $existingTel = [Environment]::GetEnvironmentVariable('PC_COMPAT_TELEMETRY_FILE', 'Process')
    if (-not [string]::IsNullOrEmpty($existingTel)) {
        $effectiveTelemetryFile = $existingTel
    } else {
        $effectiveTelemetryFile = Join-Path (Split-Path -Parent $report) 'telemetry.txt'
    }
}

$hostExe = Join-Path $dllPath 'boxpcxs-host.exe'

# Build the planned shader pack candidate list (matching boxpcxs precedence).
$oldTranslatedPack = [Environment]::GetEnvironmentVariable('PC_COMPAT_D3D12_TRANSLATED_SHADER_PACK', 'Process')
$oldShaderCacheDir = [Environment]::GetEnvironmentVariable('PC_COMPAT_D3D12_SHADER_CACHE_DIR', 'Process')
$translatedPackCandidates = @()
if ($defaultShaderPack) { $translatedPackCandidates += $defaultShaderPack }
if ($fallbackShaderPackName) { $translatedPackCandidates += (Join-Path $dllPath $fallbackShaderPackName) }
if ($presetPack) {
    $translatedPackCandidates = @($presetPack)
} elseif (-not [string]::IsNullOrWhiteSpace($oldTranslatedPack)) {
    $prefixCands = @($oldTranslatedPack)
    if ($fallbackShaderPackName) { $prefixCands += (Join-Path $oldTranslatedPack $fallbackShaderPackName) }
    $translatedPackCandidates = $prefixCands + $translatedPackCandidates
} elseif (-not [string]::IsNullOrWhiteSpace($oldShaderCacheDir) -and $fallbackShaderPackName) {
    $translatedPackCandidates = @(Join-Path $oldShaderCacheDir $fallbackShaderPackName) + $translatedPackCandidates
}
$resolvedShaderPack = $null
foreach ($cand in $translatedPackCandidates) {
    if (-not [string]::IsNullOrWhiteSpace($cand) -and (Test-Path -LiteralPath $cand -PathType Leaf)) {
        $resolvedShaderPack = (Resolve-Path -LiteralPath $cand).ProviderPath
        break
    }
}

if ($DryRun) {
    $plan = [ordered]@{
        manifest          = $manifestPath
        target_name       = [string](Get-OptionalProp $cfg 'name' '')
        playable          = $Playable.IsPresent
        preset            = $Preset
        game_root         = $gameRoot
        layout_glob       = $layoutGlob
        target_exe        = $targetName
        subst_drive       = $substDrive
        dll_directory     = $dllPath
        diag_exe          = $diag
        native_host       = $NativeHost.IsPresent
        host_exe          = $hostExe
        work_dir          = $work
        stage_dir         = $stage
        report_path       = $report
        telemetry_path    = $effectiveTelemetryFile
        timeout_ms        = $TimeoutMs
        package_id        = $packageId
        title_hooks_dll   = $titleHooksDefault
        config_ini        = $configIniDefault
        shader_pack       = $resolvedShaderPack
        pso_cache_dir     = $resolvedPsoCacheDir
        bcpack_cache_dir  = if ($env:PC_COMPAT_XCRDAPI_BCPACK_CACHE_DIR) {
            $env:PC_COMPAT_XCRDAPI_BCPACK_CACHE_DIR
        } else { $defaultBcpackCacheDir }
        console_profile   = $ConsoleProfile
        upscaler_mode     = $UpscalerMode
        lock_upscaler_off = $LockUpscalerOff.IsPresent
        no_debugger       = $NoDebugger.IsPresent
        no_debug_layer    = $NoDebugLayer.IsPresent
        no_trace          = $NoTrace.IsPresent
    }
    $plan | ConvertTo-Json -Depth 6 | Write-Output
    exit 0
}

if (-not (Test-Path -LiteralPath $gameRoot -PathType Container)) {
    throw "Configured mapped.game_root does not exist: $gameRoot"
}
if ($NativeHost -and -not (Test-Path -LiteralPath $hostExe -PathType Leaf)) {
    throw "Build and deploy boxpcxs-host.exe first: $hostExe"
}
$layout = @(Get-ChildItem -LiteralPath $gameRoot -File -Filter $layoutGlob)
if ($layout.Count -ne 1) {
    throw "Expected one layout manifest matching '$layoutGlob' in $gameRoot (found $($layout.Count))."
}
if (-not (Test-Path -LiteralPath $diag -PathType Leaf)) {
    throw "Diagnostic runner not found: $diag (build via boxpcxs-runner/diag/build.ps1)."
}
$reportDir = Split-Path -Parent $report
if ($reportDir -and -not (Test-Path -LiteralPath $reportDir -PathType Container)) {
    if ($Playable) {
        New-Item -ItemType Directory -Force -Path $reportDir | Out-Null
    } else {
        throw "The diagnostic report directory does not exist: $reportDir"
    }
}
$driveEscape = [regex]::Escape($substDrive)
if ((Test-Path -LiteralPath $substRoot) -or ((& subst.exe) -match "(?im)^$driveEscape")) {
    throw "$substDrive is already in use."
}
$targetProcName = [IO.Path]::GetFileNameWithoutExtension($targetName)
if (Get-Process -Name $targetProcName, 'boxpcxs-host' -ErrorAction SilentlyContinue) {
    throw "The target executable ($targetProcName or boxpcxs-host) is already running."
}

if ($Playable) {
    Write-Host '============================================================'
    Write-Host ("  {0} - BoxPCXS Runner (Playable)" -f (Get-OptionalProp $cfg 'name' $targetName))
    Write-Host '============================================================'
    Write-Host ("  DLL Dir     : {0}" -f $dllPath)
    Write-Host ("  Session Log : {0}" -f $report)
    Write-Host ("  Telemetry   : {0}" -f $(if ($EnableDebug) { 'Debugger trace stream' } else { $effectiveTelemetryFile }))
    Write-Host ("  Timeout     : {0} ms" -f $TimeoutMs)
    Write-Host ("  Mode        : {0}" -f $(if ($EnableDebug) { 'Debug (Debugger + DebugLayer + Trace ON)' } else { 'Playable FPS (NoDebugger + NoDebugLayer + NoTrace)' }))
    Write-Host ("  Mouse Look  : {0}" -f $(if ($EnableMouseLook) { 'Always ON (PC_COMPAT_GAMEINPUT_MOUSE=1)' } else { 'Hold RMB inside window / I,J,K,L' }))
    Write-Host '============================================================'
}

[xml]$package = Get-Content -LiteralPath $layout[0].FullName -Raw
$rootedStage = [IO.Path]::GetFullPath($stage).TrimEnd('\') + '\'
$rootedSource = [IO.Path]::GetFullPath($gameRoot).TrimEnd('\') + '\'
$entries = @(foreach ($chunk in $package.Package.Chunk) {
    foreach ($group in $chunk.FileGroup) {
        ($group.DestinationPath.Trim('\') + '\' + $group.Include).TrimStart('\')
    }
})
$entries += @($layout[0].Name)
foreach ($extra in $extraEntries) {
    if (-not [string]::IsNullOrWhiteSpace([string]$extra) -and ([string]$extra -notin $entries)) {
        $entries += [string]$extra
    }
}

$workBoundary = [IO.Path]::GetFullPath((Split-Path -Parent $work))
function New-PlainDirectory([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    if ($full -eq $workBoundary -or $full -eq [IO.Path]::GetPathRoot($full)) { return }
    New-PlainDirectory (Split-Path -Parent $full)
    if (-not (Test-Path -LiteralPath $full)) {
        New-Item -ItemType Directory -Path $full | Out-Null
    }
    $item = Get-Item -LiteralPath $full -Force
    if (-not $item.PSIsContainer -or ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Expected a regular staging directory at $full."
    }
}

function Get-LinkTargetOf($Item) {
    if ($Item.LinkTarget) { return $Item.LinkTarget }
    if ($Item.Target) {
        if ($Item.Target -is [array]) { return ($Item.Target | Select-Object -First 1) }
        return $Item.Target
    }
    return $null
}

$locks = [Collections.Generic.List[IO.FileStream]]::new()
$savedEnv = [ordered]@{}
function Set-ScopedEnv([string]$Name, $Value) {
    if (-not $savedEnv.Contains($Name)) {
        $savedEnv[$Name] = [Environment]::GetEnvironmentVariable($Name, 'Process')
    }
    [Environment]::SetEnvironmentVariable($Name, $Value, 'Process')
}
function Set-ScopedEnvIfUnset([string]$Name, [string]$Value) {
    $cur = [Environment]::GetEnvironmentVariable($Name, 'Process')
    if ([string]::IsNullOrEmpty($cur)) {
        Set-ScopedEnv $Name $Value
    }
}

$preparedImage = $null
$mapped = $false
$stagedXgrShim = $false
$xgrStagePath = Join-Path $stage 'xgameruntime.dll'
$stagedGameInput = $false
$gameInputStagePath = Join-Path $stage 'GameInput.dll'
$stagedXAudio2 = $false
$xaudio2StagePath = Join-Path $stage 'XAudio2_9.dll'
$fsrXboxGameDlls = @(
    'amd_fidelityfx_loader_xbox.dll',
    'amd_fidelityfx_upscaler_xbox.dll'
)
$fsrXboxShimDlls = @(
    'amd_fidelityfx_loader_xbox.dll',
    'amd_fidelityfx_upscaler_xbox.dll',
    'amd_fidelityfx_dx12.dll'
)
$stagedFsrXboxGameRestores = [Collections.Generic.List[string]]::new()
$stagedFsrDx12 = $false
$fsrDx12StagePath = Join-Path $stage 'amd_fidelityfx_dx12.dll'
$stagedXboxBvhBuilder = $false
$xboxBvhBuilderStagePath = Join-Path $stage 'XboxBvhBuilder.dll'
$result = 1

try {
    New-PlainDirectory $work
    New-PlainDirectory $stage

    # Sweep stale top-level native-host derivative executables (bpx-*.tmp).
    $cleanedStale = 0
    $lockedStale = 0
    foreach ($staleItem in @(Get-ChildItem -LiteralPath $stage -Filter 'bpx-*.tmp' -Force -ErrorAction SilentlyContinue)) {
        if ($staleItem.PSIsContainer -or ($staleItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) { continue }
        Remove-Item -LiteralPath $staleItem.FullName -Force -ErrorAction SilentlyContinue
        if (-not (Test-Path -LiteralPath $staleItem.FullName)) { ++$cleanedStale } else { ++$lockedStale }
    }
    if ($cleanedStale -gt 0) {
        Write-Host "Cleaned $cleanedStale stale native-host derivative file(s) (bpx-*.tmp) from $stage."
    }
    if ($lockedStale -gt 0) {
        Write-Warning "Unable to remove $lockedStale stale native-host derivative file(s) (bpx-*.tmp) from $stage (still locked)."
    }

    $linked = 0
    foreach ($entry in $entries) {
        $source = [IO.Path]::GetFullPath([IO.Path]::Combine($gameRoot, $entry))
        $destination = [IO.Path]::GetFullPath([IO.Path]::Combine($stage, $entry))
        if (-not $source.StartsWith($rootedSource, [StringComparison]::OrdinalIgnoreCase) -or
            -not $destination.StartsWith($rootedStage, [StringComparison]::OrdinalIgnoreCase)) {
            throw "Layout path escapes its directory: $entry"
        }
        $asset = Get-Item -LiteralPath $source -Force
        if ($asset.PSIsContainer -or ($asset.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Expected a regular source file at $source."
        }
        New-PlainDirectory (Split-Path -Parent $destination)
        $existing = Get-Item -LiteralPath $destination -Force -ErrorAction SilentlyContinue
        $archive = $asset.Extension -in $archiveExts
        $isReplaceableGameDll = ($entry -in $fsrXboxGameDlls) -or ($entry -ieq 'XboxBvhBuilder.dll')
        if ($existing -and ($existing.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            $linkTarget = Get-LinkTargetOf $existing
            if ($isReplaceableGameDll -and -not $archive) {
                Remove-Item -LiteralPath $destination -Force
                Copy-Item -LiteralPath $source -Destination $destination -Force
                continue
            }
            if (-not $archive -or $existing.LinkType -ne 'SymbolicLink' -or $linkTarget -ne $source) {
                throw "Unexpected staging link at $destination."
            }
        } elseif ($existing) {
            if ($archive -or $existing.PSIsContainer -or $existing.Length -ne $asset.Length -or
                (Get-FileHash -LiteralPath $destination).Hash -ne (Get-FileHash -LiteralPath $source).Hash) {
                if ($isReplaceableGameDll -and -not $archive -and -not $existing.PSIsContainer) {
                    Copy-Item -LiteralPath $source -Destination $destination -Force
                    continue
                }
                throw "Unexpected staging file at $destination."
            }
            continue
        } elseif (-not $archive) {
            Copy-Item -LiteralPath $source -Destination $destination
            continue
        }
        $locks.Add([IO.File]::Open($source, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read))
        if (-not $existing) {
            New-Item -ItemType SymbolicLink -Path $destination -Target $source | Out-Null
        }
        ++$linked
    }

    $xgrSourcePath = Join-Path $dllPath 'xgameruntime.dll'
    if ($DisableXgrShim) {
        if (Test-Path -LiteralPath $xgrStagePath) { Remove-Item -LiteralPath $xgrStagePath -Force }
        Write-Host 'xgameruntime.dll shim staging disabled (-DisableXgrShim).'
    } elseif (Test-Path -LiteralPath $xgrSourcePath -PathType Leaf) {
        Copy-Item -LiteralPath $xgrSourcePath -Destination $xgrStagePath -Force
        $stagedXgrShim = $true
        Write-Host "Staged xgameruntime.dll into $substRoot from $xgrSourcePath."
    }

    $gameInputSourcePath = Join-Path $dllPath 'GameInput.dll'
    if (Test-Path -LiteralPath $gameInputSourcePath -PathType Leaf) {
        Copy-Item -LiteralPath $gameInputSourcePath -Destination $gameInputStagePath -Force
        $stagedGameInput = $true
        Write-Host "Staged GameInput.dll into $substRoot from $gameInputSourcePath."
    }

    $xaudio2SourcePath = Join-Path $dllPath 'XAudio2_9.dll'
    if (Test-Path -LiteralPath $xaudio2SourcePath -PathType Leaf) {
        Copy-Item -LiteralPath $xaudio2SourcePath -Destination $xaudio2StagePath -Force
        $stagedXAudio2 = $true
        Write-Host "Staged XAudio2_9.dll into $substRoot from $xaudio2SourcePath."
    }

    if ($DisableFsrXboxShim) {
        foreach ($fsrName in $fsrXboxGameDlls) {
            $fsrGameSource = Join-Path $gameRoot $fsrName
            $fsrStageDest = Join-Path $stage $fsrName
            if (Test-Path -LiteralPath $fsrGameSource -PathType Leaf) {
                $existingFsr = Get-Item -LiteralPath $fsrStageDest -Force -ErrorAction SilentlyContinue
                $needsRestore = $true
                if ($existingFsr -and -not $existingFsr.PSIsContainer -and -not ($existingFsr.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                    $gameAsset = Get-Item -LiteralPath $fsrGameSource -Force
                    if ($existingFsr.Length -eq $gameAsset.Length -and
                        (Get-FileHash -LiteralPath $fsrStageDest).Hash -eq (Get-FileHash -LiteralPath $fsrGameSource).Hash) {
                        $needsRestore = $false
                    }
                }
                if ($needsRestore) {
                    if ($existingFsr -and ($existingFsr.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                        Remove-Item -LiteralPath $fsrStageDest -Force
                    }
                    Copy-Item -LiteralPath $fsrGameSource -Destination $fsrStageDest -Force
                }
            }
        }
        if (Test-Path -LiteralPath $fsrDx12StagePath) { Remove-Item -LiteralPath $fsrDx12StagePath -Force }
        Write-Host 'FSR Xbox SDK shim staging disabled (-DisableFsrXboxShim); using original game FSR DLLs.'
    } else {
        foreach ($fsrName in $fsrXboxShimDlls) {
            $fsrSourcePath = Join-Path $dllPath $fsrName
            $fsrStageDest = Join-Path $stage $fsrName
            if (Test-Path -LiteralPath $fsrSourcePath -PathType Leaf) {
                $existingFsr = Get-Item -LiteralPath $fsrStageDest -Force -ErrorAction SilentlyContinue
                if ($existingFsr -and ($existingFsr.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                    Remove-Item -LiteralPath $fsrStageDest -Force
                }
                Copy-Item -LiteralPath $fsrSourcePath -Destination $fsrStageDest -Force
                if ($fsrName -eq 'amd_fidelityfx_dx12.dll') {
                    $stagedFsrDx12 = $true
                } else {
                    $stagedFsrXboxGameRestores.Add($fsrName)
                }
                Write-Host "Staged $fsrName into $substRoot from $fsrSourcePath."
            }
        }
    }

    & subst.exe $substDrive $stage
    if ($LASTEXITCODE -ne 0) { throw "Unable to map the staged resource layout as $substDrive." }
    $mapped = $true
    foreach ($entry in $entries) {
        if (-not (Test-Path -LiteralPath (Join-Path $substRoot $entry) -PathType Leaf)) {
            throw "Mapped file is missing at $substRoot$entry."
        }
    }
    Write-Host "Mapped $($entries.Count) files under $substRoot, including $linked source archives held open for shared reading."

    Set-ScopedEnv 'PC_COMPAT_TRACE' $(if ($NoTrace) { '0' } else { '1' })
    Set-ScopedEnv 'PC_COMPAT_D3D12_DEBUG' $(if ($NoDebugLayer) { '0' } else { '1' })

    if ($Playable) {
        Set-ScopedEnv 'PC_COMPAT_GAMEINPUT_KB' '1'
        Set-ScopedEnv 'PC_COMPAT_GAMEINPUT_MOUSE' $(if ($EnableMouseLook) { '1' } else { $null })
    }

    # Apply manifest default environment (only when not already set by caller).
    $defaultsObj = Get-OptionalProp $cfg 'defaults' $null
    foreach ($envBlock in @((Get-OptionalProp $defaultsObj 'env' $null), (Get-OptionalProp $mappedCfg 'default_env' $null))) {
        if ($envBlock) {
            foreach ($prop in $envBlock.PSObject.Properties) {
                Set-ScopedEnvIfUnset $prop.Name ([string]$prop.Value)
            }
        }
    }
    foreach ($kv in $presetEnv.GetEnumerator()) {
        Set-ScopedEnv $kv.Key $kv.Value
    }

    $effectiveHwRt = [Environment]::GetEnvironmentVariable('PC_COMPAT_D3D12_HW_RT', 'Process')
    $bvhShimSource = Join-Path $dllPath 'XboxBvhBuilder.dll'
    $bvhGameSource = Join-Path $gameRoot 'XboxBvhBuilder.dll'
    if ($effectiveHwRt -eq '0') {
        if (Test-Path -LiteralPath $bvhGameSource -PathType Leaf) {
            $existingBvh = Get-Item -LiteralPath $xboxBvhBuilderStagePath -Force -ErrorAction SilentlyContinue
            $needsBvhRestore = $true
            if ($existingBvh -and -not $existingBvh.PSIsContainer -and -not ($existingBvh.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                $gameBvhAsset = Get-Item -LiteralPath $bvhGameSource -Force
                if ($existingBvh.Length -eq $gameBvhAsset.Length -and
                    (Get-FileHash -LiteralPath $xboxBvhBuilderStagePath).Hash -eq (Get-FileHash -LiteralPath $bvhGameSource).Hash) {
                    $needsBvhRestore = $false
                }
            }
            if ($needsBvhRestore) {
                if ($existingBvh -and ($existingBvh.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                    Remove-Item -LiteralPath $xboxBvhBuilderStagePath -Force
                }
                Copy-Item -LiteralPath $bvhGameSource -Destination $xboxBvhBuilderStagePath -Force
            }
        }
        Write-Host 'XboxBvhBuilder.dll HW-RT shim disabled (PC_COMPAT_D3D12_HW_RT=0); using original game XboxBvhBuilder.dll.'
    } elseif (Test-Path -LiteralPath $bvhShimSource -PathType Leaf) {
        $existingBvh = Get-Item -LiteralPath $xboxBvhBuilderStagePath -Force -ErrorAction SilentlyContinue
        if ($existingBvh -and ($existingBvh.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            Remove-Item -LiteralPath $xboxBvhBuilderStagePath -Force
        }
        Copy-Item -LiteralPath $bvhShimSource -Destination $xboxBvhBuilderStagePath -Force
        $stagedXboxBvhBuilder = $true
        Write-Host "Staged XboxBvhBuilder.dll into $substRoot from $bvhShimSource."
    }

    if ($resolvedShaderPack) {
        Set-ScopedEnv 'PC_COMPAT_D3D12_TRANSLATED_SHADER_PACK' $resolvedShaderPack
        Write-Host "Translated shader pack: $resolvedShaderPack"
    }
    if ($presetPsoCacheDir) {
        Set-ScopedEnv 'PC_COMPAT_D3D12_PSO_CACHE_DIR' $presetPsoCacheDir
    } elseif ($defaultPsoCacheDir) {
        Set-ScopedEnvIfUnset 'PC_COMPAT_D3D12_PSO_CACHE_DIR' $defaultPsoCacheDir
    }
    if ($defaultBcpackCacheDir) {
        Set-ScopedEnvIfUnset 'PC_COMPAT_XCRDAPI_BCPACK_CACHE_DIR' $defaultBcpackCacheDir
    }
    if ($packageId) {
        Set-ScopedEnvIfUnset 'PC_COMPAT_PACKAGE_ID' $packageId
    }
    if ($titleHooksDefault -and (Test-Path -LiteralPath $titleHooksDefault -PathType Leaf)) {
        if ([string]::IsNullOrEmpty([Environment]::GetEnvironmentVariable('PC_COMPAT_TITLE_HOOKS_DLL', 'Process'))) {
            Set-ScopedEnv 'PC_COMPAT_TITLE_HOOKS_DLL' $titleHooksDefault
            Write-Host "Title hooks DLL enabled: $titleHooksDefault"
        }
    }

    $oldConfigPath = [Environment]::GetEnvironmentVariable('PC_COMPAT_CONFIG_PATH', 'Process')
    $settingsIniPath = $configIniDefault
    if (-not [string]::IsNullOrWhiteSpace($oldConfigPath)) {
        $settingsIniPath = $oldConfigPath
    } elseif (-not [string]::IsNullOrWhiteSpace($env:PC_COMPAT_ROOT)) {
        $settingsIniPath = Join-Path $env:PC_COMPAT_ROOT 'config\pc_compat_settings.ini'
    } elseif ($settingsIniPath) {
        Set-ScopedEnv 'PC_COMPAT_CONFIG_PATH' $settingsIniPath
    }

    $iniConsoleProfile = $null
    $iniUpscalerMode = $null
    $iniUpscalerQuality = $null
    if ($settingsIniPath -and (Test-Path -LiteralPath $settingsIniPath -PathType Leaf)) {
        foreach ($rawLine in Get-Content -LiteralPath $settingsIniPath) {
            $line = ($rawLine -split '[#;]', 2)[0].Trim()
            if (-not $line -or $line.StartsWith('[')) { continue }
            $eqIdx = $line.IndexOf('=')
            if ($eqIdx -le 0) { continue }
            $k = $line.Substring(0, $eqIdx).Trim()
            $v = $line.Substring($eqIdx + 1).Trim()
            switch -Exact ($k.ToLowerInvariant()) {
                'consoleprofile'  { if ($v) { $iniConsoleProfile = $v } }
                'upscalermode'    {
                    if ($v) {
                        $iniUpscalerMode = switch ($v) {
                            'Auto'  { 'Auto' }
                            'FSR'   { 'FSR' }
                            '1'     { 'FSR' }
                            default { 'Off' }
                        }
                    }
                }
                'upscalerquality' { if ($v) { $iniUpscalerQuality = $v } }
            }
        }
    }

    $oldConsoleProfile = [Environment]::GetEnvironmentVariable('PC_COMPAT_CONSOLE_PROFILE', 'Process')
    if ($ConsoleProfile -eq 'XSX' -or $ConsoleProfile -eq 'XSS') {
        Set-ScopedEnv 'PC_COMPAT_CONSOLE_PROFILE' $ConsoleProfile
        Write-Host "Console profile set (-ConsoleProfile): $ConsoleProfile"
    } elseif ($ConsoleProfile -eq 'Auto') {
        if ($iniConsoleProfile) {
            Set-ScopedEnv 'PC_COMPAT_CONSOLE_PROFILE' $iniConsoleProfile
            Write-Host "Console profile from INI (-ConsoleProfile Auto): $iniConsoleProfile"
        } elseif (-not [string]::IsNullOrEmpty($oldConsoleProfile)) {
            Set-ScopedEnv 'PC_COMPAT_CONSOLE_PROFILE' $null
        }
    } elseif ([string]::IsNullOrEmpty($oldConsoleProfile) -and $iniConsoleProfile) {
        Set-ScopedEnv 'PC_COMPAT_CONSOLE_PROFILE' $iniConsoleProfile
    }

    if ($LockUpscalerOff) {
        Set-ScopedEnv 'PC_COMPAT_BENCHMARK_UPSCALER_OFF' '1'
        Write-Host 'Benchmark upscaler lock: Off'
    }

    $oldFsrHookGame = [Environment]::GetEnvironmentVariable('PC_COMPAT_FSR_XBOX_HOOK_GAME', 'Process')
    $oldUpscalerMode = [Environment]::GetEnvironmentVariable('PC_COMPAT_UPSCALER_MODE', 'Process')
    if (-not [string]::IsNullOrEmpty($UpscalerMode)) {
        switch ($UpscalerMode) {
            'FSR' {
                Set-ScopedEnv 'PC_COMPAT_UPSCALER_MODE' 'FSR'
                Set-ScopedEnv 'PC_COMPAT_FSR_XBOX_HOOK_GAME' '1'
                Write-Host 'Upscaler mode set (-UpscalerMode FSR): PC_COMPAT_UPSCALER_MODE=FSR, PC_COMPAT_FSR_XBOX_HOOK_GAME=1'
            }
            'Off' {
                Set-ScopedEnv 'PC_COMPAT_UPSCALER_MODE' 'Off'
                Set-ScopedEnv 'PC_COMPAT_FSR_XBOX_HOOK_GAME' '0'
                Write-Host 'Upscaler mode set (-UpscalerMode Off): PC_COMPAT_UPSCALER_MODE=Off, PC_COMPAT_FSR_XBOX_HOOK_GAME=0'
            }
            'Auto' {
                Set-ScopedEnv 'PC_COMPAT_UPSCALER_MODE' 'Auto'
                if ([string]::IsNullOrEmpty($oldFsrHookGame)) {
                    Set-ScopedEnv 'PC_COMPAT_FSR_XBOX_HOOK_GAME' '1'
                }
                Write-Host 'Upscaler mode set (-UpscalerMode Auto): PC_COMPAT_UPSCALER_MODE=Auto'
            }
        }
    } else {
        if ([string]::IsNullOrEmpty($oldFsrHookGame)) {
            Set-ScopedEnv 'PC_COMPAT_FSR_XBOX_HOOK_GAME' '1'
        }
        if ([string]::IsNullOrEmpty($oldUpscalerMode) -and $iniUpscalerMode) {
            Set-ScopedEnv 'PC_COMPAT_UPSCALER_MODE' $iniUpscalerMode
        }
    }

    $oldUpscalerQuality = [Environment]::GetEnvironmentVariable('PC_COMPAT_UPSCALER_QUALITY', 'Process')
    if (-not [string]::IsNullOrEmpty($UpscalerQuality)) {
        Set-ScopedEnv 'PC_COMPAT_UPSCALER_QUALITY' $UpscalerQuality
        Write-Host "Upscaler quality set (-UpscalerQuality): PC_COMPAT_UPSCALER_QUALITY=$UpscalerQuality"
    } elseif ($iniUpscalerQuality -and [string]::IsNullOrEmpty($oldUpscalerQuality)) {
        Set-ScopedEnv 'PC_COMPAT_UPSCALER_QUALITY' $iniUpscalerQuality
    }

    if (-not [string]::IsNullOrWhiteSpace($FsrSharpness)) {
        Set-ScopedEnv 'PC_COMPAT_FSR_SHARPNESS' $FsrSharpness
        Write-Host "FSR sharpness set (-FsrSharpness): $FsrSharpness"
    }
    if (-not [string]::IsNullOrWhiteSpace($MenuPrewarm)) {
        Set-ScopedEnv 'PC_COMPAT_D3D12_MENU_PREWARM' $MenuPrewarm
        Write-Host "Menu PSO prewarm mode set (-MenuPrewarm): $MenuPrewarm"
    }

    if (-not [string]::IsNullOrWhiteSpace($GameInputScript)) {
        Set-ScopedEnv 'PC_COMPAT_GAMEINPUT_SCRIPT' $GameInputScript
        Write-Host "GameInput script enabled (-GameInputScript): $GameInputScript"
    }
    if (-not [string]::IsNullOrWhiteSpace($GameInputScriptFile)) {
        $resolvedScriptFile = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($GameInputScriptFile)
        Set-ScopedEnv 'PC_COMPAT_GAMEINPUT_SCRIPT_FILE' $resolvedScriptFile
        Write-Host "GameInput script file enabled (-GameInputScriptFile): $resolvedScriptFile"
    }
    if (-not [string]::IsNullOrWhiteSpace($GameInputLiveFile)) {
        $resolvedLiveFile = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($GameInputLiveFile)
        Set-ScopedEnv 'PC_COMPAT_GAMEINPUT_LIVE_FILE' $resolvedLiveFile
        Write-Host "GameInput live file enabled (-GameInputLiveFile): $resolvedLiveFile"
    }
    if ($DisableVSync) {
        Set-ScopedEnv 'PC_COMPAT_D3D12_VSYNC' '0'
        Write-Host 'D3D12 VSync disabled (-DisableVSync -> PC_COMPAT_D3D12_VSYNC=0).'
    }

    if ($effectiveTelemetryFile) {
        $telemetryDir = Split-Path -Parent $effectiveTelemetryFile
        if ($telemetryDir -and -not (Test-Path -LiteralPath $telemetryDir -PathType Container)) {
            New-Item -ItemType Directory -Force -Path $telemetryDir | Out-Null
        }
        Remove-Item -LiteralPath $effectiveTelemetryFile -Force -ErrorAction SilentlyContinue
        Remove-Item -LiteralPath ($effectiveTelemetryFile + '.tmp') -Force -ErrorAction SilentlyContinue
        Set-ScopedEnv 'PC_COMPAT_TELEMETRY_FILE' $effectiveTelemetryFile
        Write-Host "In-process telemetry file: $effectiveTelemetryFile"
    }
    Set-ScopedEnv 'TEMP' $work
    Set-ScopedEnv 'TMP' $work

    $diagArgs = @()
    if ($NoDebugger) {
        Write-Host 'Direct no-debugger mode enabled (--no-debugger).'
        $diagArgs += '--no-debugger'
    }
    $executionExe = Join-Path $substRoot $targetName
    if ($NativeHost) {
        $candidate = Join-Path $substRoot ('bpx-' + [Guid]::NewGuid().ToString('N') + '.tmp')
        $preparedImage = $candidate
        & $hostExe prepare-exe $executionExe $candidate
        if ($LASTEXITCODE -ne 0) { throw 'Native host image preparation failed.' }
        $diagArgs += @('--hosted-image', $executionExe, $preparedImage)
        $executionExe = $hostExe
        Write-Host "Native execution host: $executionExe"
    }
    $diagArgs += @($executionExe, $dllPath, $substRoot, $TimeoutMs.ToString(), $report)
    if ($Keys) { $diagArgs += $Keys }
    & $diag @diagArgs
    $result = $LASTEXITCODE
} finally {
    try {
        if ($mapped) {
            try {
                if ($preparedImage) {
                    $preparedItem = Get-Item -LiteralPath $preparedImage -Force -ErrorAction SilentlyContinue
                    if ($preparedItem -and -not $preparedItem.PSIsContainer -and -not ($preparedItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                        try {
                            Remove-Item -LiteralPath $preparedImage -Force -ErrorAction Stop
                        } catch {
                            Write-Warning ("Unable to remove native-host derivative image '{0}' (may still be locked; will be swept on next startup): {1}" -f $preparedImage, $_.Exception.Message)
                        }
                    }
                }
            } finally {
                & subst.exe $substDrive /D
                if ($LASTEXITCODE -ne 0) { throw "Unable to remove the temporary $substDrive mapping." }
            }
        }
    } finally {
        if ($stagedXgrShim) { Remove-Item -LiteralPath $xgrStagePath -Force -ErrorAction SilentlyContinue }
        if ($stagedGameInput) { Remove-Item -LiteralPath $gameInputStagePath -Force -ErrorAction SilentlyContinue }
        if ($stagedXAudio2) { Remove-Item -LiteralPath $xaudio2StagePath -Force -ErrorAction SilentlyContinue }
        if ($stagedFsrDx12) { Remove-Item -LiteralPath $fsrDx12StagePath -Force -ErrorAction SilentlyContinue }
        foreach ($fsrName in $stagedFsrXboxGameRestores) {
            $fsrGameSource = Join-Path $gameRoot $fsrName
            $fsrStageDest = Join-Path $stage $fsrName
            if (Test-Path -LiteralPath $fsrGameSource -PathType Leaf) {
                Copy-Item -LiteralPath $fsrGameSource -Destination $fsrStageDest -Force -ErrorAction SilentlyContinue
            } else {
                Remove-Item -LiteralPath $fsrStageDest -Force -ErrorAction SilentlyContinue
            }
        }
        if ($stagedXboxBvhBuilder) {
            $bvhGameSource = Join-Path $gameRoot 'XboxBvhBuilder.dll'
            if (Test-Path -LiteralPath $bvhGameSource -PathType Leaf) {
                Copy-Item -LiteralPath $bvhGameSource -Destination $xboxBvhBuilderStagePath -Force -ErrorAction SilentlyContinue
            } else {
                Remove-Item -LiteralPath $xboxBvhBuilderStagePath -Force -ErrorAction SilentlyContinue
            }
        }
        foreach ($locked in $locks) { $locked.Dispose() }

        $keepSyncTrace = $KeepTrace.IsPresent -or ([Environment]::GetEnvironmentVariable('PC_COMPAT_KEEP_TRACE', 'Process') -eq '1')
        if (-not $keepSyncTrace) {
            $syncPruneRoots = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
            foreach ($candidatePath in @($report, $effectiveTelemetryFile)) {
                if (-not [string]::IsNullOrWhiteSpace($candidatePath)) {
                    $parentDir = Split-Path -Parent $candidatePath
                    if ($parentDir -and (Test-Path -LiteralPath $parentDir -PathType Container)) {
                        [void]$syncPruneRoots.Add($parentDir)
                        $capSub = Join-Path $parentDir 'capture'
                        if (Test-Path -LiteralPath $capSub -PathType Container) {
                            [void]$syncPruneRoots.Add($capSub)
                        }
                    }
                }
            }
            $envGbufDir = [Environment]::GetEnvironmentVariable('PC_COMPAT_D3D12_CAPTURE_GBUFFER_DIR', 'Process')
            if (-not [string]::IsNullOrWhiteSpace($envGbufDir) -and (Test-Path -LiteralPath $envGbufDir -PathType Container)) {
                [void]$syncPruneRoots.Add($envGbufDir)
            }
            foreach ($pruneDir in $syncPruneRoots) {
                Get-ChildItem -LiteralPath $pruneDir -Filter '*.sync.bin' -File -ErrorAction SilentlyContinue | Remove-Item -Force -ErrorAction SilentlyContinue
            }
        }

        if ($defaultReportDir -and (Test-Path -LiteralPath $defaultReportDir -PathType Container)) {
            $protectedRunDirs = [Collections.Generic.HashSet[string]]::new([StringComparer]::OrdinalIgnoreCase)
            foreach ($pPath in @($report, $effectiveTelemetryFile)) {
                if (-not [string]::IsNullOrWhiteSpace($pPath)) {
                    $pDir = Split-Path -Parent $pPath
                    if ($pDir) { [void]$protectedRunDirs.Add([IO.Path]::GetFullPath($pDir)) }
                }
            }
            if ($work) { [void]$protectedRunDirs.Add([IO.Path]::GetFullPath($work)) }

            $prunableRuns = [Collections.Generic.List[IO.DirectoryInfo]]::new()
            foreach ($subDir in @(Get-ChildItem -LiteralPath $defaultReportDir -Directory -ErrorAction SilentlyContinue)) {
                $fullSub = [IO.Path]::GetFullPath($subDir.FullName)
                if ($protectedRunDirs.Contains($fullSub)) { continue }
                if ($subDir.Name -in @('obj', 'play_sessions', 'cache', 'work', 'save', 'rt', 'pso', 'mapped_root')) { continue }
                if ((Test-Path -LiteralPath (Join-Path $fullSub '.baseline') -PathType Leaf) -or
                    ($subDir.Name -imatch '^(p\d+-|m[0-5]-|.*baseline)')) {
                    continue
                }
                $looksLikeRun = ($subDir.Name -imatch '^(verify[-_]|run[-_]|play[-_]|\d{8}[-_])') -or
                    (Test-Path -LiteralPath (Join-Path $fullSub 'telemetry.txt') -PathType Leaf) -or
                    (Test-Path -LiteralPath (Join-Path $fullSub 'report.txt') -PathType Leaf) -or
                    (Test-Path -LiteralPath (Join-Path $fullSub 'playtest_report.json') -PathType Leaf) -or
                    (Test-Path -LiteralPath (Join-Path $fullSub 'runtime-manifest.json') -PathType Leaf)
                if ($looksLikeRun) {
                    $prunableRuns.Add($subDir)
                }
            }
            if ($prunableRuns.Count -gt 3) {
                $toDelete = @($prunableRuns | Sort-Object LastWriteTimeUtc -Descending | Select-Object -Skip 3)
                foreach ($oldDir in $toDelete) {
                    Remove-Item -LiteralPath $oldDir.FullName -Recurse -Force -ErrorAction SilentlyContinue
                }
            }
        }

        foreach ($kv in $savedEnv.GetEnumerator()) {
            [Environment]::SetEnvironmentVariable($kv.Key, $kv.Value, 'Process')
        }
        if ($Playable) {
            Write-Host ("Session log saved to: {0}" -f $report)
        }
    }
}
exit $result
