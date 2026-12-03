#Requires -Version 7.0
# External shader transcoder and Compute/Graphics PSO prewarm helpers.

function Invoke-ShaderTranslation {
    param(
        [Parameter(Mandatory)][string]$TranscoderPath,
        [Parameter(Mandatory)][string]$PackDir,
        [Parameter(Mandatory)][string]$PackName,
        [Parameter(Mandatory)][string[]]$ShaderInputs,
        [int]$MaxWave = 32,
        [int]$Jobs = 3
    )
    if (!(Test-Path -LiteralPath $TranscoderPath)) {
        throw "Missing shader transcoder: $TranscoderPath"
    }
    New-Item -ItemType Directory -Force -Path $PackDir | Out-Null
    $args = @(
        '--out', $PackDir,
        '--pack-name', $PackName,
        '--validate',
        '--max-wave', [string]$MaxWave,
        '--jobs', [string]$Jobs
    ) + $ShaderInputs
    & $TranscoderPath @args
    if ($LASTEXITCODE -ne 0) {
        throw "Shader translation failed with exit code $LASTEXITCODE"
    }
}

function Invoke-PsoPrewarmPipeline {
    param(
        [Parameter(Mandatory)][string]$HostExe,
        [Parameter(Mandatory)][string]$PackPath,
        [Parameter(Mandatory)][string]$CacheDir,
        [Parameter(Mandatory)][string]$RunDir,
        [Parameter(Mandatory)][string]$ComputeShaderPath,
        [int]$SampleMs = 250,
        [int]$TimeoutSeconds = 90
    )
    $computeManifest = Join-Path $RunDir 'compute.txt'
    $csHash = (Get-FileHash -LiteralPath $ComputeShaderPath -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -Encoding ascii -LiteralPath $computeManifest -Value $csHash

    $prewarmDir = Join-Path $RunDir 'prewarm'
    $env:PC_COMPAT_TELEMETRY_FILE = Join-Path $prewarmDir 'telemetry.txt'
    $warmParams = @{
        Name             = 'prewarm'
        FilePath         = $HostExe
        ArgumentList     = @('warm', ('"' + $PackPath + '"'), ('"' + $computeManifest + '"'))
        WorkingDirectory = $prewarmDir
        OutputDirectory  = $prewarmDir
        SampleMs         = $SampleMs
        TimeoutSeconds   = $TimeoutSeconds
    }
    $warmRec = Invoke-RecordedProcess @warmParams
    Set-Content -Encoding ascii -LiteralPath (Join-Path $prewarmDir 'verdict.txt') -Value $warmRec.exit_code
    Write-Host "prewarm exit=$($warmRec.exit_code)"
    if (Test-Path -LiteralPath "$computeManifest.result") {
        Get-Content -LiteralPath "$computeManifest.result" | Write-Host
    }

    $gfxManifest = Join-Path $RunDir 'graphics.txt'
    $gfxDir = Join-Path $RunDir 'gfx-prewarm'
    $warmGfxRoot = Join-Path $CacheDir 'warm_graphics_v1'
    $warmGfxScanDir = $warmGfxRoot
    $packLeaf = Split-Path -Leaf $PackPath
    if ($packLeaf) {
        $activePtr = Join-Path $warmGfxRoot ($packLeaf + '.active')
        if (Test-Path -LiteralPath $activePtr -PathType Leaf) {
            $subdir = (Get-Content -LiteralPath $activePtr -TotalCount 1 -ErrorAction SilentlyContinue).Trim()
            if ($subdir) {
                $candidate = Join-Path $warmGfxRoot $subdir
                if (Test-Path -LiteralPath $candidate -PathType Container) {
                    $warmGfxScanDir = $candidate
                }
            }
        }
    }
    if ($warmGfxScanDir -eq $warmGfxRoot -and (Test-Path -LiteralPath $warmGfxRoot -PathType Container)) {
        $rootGprs = @(Get-ChildItem -LiteralPath $warmGfxRoot -Filter '*.gpr' -File -ErrorAction SilentlyContinue)
        if ($rootGprs.Count -eq 0) {
            $latestPackDir = Get-ChildItem -LiteralPath $warmGfxRoot -Directory -Filter 'pack_*' -ErrorAction SilentlyContinue | Sort-Object LastWriteTimeUtc -Descending | Select-Object -First 1
            if ($latestPackDir) { $warmGfxScanDir = $latestPackDir.FullName }
        }
    }
    $gfxTargets = @(Get-ChildItem -LiteralPath $warmGfxScanDir -Filter '*.gpr' -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty BaseName | Sort-Object -Unique)
    $gfxExit = 125
    if ($gfxTargets.Count -gt 0) {
        Set-Content -Encoding ascii -LiteralPath $gfxManifest -Value $gfxTargets
        $env:PC_COMPAT_TELEMETRY_FILE = Join-Path $gfxDir 'telemetry.txt'
        $gfxParams = @{
            Name             = 'gfx-prewarm'
            FilePath         = $HostExe
            ArgumentList     = @('warm-gfx', ('"' + $PackPath + '"'), ('"' + $gfxManifest + '"'))
            WorkingDirectory = $gfxDir
            OutputDirectory  = $gfxDir
            SampleMs         = $SampleMs
            TimeoutSeconds   = $TimeoutSeconds
        }
        $gfxRec = Invoke-RecordedProcess @gfxParams
        $gfxExit = $gfxRec.exit_code
        Set-Content -Encoding ascii -LiteralPath (Join-Path $gfxDir 'verdict.txt') -Value $gfxExit
        Write-Host "gfx-prewarm exit=$gfxExit"
        if (Test-Path -LiteralPath "$gfxManifest.result") {
            Get-Content -LiteralPath "$gfxManifest.result" | Write-Host
        }
    } else {
        Write-Host 'Graphics prewarm unavailable: no observed replay records'
    }

    return [ordered]@{
        compute_exit  = $warmRec.exit_code
        graphics_exit = $gfxExit
    }
}
