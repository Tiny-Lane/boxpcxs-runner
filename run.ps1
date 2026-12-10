#Requires -Version 7.0
# Unified BoxPCXS runner for active targets, mapped GDKX titles, and passive playtests.
param(
    [Parameter(Mandatory)][string]$Manifest,
    [ValidateSet('test', 'launch', 'play', 'precompile', 'analyze')][string]$Action = 'test',
    [ValidateSet('Performance', 'Release', 'Diagnostic', 'Debug')][string]$Profile = 'Diagnostic',
    [switch]$Build,
    [switch]$Translate,
    [switch]$SkipHost,
    [switch]$SkipPc,
    [string]$Mode,
    [string]$ApiProbe,
    [switch]$UmaInitialCommon,
    [switch]$NoReflection,
    [switch]$StreamingHook,
    [switch]$DisplayProbe,
    [switch]$Present,
    [Alias('EnableTrace')][switch]$Trace,
    [Alias('EnableD3D12Debug')][switch]$DebugLayer,
    [switch]$PhaseProfile,
    [switch]$NoMemoryAudit,
    [ValidateSet('XSS', 'XSX', 'Auto')][string]$ConsoleProfile,
    [ValidateSet('Auto', 'Off', 'FSR')][string]$UpscalerMode,
    [ValidateSet('Native', 'Quality', 'Balanced', 'Performance', 'UltraPerformance')][string]$UpscalerQuality,
    [string]$FsrSharpness,
    [ValidateSet('auto', '1', '0', 'cold_only')][string]$MenuPrewarm,
    [string]$GameInputScript,
    [switch]$LockUpscalerOff,
    [string]$Preset,
    [switch]$NativeHost,
    [switch]$DisableVSync,
    [switch]$DisableXgrShim,
    [switch]$DisableFsrXboxShim,
    [switch]$NoDebugger,
    [switch]$NoDebugLayer,
    [switch]$NoTrace,
    [switch]$EnableMouseLook,
    [Alias('EnableDebug')][switch]$EnableDebugger,
    [switch]$EnableWin32DebugHeap,
    [switch]$WaitComputePrewarm,
    [switch]$DryRun,
    [ValidateRange(50, 5000)][int]$SampleMs = 0,
    [ValidateRange(0, 4096)][int]$CaptureEvery = 0,
    [ValidateRange(0, 600)][int]$TimeoutSeconds = 0,
    [ValidateRange(0, 3600)][double]$Duration = 0,
    [ValidateRange(0, 4096)][int]$Frames = 0,
    [ValidateRange(0, 1000)][int]$Dispatches = 0,
    [ValidateRange(-1, 4096)][int]$MinPresents = -1,
    [ValidateRange(1, 20)][int]$Repeat = 1,
    [string]$Tag,
    [string]$Baseline,
    [string]$RuntimeBin,
    [string]$D3D12Dll,
    [string]$Transcoder,
    [string]$OutRoot,
    [string]$ReportPath,
    [string]$TelemetryPath,
    [string]$AnalyzeDir,
    [string[]]$PrecompileArgs
)
$ErrorActionPreference = 'Stop'

$fwRoot = $PSScriptRoot
. (Join-Path $fwRoot 'runner/process.ps1')
. (Join-Path $fwRoot 'collectors/telemetry.ps1')
. (Join-Path $fwRoot 'pipeline/prewarm.ps1')
. (Join-Path $fwRoot 'runner/manifest.ps1')

$manifestInfo = Read-RunnerManifest $Manifest
$manifestPath = $manifestInfo.Path
$manifestDir = $manifestInfo.Directory
$cfg = $manifestInfo.Config

$defaultsCfg = Get-OptionalProp $cfg 'defaults' ([pscustomobject]@{})
$runtimeCfg = Get-OptionalProp $cfg 'runtime' ([pscustomobject]@{})
$validation = Get-OptionalProp $cfg 'validation' ([pscustomobject]@{})
$mappedCfg = Get-OptionalProp $cfg 'mapped' $null
$passiveCfg = Get-OptionalProp $cfg 'passive' $null
$manifestKind = [string](Get-OptionalProp $cfg 'kind' 'active_demo')

# Action: analyze existing passive/mapped output directory read-only.
if ($Action -eq 'analyze') {
    if (-not $AnalyzeDir) {
        throw '-Action analyze requires -AnalyzeDir <path>.'
    }
    $playtestScript = Join-Path $fwRoot 'passive/playtest.py'
    $analyzeArgs = @($playtestScript, '--manifest', $manifestPath, '--analyze-only', (Resolve-Path -LiteralPath $AnalyzeDir).Path)
    & python @analyzeArgs
    exit $LASTEXITCODE
}

