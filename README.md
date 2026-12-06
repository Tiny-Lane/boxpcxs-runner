# BoxPCXS Runner

Unified, target-agnostic runner, diagnostic launcher, shader PSO precompiler, and automated test framework for [BoxPCXS](https://github.com/Tiny-Lane/boxpcxs). Targets supply only a declarative `runner-manifest.json`, optional title hooks, and target-specific scenarios/caches.

## Architecture & Entry Points

- `run.ps1` -- single entry point supporting `-Action test | launch | play | precompile | analyze` across `active_demo`, `mapped_title`, and `passive_title` manifests.
- `mapped/launch_mapped.ps1` -- generic manifest-driven GDKX mapped-package runner (stages a read-only layout onto a temporary subst drive, applies compatibility DLLs, title hooks, shader pack / INI configuration, optional `-NativeHost`, `-Playable` profile, named presets, and `-DryRun`).
- `diag/build.ps1` -- builds the generic exception/crash diagnostic launcher at `diag/build/launch_diag.exe` (consuming `page_audit_ring.h` from the sibling BoxPCXS tree).
- `passive/playtest.py` -- automated playtest orchestrator with Win32 window discovery, PrintWindow capture, process-memory sampling, scheduled live input, and `--manifest` / `--analyze-only` support.
- `diag/nsight_capture.py` -- optional native-host diagnostic for Nsight Graphics. Pass its path as `-DiagnosticRunner` to the mapped launcher with `-NativeHost -NoDebugger`; the passive runner can pass the same option and value as separate `--launch-arg` entries. The adapter uses Python with `psutil` and the local `ngfx-capture.exe`. Set `BOXPCXS_NSIGHT_CAPTURE_EXE` for another installation. Press F11 at the target view or set `BOXPCXS_NSIGHT_CAPTURE_COUNTDOWN_MS` for a timed one-frame capture. The capture file is placed beside the runner report. [Nsight capture and replay](https://docs.nvidia.com/nsight-graphics/UserGuide/graphics-capture-cli.html)
- `passive/telemetry_analysis.py` -- parses BoxPCXS telemetry timelines and produces structured reports (exec-list subphases, VRAM peak/steady, descriptor pool, UMA/material stats, indirect clamp batching, FSR Xbox counters, phase profile).
- `pipeline/precompile_shaders/Precompile-Shaders.ps1` -- offline D3D12 `PipelineLibrary` / driver-cache PSO prewarmer (`pipeline/precompile_shaders/build.ps1` builds `precompile_shaders.exe`).
- `runner/`, `collectors/`, `validators/`, `reports/`, `schemas/` -- process isolation, manifest `env_map` binding, structured result & BMP pixel validation, Markdown/JSON reporting, and baseline comparison.

## Manifest Contract (`schemas/manifest.v1.json`)

- **`active_demo`**: declares `executables`, optional `build` & `shaders`, explicit `env_map` (mapping runner options to target environment variables), `modes`, `api_probes`, and `validation` (`expected_checks`, `min_presents`, hook patterns).
- **`mapped_title`**: declares `mapped` (`game_root`, `layout_glob`, `target_exe`, `archive_extensions`, `extra_entries`, `subst_drive`, `package_id`, `title_hooks_dll`, `config_ini`, `default_shader_pack`, `default_pso_cache_dir`, `presets`) and optional `passive` playtest defaults (`scenario`, `window_title`, `window_class`, `duration_seconds`). Presets can pair a `shader_pack` with its `pso_cache_dir`.
- **`passive_title`**: declares custom `passive.launch_script` or `passive.launch_command` alongside optional scenario and telemetry metadata.

## Profiles

| Profile | Phase Profile | Shader Audit | XMem Audit | Trace | D3D12 Debug |
| --- | :---: | :---: | :---: | :---: | :---: |
| `Release` | 0 | 0 | 0 | 0 | 0 |
| `Performance` | 1 | 0 | 0 | 0 | 0 |
| `Diagnostic` | 1 | 1 | 1 | 0 | 0 |
| `Debug` | 1 | 1 | 1 | 0 | 1 |

Mapped titles can collect frame telemetry during ordinary play. Set
`PC_COMPAT_D3D12_PHASE_PROFILE=1` for CPU phase timings or
`PC_COMPAT_D3D12_DRED=1` to force Windows device-removal diagnostics.

## Usage

```powershell
# Run framework & prewarm regression tests
python -m unittest discover -s tests -v
python -m unittest discover -s pipeline/precompile_shaders -p "test_*.py" -v

# Build diagnostic launcher and offline PSO precompiler
pwsh -NoProfile -File diag/build.ps1
pwsh -NoProfile -File pipeline/precompile_shaders/build.ps1

# Run an active demo benchmark / validation suite
pwsh -NoProfile -File run.ps1 -Manifest ../xbox-voxel-demo-runner/runner-manifest.json -Mode uma-heavy-stress -Profile Performance

# Launch or play a mapped GDKX title from its runner-manifest.json
pwsh -NoProfile -File run.ps1 -Manifest path/to/runner-manifest.json -Action play
pwsh -NoProfile -File run.ps1 -Manifest path/to/runner-manifest.json -Action launch -NativeHost -TimeoutSeconds 150

# Run automated playtest or read-only telemetry analysis for a mapped/passive title
pwsh -NoProfile -File run.ps1 -Manifest path/to/runner-manifest.json -Action test -NativeHost -Duration 150
pwsh -NoProfile -File run.ps1 -Manifest path/to/runner-manifest.json -Action analyze -AnalyzeDir path/to/verify_dir

# Run offline PSO precompilation using manifest defaults
pwsh -NoProfile -File run.ps1 -Manifest path/to/runner-manifest.json -Action precompile -NativeHost -PrecompileArgs @('-KnownCompute', '-Processes', '4')
```

## Further Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) -- multi-repo boundaries, manifest contract, verification rules, and target onboarding
- [docs/VOXEL_DEMO_HISTORY.md](docs/VOXEL_DEMO_HISTORY.md) -- archived baseline progression for `xbox-voxel-demo`

## Companion Repositories

- [Tiny-Lane/boxpcxs](https://github.com/Tiny-Lane/boxpcxs) -- generic C++20 Xbox Series X|S (Scarlett / GDKX) to Windows x64 runtime compatibility layer
- [Tiny-Lane/xbox-voxel-demo](https://github.com/Tiny-Lane/xbox-voxel-demo) -- pure Windows/Xbox Scarlett deterministic 3D voxel workload and stress benchmark
- [Tiny-Lane/xbox-voxel-demo-runner](https://github.com/Tiny-Lane/xbox-voxel-demo-runner) -- declarative `runner-manifest.json` and cooperative `BoxPcXsTitleHooksV1` adapter for `xbox-voxel-demo`
- [Tiny-Lane/vicebox](https://github.com/Tiny-Lane/vicebox) -- Americas (`game_scarlett_master.exe` v1.0.2.1) runtime hooks (`BoxPcXsTitleHooksV1`), WPF launcher GUI, and isolated GPL-3.0 offline `PCSHPK01` shader transcoder
