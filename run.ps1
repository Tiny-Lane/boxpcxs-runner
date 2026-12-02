#Requires -Version 7.0
# Unified BoxPCXS test runner: reads a versioned manifest, isolates runtime artifacts,
# runs PC/Xbox/prewarm stages, validates structured GPU checks and BMPs, and writes reports.
param(
    [Parameter(Mandatory)][string]$Manifest,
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
    [switch]$Trace,
    [switch]$DebugLayer,
    [switch]$NoMemoryAudit,
    [ValidateSet('XSS', 'XSX', 'Auto')][string]$ConsoleProfile,
    [ValidateRange(50, 5000)][int]$SampleMs = 0,
    [ValidateRange(0, 4096)][int]$CaptureEvery = 0,
    [ValidateRange(1, 600)][int]$TimeoutSeconds = 0,
    [ValidateRange(0, 4096)][int]$Frames = 0,
    [ValidateRange(0, 1000)][int]$Dispatches = 0,
    [ValidateRange(1, 20)][int]$Repeat = 1,
    [string]$Baseline,
    [string]$RuntimeBin,
    [string]$D3D12Dll,
    [string]$Transcoder,
    [string]$OutRoot
)
$ErrorActionPreference = 'Stop'

$fwRoot = $PSScriptRoot
. (Join-Path $fwRoot 'runner/process.ps1')
. (Join-Path $fwRoot 'collectors/telemetry.ps1')
. (Join-Path $fwRoot 'pipeline/prewarm.ps1')

$manifestPath = (Resolve-Path -LiteralPath $Manifest).Path
$manifestDir = Split-Path -Parent $manifestPath
$cfg = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json -Depth 12
if ($cfg.schema_version -ne 1) {
    throw "Unsupported manifest schema_version: $($cfg.schema_version)"
}

function Resolve-ManifestPath([string]$RelOrAbs) {
    if (!$RelOrAbs) { return $null }
    if ([System.IO.Path]::IsPathRooted($RelOrAbs)) { return $RelOrAbs }
    return [System.IO.Path]::GetFullPath((Join-Path $manifestDir $RelOrAbs))
}

# Resolve effective parameters from CLI overrides or manifest defaults.
$effMode = if ($Mode) { $Mode } elseif ($cfg.defaults.mode) { [string]$cfg.defaults.mode } else { 'uma-tiled' }
$effApiProbe = if ($ApiProbe) { $ApiProbe } elseif ($cfg.defaults.api_probe) { [string]$cfg.defaults.api_probe } else { 'none' }
$effConsole = if ($ConsoleProfile) { $ConsoleProfile } elseif ($cfg.defaults.console_profile) { [string]$cfg.defaults.console_profile } else { 'XSS' }
$effFrames = if ($Frames -gt 0) { $Frames } elseif ($cfg.defaults.frames) { [int]$cfg.defaults.frames } else { 60 }
$effDispatches = if ($Dispatches -gt 0) { $Dispatches } elseif ($cfg.defaults.dispatches) { [int]$cfg.defaults.dispatches } else { 4 }
$effSampleMs = if ($SampleMs -gt 0) { $SampleMs } elseif ($cfg.defaults.sample_ms) { [int]$cfg.defaults.sample_ms } else { 250 }
$effTimeout = if ($TimeoutSeconds -gt 0) { $TimeoutSeconds } elseif ($cfg.defaults.timeout_seconds) { [int]$cfg.defaults.timeout_seconds } else { 90 }

if ($cfg.modes -and @($cfg.modes).Count -gt 0 -and $effMode -notin @($cfg.modes)) {
    throw "Unsupported mode '$effMode'. Allowed: $(@($cfg.modes) -join ', ')"
}
if ($cfg.api_probes -and @($cfg.api_probes).Count -gt 0 -and $effApiProbe -notin @($cfg.api_probes)) {
    throw "Unsupported api_probe '$effApiProbe'. Allowed: $(@($cfg.api_probes) -join ', ')"
}
if ($StreamingHook -and $effMode -in @('standard', 'uma-tex-linear', 'uma-tex-tiled')) {
    throw '-StreamingHook requires a UMA buffer mode (uma-buffer, uma-linear, or uma-tiled)'
}