# Action: offline PSO precompilation using manifest shader pack & PSO cache defaults.
if ($Action -eq 'precompile') {
    $precompileScript = Join-Path $fwRoot 'pipeline/precompile_shaders/Precompile-Shaders.ps1'
    $argsList = @()
    $packPath = $null
    $outDir = $null
    if ($mappedCfg) {
        $packRel = Get-OptionalProp $mappedCfg 'default_shader_pack' $null
        $outDirRel = Get-OptionalProp $mappedCfg 'default_pso_cache_dir' $null
        if (-not [string]::IsNullOrWhiteSpace($Preset)) {
            $presetCfg = Get-ManifestPreset $mappedCfg $Preset $manifestPath
            $presetPackRel = Get-OptionalProp $presetCfg 'shader_pack' $null
            $presetPsoCacheDirRel = Get-OptionalProp $presetCfg 'pso_cache_dir' $null
            if ($presetPackRel) { $packRel = $presetPackRel }
            if ($presetPsoCacheDirRel) { $outDirRel = $presetPsoCacheDirRel }
        }
        if ($packRel) { $packPath = Resolve-ManifestPath $packRel $manifestDir }
        if ($outDirRel) { $outDir = Resolve-ManifestPath $outDirRel $manifestDir }
    } elseif ($cfg.PSObject.Properties['shaders'] -and $cfg.shaders) {
        $pDir = Resolve-ManifestPath (Get-OptionalProp $cfg.shaders 'pack_dir') $manifestDir
        $pName = Get-OptionalProp $cfg.shaders 'pack_name' $null
        if ($pDir -and $pName) { $packPath = Join-Path $pDir $pName }
        $outDir = $pDir
    }
    $hasExplicitPack = $PrecompileArgs -and ($PrecompileArgs -contains '-PackPath')
    $hasExplicitOut = $PrecompileArgs -and ($PrecompileArgs -contains '-OutDir')
    $hasExplicitRuntimeBin = $PrecompileArgs -and ($PrecompileArgs -contains '-RuntimeBin')
    $precompileBin = if ($RuntimeBin) { [System.IO.Path]::GetFullPath($RuntimeBin) }
        else { Resolve-ManifestPath (Get-OptionalProp $runtimeCfg 'default_runtime_bin' $null) $manifestDir }
    if ($packPath -and -not $hasExplicitPack) { $argsList += @('-PackPath', $packPath) }
    if ($outDir -and -not $hasExplicitOut) { $argsList += @('-OutDir', $outDir) }
    if ($precompileBin -and -not $hasExplicitRuntimeBin) { $argsList += @('-RuntimeBin', $precompileBin) }
    if ($NativeHost -and (-not $PrecompileArgs -or ($PrecompileArgs -notcontains '-NativeHost'))) {
        $argsList += '-NativeHost'
    }
    if ($PrecompileArgs) { $argsList += $PrecompileArgs }
    if ($DryRun) {
        [ordered]@{ action = $Action; script = $precompileScript; arguments = $argsList } | ConvertTo-Json -Depth 4
        exit 0
    }
    # -File binds the named tokens. Array splatting into a script call binds them positionally.
    & pwsh -NoProfile -File $precompileScript @argsList
    exit $LASTEXITCODE
}

# Action: direct launch / play for mapped GDKX titles.
if (($Action -eq 'launch' -or $Action -eq 'play') -and $mappedCfg) {
    $mappedScript = Join-Path $fwRoot 'mapped/launch_mapped.ps1'
    $mappedParams = @{ Manifest = $manifestPath }
    if ($Action -eq 'play') { $mappedParams.Playable = $true }
    if ($PSBoundParameters.ContainsKey('TimeoutSeconds')) { $mappedParams.TimeoutMs = $TimeoutSeconds * 1000 }
    if ($RuntimeBin) { $mappedParams.DllDirectory = [System.IO.Path]::GetFullPath($RuntimeBin) }
    if ($ConsoleProfile) { $mappedParams.ConsoleProfile = $ConsoleProfile }
    if ($UpscalerMode) { $mappedParams.UpscalerMode = $UpscalerMode }
    if ($UpscalerQuality) { $mappedParams.UpscalerQuality = $UpscalerQuality }
    if ($FsrSharpness) { $mappedParams.FsrSharpness = $FsrSharpness }
    if ($MenuPrewarm) { $mappedParams.MenuPrewarm = $MenuPrewarm }
    if ($GameInputScript) { $mappedParams.GameInputScript = $GameInputScript }
    if ($LockUpscalerOff) { $mappedParams.LockUpscalerOff = $true }
    if ($Preset) { $mappedParams.Preset = $Preset }
    if ($PSBoundParameters.ContainsKey('NativeHost')) { $mappedParams.NativeHost = $NativeHost }
    if ($DisableVSync) { $mappedParams.DisableVSync = $true }
    if ($DisableXgrShim) { $mappedParams.DisableXgrShim = $true }
    if ($DisableFsrXboxShim) { $mappedParams.DisableFsrXboxShim = $true }
    if ($PSBoundParameters.ContainsKey('NoDebugger')) { $mappedParams.NoDebugger = $NoDebugger }
    if ($PSBoundParameters.ContainsKey('NoDebugLayer')) { $mappedParams.NoDebugLayer = $NoDebugLayer }
    if ($PSBoundParameters.ContainsKey('NoTrace')) { $mappedParams.NoTrace = $NoTrace }
    if ($PSBoundParameters.ContainsKey('EnableMouseLook')) { $mappedParams.EnableMouseLook = $EnableMouseLook }
    if ($PSBoundParameters.ContainsKey('EnableDebugger')) { $mappedParams.EnableDebugger = $EnableDebugger }
    if ($PSBoundParameters.ContainsKey('Trace')) { $mappedParams.EnableTrace = $Trace }
    if ($PSBoundParameters.ContainsKey('DebugLayer')) { $mappedParams.EnableD3D12Debug = $DebugLayer }
    if ($PhaseProfile) { $mappedParams.PhaseProfile = $true }
    if ($EnableWin32DebugHeap) { $mappedParams.EnableWin32DebugHeap = $true }
    if ($ReportPath) { $mappedParams.ReportPath = $ReportPath }
    if ($TelemetryPath) { $mappedParams.TelemetryPath = $TelemetryPath }
    if ($DryRun) { $mappedParams.DryRun = $true }
    & $mappedScript @mappedParams
    exit $LASTEXITCODE
}

# Resolve effective parameters from CLI overrides or manifest defaults.
$effMode = if ($Mode) { $Mode } elseif (Get-OptionalProp $defaultsCfg 'mode' $null) { [string]$defaultsCfg.mode } else { 'uma-tiled' }
$effApiProbe = if ($ApiProbe) { $ApiProbe } elseif (Get-OptionalProp $defaultsCfg 'api_probe' $null) { [string]$defaultsCfg.api_probe } else { 'none' }
$effConsole = if ($ConsoleProfile) { $ConsoleProfile } elseif (Get-OptionalProp $defaultsCfg 'console_profile' $null) { [string]$defaultsCfg.console_profile } else { 'XSS' }
$effFrames = if ($Frames -gt 0) { $Frames } elseif (Get-OptionalProp $defaultsCfg 'frames' $null) { [int]$defaultsCfg.frames } else { 60 }
$effDispatches = if ($Dispatches -gt 0) { $Dispatches } elseif (Get-OptionalProp $defaultsCfg 'dispatches' $null) { [int]$defaultsCfg.dispatches } else { 4 }
$effMinPresents = if ($MinPresents -ge 0) { $MinPresents } elseif ($null -ne $validation.PSObject.Properties['min_presents']) { [int]$validation.min_presents } else { $effFrames }
$effSampleMs = if ($SampleMs -gt 0) { $SampleMs } elseif (Get-OptionalProp $defaultsCfg 'sample_ms' $null) { [int]$defaultsCfg.sample_ms } else { 250 }
$effTimeout = if ($TimeoutSeconds -gt 0) { $TimeoutSeconds } elseif (Get-OptionalProp $defaultsCfg 'timeout_seconds' $null) { [int]$defaultsCfg.timeout_seconds } else { 90 }

$allowedModes = @(Get-OptionalProp $cfg 'modes' @())
if ($allowedModes.Count -gt 0 -and $effMode -notin $allowedModes) {
    throw "Unsupported mode '$effMode'. Allowed: $($allowedModes -join ', ')"
}
$allowedProbes = @(Get-OptionalProp $cfg 'api_probes' @())
if ($allowedProbes.Count -gt 0 -and $effApiProbe -notin $allowedProbes) {
    throw "Unsupported api_probe '$effApiProbe'. Allowed: $($allowedProbes -join ', ')"
}
if ($manifestKind -eq 'active_demo' -and $StreamingHook -and $effMode -in @('standard', 'uma-tex-linear', 'uma-tex-tiled')) {
    throw '-StreamingHook requires a UMA buffer mode (uma-buffer, uma-linear, or uma-tiled)'
}

$effRuntimeBin = if ($RuntimeBin) { [System.IO.Path]::GetFullPath($RuntimeBin) } else { Resolve-ManifestPath (Get-OptionalProp $runtimeCfg 'default_runtime_bin') $manifestDir }
$effTranscoder = if ($Transcoder) { [System.IO.Path]::GetFullPath($Transcoder) } elseif ($env:PC_COMPAT_SHADER_TRANSCODER) { [System.IO.Path]::GetFullPath($env:PC_COMPAT_SHADER_TRANSCODER) } else { Resolve-ManifestPath (Get-OptionalProp $runtimeCfg 'default_transcoder') $manifestDir }
$effOutRoot = if ($OutRoot) { [System.IO.Path]::GetFullPath($OutRoot) } elseif (Get-OptionalProp $defaultsCfg 'out_root') { Resolve-ManifestPath $defaultsCfg.out_root $manifestDir } else { Join-Path $manifestDir 'results' }