$effRuntimeBin = if ($RuntimeBin) { [System.IO.Path]::GetFullPath($RuntimeBin) } else { Resolve-ManifestPath $cfg.runtime.default_runtime_bin }
$effTranscoder = if ($Transcoder) { [System.IO.Path]::GetFullPath($Transcoder) } else { Resolve-ManifestPath $cfg.runtime.default_transcoder }
$effOutRoot = if ($OutRoot) { [System.IO.Path]::GetFullPath($OutRoot) } elseif ($cfg.defaults.out_root) { Resolve-ManifestPath $cfg.defaults.out_root } else { Join-Path $manifestDir 'results' }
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

if ($Build -and $cfg.build.command) {
    Invoke-CommandArray -CmdArray @($cfg.build.command) -WorkDir $manifestDir
}
if ($cfg.build.materials_command) {
    Invoke-CommandArray -CmdArray @($cfg.build.materials_command) -WorkDir $manifestDir
}

$packDir = Resolve-ManifestPath $cfg.shaders.pack_dir
$packPath = if ($packDir -and $cfg.shaders.pack_name) { Join-Path $packDir $cfg.shaders.pack_name } else { $null }
if ($Translate -and $packDir -and $cfg.shaders.inputs) {
    $shaderInputs = @($cfg.shaders.inputs | ForEach-Object { Resolve-ManifestPath $_ })
    $maxWave = if ($cfg.shaders.max_wave) { [int]$cfg.shaders.max_wave } else { 32 }
    $jobs = if ($cfg.shaders.jobs) { [int]$cfg.shaders.jobs } else { 3 }
    Invoke-ShaderTranslation -TranscoderPath $effTranscoder -PackDir $packDir -PackName $cfg.shaders.pack_name -ShaderInputs $shaderInputs -MaxWave $maxWave -Jobs $jobs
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

$pcExe = Resolve-ManifestPath $cfg.executables.pc
$xboxExeSrc = Resolve-ManifestPath $cfg.executables.xbox
$hookDllSrc = Resolve-ManifestPath $cfg.executables.hook_dll
$computeShaderPath = Resolve-ManifestPath $cfg.shaders.compute_shader
$materialsDir = Resolve-ManifestPath $cfg.build.materials_dir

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
        foreach ($name in @($cfg.runtime.required_files)) {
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

    $guestExe = Join-Path $hostDir ([System.IO.Path]::GetFileName($xboxExeSrc))
    $hookDll = if ($hookDllSrc) { Join-Path $hostDir ([System.IO.Path]::GetFileName($hookDllSrc)) } else { $null }
    $hostExe = Join-Path $hostDir 'boxpcxs-host.exe'
    if (!$SkipHost) {
        Copy-Item -LiteralPath $xboxExeSrc -Destination $guestExe -Force
        if ($hookDllSrc -and (Test-Path -LiteralPath $hookDllSrc)) {
            Copy-Item -LiteralPath $hookDllSrc -Destination $hookDll -Force
        }
    }

    # Apply manifest default environment, then framework profile and scenario overrides.
    $envSnapshot = [ordered]@{}
    if ($cfg.defaults.env) {
        foreach ($prop in $cfg.defaults.env.PSObject.Properties) {
            Set-Item -Path ("Env:" + $prop.Name) -Value ([string]$prop.Value)
            $envSnapshot[$prop.Name] = [string]$prop.Value
        }
    }
    $runtimeEnv = [ordered]@{
        PC_COMPAT_D3D12_TRANSLATED_SHADER_PACK = $packPath
        PC_COMPAT_D3D12_PSO_CACHE_DIR          = $cacheDir
        PC_COMPAT_D3D12_HOST_PREWARM_PSOLIB    = '1'
        PC_COMPAT_D3D12_PHASE_PROFILE          = $profileSwitches.phase_profile
        PC_COMPAT_D3D12_SHADER_AUDIT           = $profileSwitches.shader_audit
        PC_COMPAT_TRACE                        = $profileSwitches.trace
        PC_COMPAT_D3D12_DEBUG                  = $profileSwitches.debug
        PC_COMPAT_CONSOLE_PROFILE              = $effConsole
        PC_COMPAT_UPSCALER_MODE                = 'Off'
        PC_COMPAT_FSR_XBOX_HOOK_GAME           = '0'
        PC_COMPAT_XMEM_AUDIT                   = $profileSwitches.xmem_audit
        PC_COMPAT_TITLE_HOOKS_DLL              = if ($hookDll) { $hookDll } else { '' }
        XBOX_VOXEL_DEMO_MODE                   = $effMode
        XBOX_VOXEL_DEMO_API_PROBE              = $effApiProbe
        XBOX_VOXEL_DEMO_UMA_COMMON             = if ($UmaInitialCommon) { '1' } else { '0' }
        XBOX_VOXEL_DEMO_REFLECTIONS            = if ($NoReflection) { '0' } else { '1' }
        XBOX_VOXEL_DEMO_STREAMING              = if ($StreamingHook) { '1' } else { '0' }
        XBOX_VOXEL_DEMO_DISPLAY                = if ($DisplayProbe) { '1' } else { '0' }
        XBOX_VOXEL_DEMO_PRESENT                = if ($Present) { '1' } else { '0' }
        XBOX_VOXEL_DEMO_CAPTURE_EVERY          = [string]$CaptureEvery
        XBOX_VOXEL_DEMO_FRAMES                 = [string]$effFrames
        XBOX_VOXEL_DEMO_DISPATCHES             = [string]$effDispatches
    }
    foreach ($kv in $runtimeEnv.GetEnumerator()) {
        Set-Item -Path ("Env:" + $kv.Key) -Value ([string]$kv.Value)
        $envSnapshot[$kv.Key] = [string]$kv.Value
    }

    $scenarioLine = "profile=$Profile mode=$effMode api_probe=$effApiProbe uma_initial_common=$UmaInitialCommon present=$Present frames=$effFrames dispatches=$effDispatches reflection_disabled=$NoReflection console=$effConsole streaming=$StreamingHook display_probe=$DisplayProbe trace=$($profileSwitches.trace -eq '1') debug=$($profileSwitches.debug -eq '1') sample_ms=$effSampleMs capture_every=$CaptureEvery memory_audit_disabled=$($profileSwitches.xmem_audit -eq '0')"
    Set-Content -Encoding ascii -LiteralPath (Join-Path $runDir 'scenario.txt') -Value $scenarioLine

    $meta = [ordered]@{
        schema_version = 1
        target_name    = $cfg.name
        manifest       = $manifestPath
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
        $env:XBOX_VOXEL_DEMO_HOOK_LOG = $hookLog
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
        if ($cfg.validation.expected_checks) {
            $valArgs += @('--expected-scenario', [string]$effMode, '--expected-dispatches', [string]$effDispatches, '--expected-checks-json', ($cfg.validation.expected_checks | ConvertTo-Json -Compress))
        }
        if ($Present) { $valArgs += '--require-present' }
        if ($cfg.validation -and $cfg.validation.require_frame_bmp -eq $false) { $valArgs += '--no-require-frame-bmp' }
        if ($ArchiveFromHost) {
            $valArgs += @('--hook-log', $hookLog)
            foreach ($pat in @($cfg.validation.required_hook_patterns)) {
                $valArgs += @('--hook-pattern', [string]$pat)
            }
            if ($DisplayProbe -and $cfg.validation.display_hook_pattern) {
                $valArgs += @('--display-probe', '--display-hook-pattern', [string]$cfg.validation.display_hook_pattern)
            }
            if ($StreamingHook -and $cfg.validation.streaming_hook_pattern) {
                $valArgs += @('--streaming-hook', '--streaming-hook-pattern', [string]$cfg.validation.streaming_hook_pattern)
            }
        }
        & python @valArgs | ForEach-Object { Write-Host $_ }
        return $LASTEXITCODE
    }

    Write-Host "RESULT_DIR=$runDir"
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

        $hashPaths = @($copiedRuntime) + @($hookDll, $guestExe, $pcExe, $packPath, $effTranscoder)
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