# Passive / mapped title automated playtest dispatch.
if ($manifestKind -in @('passive_title', 'mapped_title')) {
    if (-not $passiveCfg -and -not $mappedCfg) {
        throw "$manifestKind manifest requires a 'passive' or 'mapped' configuration."
    }
    $runStamp = if ($Tag) { "verify_$Tag" } else { (Get-Date).ToUniversalTime().ToString('yyyyMMdd-HHmmss-fff') + '-passive' }
    $passiveRunDir = Join-Path $effOutRoot $runStamp

    $playtestScript = Join-Path $fwRoot 'passive/playtest.py'
    $playtestArgs = @($playtestScript, '--manifest', $manifestPath, '--out-dir', $passiveRunDir)
    if ($Tag) { $playtestArgs += @('--tag', $Tag) }
    if ($Duration -gt 0) { $playtestArgs += @('--duration', [string]$Duration) }
    if ($ConsoleProfile) { $playtestArgs += @('--console-profile', $ConsoleProfile) }
    if ($UpscalerMode) { $playtestArgs += @('--upscaler-mode', $UpscalerMode) }
    if ($Preset) { $playtestArgs += @('--preset', $Preset) }
    if ($NativeHost) { $playtestArgs += '--native-host' }
    if ($DebugLayer) { $playtestArgs += '--debug-layer' }
    if ($PhaseProfile) { $playtestArgs += '--phase-profile' }
    if ($WaitComputePrewarm) { $playtestArgs += '--wait-compute-prewarm' }
    Write-Host "PASSIVE_RESULT_DIR=$passiveRunDir"
    if ($DryRun) {
        & python @playtestArgs --no-launch --no-write
        exit $LASTEXITCODE
    }

    # Apply manifest default & env_map environment bindings for child commands.
    foreach ($envGroup in @((Get-OptionalProp $defaultsCfg 'env' $null), (Get-OptionalProp $passiveCfg 'env' $null))) {
        if ($envGroup) {
            foreach ($entry in $envGroup.PSObject.Properties) {
                Set-Item -Path ("Env:" + $entry.Name) -Value ([string]$entry.Value)
            }
        }
    }
    $passiveValues = @{
        profile               = $Profile
        hook_log              = Join-Path $passiveRunDir 'hook.txt'
        mode                  = $effMode
        api_probe             = $effApiProbe
        console               = $effConsole
        present               = if ($Present) { '1' } else { '0' }
        frames                = [string]$effFrames
        dispatches            = [string]$effDispatches
        min_presents          = [string]$effMinPresents
        sample_ms             = [string]$effSampleMs
        timeout_seconds       = [string]$effTimeout
        uma_initial_common    = if ($UmaInitialCommon) { '1' } else { '0' }
        reflection_disabled   = if ($NoReflection) { '1' } else { '0' }
        reflection_enabled    = if ($NoReflection) { '0' } else { '1' }
        streaming             = if ($StreamingHook) { '1' } else { '0' }
        display_probe         = if ($DisplayProbe) { '1' } else { '0' }
        trace                 = if ($Trace) { '1' } else { '0' }
        debug                 = if ($DebugLayer) { '1' } else { '0' }
        memory_audit_disabled = if ($NoMemoryAudit) { '1' } else { '0' }
        capture_every         = [string]$CaptureEvery
    }
    $passiveMappedEnv = Resolve-TargetEnvironment -EnvMap (Get-OptionalProp $cfg 'env_map') -Values $passiveValues
    foreach ($entry in $passiveMappedEnv.GetEnumerator()) {
        Set-Item -Path ("Env:" + $entry.Key) -Value ([string]$entry.Value)
    }

    & python @playtestArgs
    exit $LASTEXITCODE
}

# Preview active runs before any build, translation or staging commands.
if ($DryRun) {
    [ordered]@{
        action = $Action
        profile = $Profile
        mode = $effMode
        api_probe = $effApiProbe
        frames = $effFrames
        dispatches = $effDispatches
        out_root = $effOutRoot
        build = [bool]$Build
        translate = [bool]$Translate
    } | ConvertTo-Json
    exit 0
}

$effD3D12Dll = if ($D3D12Dll) { [System.IO.Path]::GetFullPath($D3D12Dll) } else { $null }

# Optional target build and material generation (explicit command arrays, no shell strings).
function Invoke-CommandArray([string[]]$CmdArray, [string]$WorkDir) {
    if (!$CmdArray -or $CmdArray.Count -eq 0) { return }
    $exe = $CmdArray[0]
    $args = if ($CmdArray.Count -gt 1) { @($CmdArray[1..($CmdArray.Count - 1)]) } else { @() }
    Push-Location $WorkDir
    try {
        & $exe @args
        if ($LASTEXITCODE -ne 0) {
            throw "Command failed ($LASTEXITCODE): $($CmdArray -join ' ')"
        }
    } finally {
        Pop-Location
    }
}

$buildCfg = Get-OptionalProp $cfg 'build' $null
if ($Build -and (Get-OptionalProp $buildCfg 'command' $null)) {
    Invoke-CommandArray -CmdArray @($buildCfg.command) -WorkDir $manifestDir
}
if (Get-OptionalProp $buildCfg 'materials_command' $null) {
    Invoke-CommandArray -CmdArray @($buildCfg.materials_command) -WorkDir $manifestDir
}

$shadersCfg = Get-OptionalProp $cfg 'shaders' $null
$packDir = Resolve-ManifestPath (Get-OptionalProp $shadersCfg 'pack_dir') $manifestDir
$packName = Get-OptionalProp $shadersCfg 'pack_name' $null
$packPath = if ($packDir -and $packName) { Join-Path $packDir $packName } else { $null }
if ($Translate -and $packDir -and (Get-OptionalProp $shadersCfg 'inputs' $null)) {
    if ([string]::IsNullOrWhiteSpace($effTranscoder)) {
        throw '-Translate requires -Transcoder <path>, PC_COMPAT_SHADER_TRANSCODER, or runtime.default_transcoder in manifest.'
    }
    $shaderInputs = @($shadersCfg.inputs | ForEach-Object { Resolve-ManifestPath $_ $manifestDir })
    $maxWave = if (Get-OptionalProp $shadersCfg 'max_wave' $null) { [int]$shadersCfg.max_wave } else { 32 }
    $jobs = if (Get-OptionalProp $shadersCfg 'jobs' $null) { [int]$shadersCfg.jobs } else { 3 }
    Invoke-ShaderTranslation -TranscoderPath $effTranscoder -PackDir $packDir -PackName $packName -ShaderInputs $shaderInputs -MaxWave $maxWave -Jobs $jobs
}
if (!$SkipHost -and $packPath -and !(Test-Path -LiteralPath $packPath)) {
    throw "Missing PCSH pack '$packPath'; pass -Translate to build it"
}

# Map framework performance/diagnostic profile to runtime environment switches.
$profileSwitches = switch ($Profile) {
    'Release'     { @{ phase_profile = '0'; shader_audit = '0'; xmem_audit = '0'; trace = '0'; debug = '0' } }
    'Performance' { @{ phase_profile = '1'; shader_audit = '0'; xmem_audit = '0'; trace = '0'; debug = '0' } }
    'Diagnostic'  { @{ phase_profile = '1'; shader_audit = '1'; xmem_audit = '1'; trace = '0'; debug = '0' } }
    'Debug'       { @{ phase_profile = '1'; shader_audit = '1'; xmem_audit = '1'; trace = '0'; debug = '1' } }
}
if ($Trace) { $profileSwitches.trace = '1' }
if ($DebugLayer) { $profileSwitches.debug = '1' }
if ($NoMemoryAudit) { $profileSwitches.xmem_audit = '0' }

$validatorPy = Join-Path $fwRoot 'validators/validate_run.py'
$comparePy = Join-Path $fwRoot 'validators/compare_bmp.py'
$reportPy = Join-Path $fwRoot 'reports/report.py'

$execCfg = Get-OptionalProp $cfg 'executables' $null
$pcExe = Resolve-ManifestPath (Get-OptionalProp $execCfg 'pc') $manifestDir
$xboxExeSrc = Resolve-ManifestPath (Get-OptionalProp $execCfg 'xbox') $manifestDir
$hookDllSrc = Resolve-ManifestPath (Get-OptionalProp $execCfg 'hook_dll') $manifestDir
$computeShaderPath = Resolve-ManifestPath (Get-OptionalProp $shadersCfg 'compute_shader') $manifestDir
$materialsDir = Resolve-ManifestPath (Get-OptionalProp $buildCfg 'materials_dir') $manifestDir

$runtimeGitRoot = if ($effD3D12Dll) { Split-Path -Parent $effD3D12Dll } else { $effRuntimeBin }
$gitMeta = [ordered]@{
    framework = Get-GitProvenance -Directory $fwRoot
    target    = Get-GitProvenance -Directory $manifestDir
    runtime   = Get-GitProvenance -Directory $runtimeGitRoot
}
$gpuMeta = Get-HostGpuInfo

function Invoke-SingleRun([int]$IterIndex) {
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmss-fff'
    $suffix = if ($Repeat -gt 1) { "-r$IterIndex" } else { '' }
    $runDir = Join-Path $effOutRoot ($stamp + $suffix)
    $cacheDir = Join-Path $runDir 'cache'
    $hostDir = Join-Path $runDir 'host'
    foreach ($d in @($runDir, $cacheDir, $hostDir, (Join-Path $runDir 'pc'), (Join-Path $runDir 'xbox-cold'), (Join-Path $runDir 'xbox-warm'), (Join-Path $runDir 'prewarm'), (Join-Path $runDir 'gfx-prewarm'))) {
        New-Item -ItemType Directory -Force -Path $d | Out-Null
    }

    $copiedRuntime = @()
    if (!$SkipHost) {
        foreach ($name in @(Get-OptionalProp $runtimeCfg 'required_files' @())) {
            $src = Join-Path $effRuntimeBin $name
            $dst = Join-Path $hostDir $name
            Copy-Item -LiteralPath $src -Destination $dst -Force
            $copiedRuntime += $dst
        }
        if ($effD3D12Dll) {
            $dstDll = Join-Path $hostDir 'd3d12_xs.dll'
            Copy-Item -LiteralPath $effD3D12Dll -Destination $dstDll -Force
        }
    }
    if ($materialsDir -and (Test-Path -LiteralPath $materialsDir)) {
        foreach ($destParent in @($hostDir, (Join-Path $runDir 'pc'))) {
            Copy-Item -LiteralPath $materialsDir -Destination $destParent -Recurse -Force
        }
    }

    $guestExe = if ($xboxExeSrc) { Join-Path $hostDir ([System.IO.Path]::GetFileName($xboxExeSrc)) } else { $null }
    $hookDll = if ($hookDllSrc) { Join-Path $hostDir ([System.IO.Path]::GetFileName($hookDllSrc)) } else { $null }
    $hostExe = Join-Path $hostDir 'boxpcxs-host.exe'
    if (!$SkipHost -and $xboxExeSrc) {
        Copy-Item -LiteralPath $xboxExeSrc -Destination $guestExe -Force
        if ($hookDllSrc -and (Test-Path -LiteralPath $hookDllSrc)) {
            Copy-Item -LiteralPath $hookDllSrc -Destination $hookDll -Force
        }
    }

    # Apply manifest default environment, then framework profile and scenario overrides.
    $envSnapshot = [ordered]@{}
    $defaultEnvObj = Get-OptionalProp $defaultsCfg 'env' $null
    if ($defaultEnvObj) {
        foreach ($prop in $defaultEnvObj.PSObject.Properties) {
            Set-Item -Path ("Env:" + $prop.Name) -Value ([string]$prop.Value)
            $envSnapshot[$prop.Name] = [string]$prop.Value
        }
    }
    $runtimeEnv = [ordered]@{
        PC_COMPAT_D3D12_TRANSLATED_SHADER_PACK = $packPath
        PC_COMPAT_D3D12_PSO_CACHE_DIR          = $cacheDir
        PC_COMPAT_D3D12_HOST_PREWARM_PSOLIB    = '1'
        PC_COMPAT_D3D12_PHASE_PROFILE          = if ($PhaseProfile) { '1' } else { $profileSwitches.phase_profile }
        PC_COMPAT_D3D12_SHADER_AUDIT           = $profileSwitches.shader_audit
        PC_COMPAT_TRACE                        = $profileSwitches.trace
        PC_COMPAT_D3D12_DEBUG                  = $profileSwitches.debug
        PC_COMPAT_CONSOLE_PROFILE              = $effConsole
        PC_COMPAT_UPSCALER_MODE                = 'Off'
        PC_COMPAT_FSR_XBOX_HOOK_GAME           = '0'
        PC_COMPAT_XMEM_AUDIT                   = $profileSwitches.xmem_audit
        PC_COMPAT_TITLE_HOOKS_DLL              = if ($hookDll) { $hookDll } else { '' }
    }
    $targetValues = @{
        profile               = $Profile
        mode                  = $effMode
        api_probe             = $effApiProbe
        console               = $effConsole
        sample_ms             = [string]$effSampleMs
        timeout_seconds       = [string]$effTimeout
        min_presents          = [string]$effMinPresents
        uma_initial_common    = if ($UmaInitialCommon) { '1' } else { '0' }
        reflection_disabled   = if ($NoReflection) { '1' } else { '0' }
        reflection_enabled    = if ($NoReflection) { '0' } else { '1' }
        streaming             = if ($StreamingHook) { '1' } else { '0' }
        display_probe         = if ($DisplayProbe) { '1' } else { '0' }
        trace                 = if ($Trace) { '1' } else { '0' }
        debug                 = if ($DebugLayer) { '1' } else { '0' }
        memory_audit_disabled = if ($NoMemoryAudit) { '1' } else { '0' }
        present               = if ($Present -or $Action -eq 'play') { '1' } else { '0' }
        capture_every         = [string]$CaptureEvery
        frames                = [string]$effFrames
        dispatches            = [string]$effDispatches
    }
    $mappedTargetEnv = Resolve-TargetEnvironment -EnvMap (Get-OptionalProp $cfg 'env_map') -Values $targetValues
    foreach ($entry in $mappedTargetEnv.GetEnumerator()) {
        $runtimeEnv[$entry.Key] = [string]$entry.Value
    }
    foreach ($kv in $runtimeEnv.GetEnumerator()) {
        Set-Item -Path ("Env:" + $kv.Key) -Value ([string]$kv.Value)
        $envSnapshot[$kv.Key] = [string]$kv.Value
    }

    $scenarioLine = "profile=$Profile mode=$effMode api_probe=$effApiProbe uma_initial_common=$UmaInitialCommon present=$($Present -or $Action -eq 'play') frames=$effFrames dispatches=$effDispatches reflection_disabled=$NoReflection console=$effConsole streaming=$StreamingHook display_probe=$DisplayProbe trace=$($profileSwitches.trace -eq '1') debug=$($profileSwitches.debug -eq '1') sample_ms=$effSampleMs capture_every=$CaptureEvery memory_audit_disabled=$($profileSwitches.xmem_audit -eq '0')"
    Set-Content -Encoding ascii -LiteralPath (Join-Path $runDir 'scenario.txt') -Value $scenarioLine

    $meta = [ordered]@{
        schema_version = 1
        target_name    = $cfg.name
        manifest       = $manifestPath
        action         = $Action
        profile        = $Profile
        timestamp_utc  = (Get-Date).ToUniversalTime().ToString('o')
        git            = $gitMeta
        gpus           = $gpuMeta
        env            = $envSnapshot
    }
    $meta | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $runDir 'run-metadata.json') -Encoding utf8

    function Invoke-TargetStage([string]$StageName, [string]$ShortName, [string]$Exe, [string[]]$TargetArgs, [string]$WorkDir, [switch]$DirectTarget, [switch]$ArchiveFromHost) {
        $stageDir = Join-Path $runDir $StageName
        $env:PC_COMPAT_TELEMETRY_FILE = Join-Path $stageDir 'telemetry.txt'
        $hookLog = Join-Path $stageDir 'hook.txt'
        $hookEnv = Resolve-TargetEnvironment -EnvMap (Get-OptionalProp $cfg 'env_map') -Values @{ hook_log = $hookLog }
        foreach ($entry in $hookEnv.GetEnumerator()) {
            Set-Item -Path ("Env:" + $entry.Key) -Value ([string]$entry.Value)
            $envSnapshot[$entry.Key] = [string]$entry.Value
        }
        if ($ArchiveFromHost) {
            Get-ChildItem -LiteralPath $hostDir -Filter 'frame*.bmp' -File -ErrorAction SilentlyContinue | Remove-Item -Force
            $hostRes = Join-Path $hostDir 'result.json'
            if (Test-Path -LiteralPath $hostRes) { Remove-Item -LiteralPath $hostRes -Force }
        }
        $procParams = @{
            Name                  = $ShortName
            FilePath              = $Exe
            ArgumentList          = $TargetArgs
            WorkingDirectory      = $WorkDir
            OutputDirectory       = $stageDir
            SampleMs              = $effSampleMs
            TimeoutSeconds        = $effTimeout
            DirectProcessIsTarget = $DirectTarget.IsPresent
        }
        $procRec = Invoke-RecordedProcess @procParams
        if ($ArchiveFromHost) {
            Get-ChildItem -LiteralPath $hostDir -Filter 'frame*.bmp' -File -ErrorAction SilentlyContinue | Copy-Item -Destination $stageDir -Force
            $hostRes = Join-Path $hostDir 'result.json'
            if (Test-Path -LiteralPath $hostRes) { Copy-Item -LiteralPath $hostRes -Destination (Join-Path $stageDir 'result.json') -Force }
        }

        $stdoutFile = Join-Path $stageDir "$ShortName.stdout.txt"
        $stderrFile = Join-Path $stageDir "$ShortName.stderr.txt"
        Write-Host "$ShortName exit=$($procRec.exit_code)"
        if (Test-Path -LiteralPath $stdoutFile) {
            Get-Content -LiteralPath $stdoutFile | Select-Object -First 2 | Write-Host
            Get-Content -LiteralPath $stdoutFile | Select-String '^RESULT|^HOST_|^PRESENT_CHECK|^RESOURCE_MODE' | Write-Host
        }
        if (Test-Path -LiteralPath $stderrFile) {
            Get-Content -LiteralPath $stderrFile | Select-Object -First 12 | Write-Host
        }
        if ($ArchiveFromHost -and (Test-Path -LiteralPath $hookLog)) {
            Get-Content -LiteralPath $hookLog | Write-Host
        }

        $valArgs = @(
            $validatorPy,
            '--stage-dir', $stageDir,
            '--stage-name', $StageName,
            '--exit-code', [string]$procRec.exit_code,
            '--expected-frames', [string]$effFrames
        )
        $expectedScenario = if (Get-OptionalProp $validation 'expected_scenario' $null) { [string]$validation.expected_scenario } elseif (Get-OptionalProp $validation 'expected_checks' $null) { $effMode } else { $null }
        $expectedDispatchCount = if ($null -ne $validation.PSObject.Properties['expected_dispatches']) { [int]$validation.expected_dispatches } elseif (Get-OptionalProp $validation 'expected_checks' $null) { $effDispatches } else { $null }
        if ($expectedScenario) { $valArgs += @('--expected-scenario', $expectedScenario) }
        if ($null -ne $expectedDispatchCount) { $valArgs += @('--expected-dispatches', [string]$expectedDispatchCount) }
        if (Get-OptionalProp $validation 'expected_checks' $null) {
            $valArgs += @('--expected-checks-json', ($validation.expected_checks | ConvertTo-Json -Compress))
        }
        if ($Present -or $Action -eq 'play' -or (Get-OptionalProp $validation 'require_present' $false)) {
            $valArgs += '--require-present'
            $valArgs += @('--min-presents', [string]$effMinPresents)
        }
        if ((Get-OptionalProp $validation 'require_frame_bmp' $true) -eq $false) { $valArgs += '--no-require-frame-bmp' }
        if ($ArchiveFromHost) {
            $valArgs += @('--hook-log', $hookLog)
            foreach ($pat in @(Get-OptionalProp $validation 'required_hook_patterns' @())) {
                $valArgs += @('--hook-pattern', [string]$pat)
            }
            if ($DisplayProbe -and (Get-OptionalProp $validation 'display_hook_pattern' $null)) {
                $valArgs += @('--display-probe', '--display-hook-pattern', [string]$validation.display_hook_pattern)
            }
            if ($StreamingHook -and (Get-OptionalProp $validation 'streaming_hook_pattern' $null)) {
                $valArgs += @('--streaming-hook', '--streaming-hook-pattern', [string]$validation.streaming_hook_pattern)
            }
        }
        & python @valArgs | ForEach-Object { Write-Host $_ }
        return $LASTEXITCODE
    }

    Write-Host "RESULT_DIR=$runDir"

    # Quick single-stage run for active_demo -Action launch / play.
    if ($Action -eq 'launch' -or $Action -eq 'play') {
        if ($SkipHost) {
            $pcExit = Invoke-TargetStage -StageName 'pc' -ShortName 'pc' -Exe $pcExe -TargetArgs @([string]$effFrames, [string]$effDispatches) -WorkDir (Join-Path $runDir 'pc') -DirectTarget
            return [ordered]@{ run_dir = $runDir; exit_code = $pcExit }
        }
        $guestArgs = @('play-exe', ('"' + $guestExe + '"'))
        $hostExit = Invoke-TargetStage -StageName 'xbox-cold' -ShortName 'run' -Exe $hostExe -TargetArgs $guestArgs -WorkDir (Join-Path $runDir 'xbox-cold') -ArchiveFromHost
        return [ordered]@{ run_dir = $runDir; exit_code = $hostExit }
    }

    $pcExit = 0
    if (!$SkipPc -and $pcExe -and (Test-Path -LiteralPath $pcExe)) {
        $pcExit = Invoke-TargetStage -StageName 'pc' -ShortName 'pc' -Exe $pcExe -TargetArgs @([string]$effFrames, [string]$effDispatches) -WorkDir (Join-Path $runDir 'pc') -DirectTarget
    }

    $coldExit = 0
    $warmPreExit = 0
    $gfxPreExit = 0
    $hotExit = 0
    $cmpExit = 0
    if (!$SkipHost) {
        $guestArgs = @('play-exe', ('"' + $guestExe + '"'))
        $coldExit = Invoke-TargetStage -StageName 'xbox-cold' -ShortName 'cold' -Exe $hostExe -TargetArgs $guestArgs -WorkDir (Join-Path $runDir 'xbox-cold') -ArchiveFromHost
        $preRes = Invoke-PsoPrewarmPipeline -HostExe $hostExe -PackPath $packPath -CacheDir $cacheDir -RunDir $runDir -ComputeShaderPath $computeShaderPath -SampleMs $effSampleMs -TimeoutSeconds $effTimeout
        $warmPreExit = $preRes.compute_exit
        $gfxPreExit = $preRes.graphics_exit
        $hotExit = Invoke-TargetStage -StageName 'xbox-warm' -ShortName 'warm' -Exe $hostExe -TargetArgs $guestArgs -WorkDir (Join-Path $runDir 'xbox-warm') -ArchiveFromHost

        $hashPaths = @(@($copiedRuntime) + @($hookDll, $guestExe, $pcExe, $packPath, $effTranscoder) | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
        [void](Write-BinaryHashManifest -Paths $hashPaths -OutDir $runDir)
        Write-Host "BENCHMARK pc=$pcExit xbox_cold=$coldExit compute_prewarm=$warmPreExit graphics_prewarm=$gfxPreExit xbox_warm=$hotExit"

        $needBmpDirs = if ($SkipPc) { @('xbox-cold', 'xbox-warm') } else { @('pc', 'xbox-cold', 'xbox-warm') }
        $missingBmp = @($needBmpDirs | Where-Object { !(Test-Path -LiteralPath (Join-Path $runDir "$_/frame.bmp")) })
        if ($missingBmp.Count -gt 0) {
            $cmpExit = 1
        } else {
            & python $comparePy $runDir
            $cmpExit = $LASTEXITCODE
        }
    }

    $repArgs = @($reportPy, $runDir)
    if ($Baseline) {
        $repArgs += @('--baseline', [System.IO.Path]::GetFullPath($Baseline))
    }
    & python @repArgs
    $repExit = $LASTEXITCODE

    $failed = ($pcExit -ne 0) -or ($coldExit -ne 0) -or ($warmPreExit -ne 0) -or ($gfxPreExit -ne 0) -or ($hotExit -ne 0) -or ($cmpExit -ne 0) -or ($repExit -ne 0)
    return [ordered]@{ run_dir = $runDir; exit_code = if ($failed) { 1 } else { 0 } }
}

$completedDirs = @()
$overallExit = 0
for ($iter = 1; $iter -le $Repeat; ++$iter) {
    $r = Invoke-SingleRun -IterIndex $iter
    $completedDirs += $r.run_dir
    if ($r.exit_code -ne 0) {
        $overallExit = 1
    }
}
if ($Repeat -gt 1) {
    $summaryArgs = @($reportPy, '--summarize-repeats') + $completedDirs + @('--out', $effOutRoot)
    & python @summaryArgs
}
exit $overallExit
