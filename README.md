# BoxPCXS Runner

Unified, target-agnostic runner, diagnostic launcher, shader PSO precompiler, and automated test framework for [BoxPCXS](https://github.com/Tiny-Lane/boxpcxs). Targets supply only a declarative `runner-manifest.json`, optional title hooks, and target-specific scenarios/caches.

## Architecture & Entry Points

- `run.ps1` -- single entry point supporting `-Action test | launch | play | precompile | analyze` across `active_demo`, `mapped_title`, and `passive_title` manifests.
- `mapped/launch_mapped.ps1` -- generic manifest-driven GDKX mapped-package runner (stages a read-only layout onto a temporary subst drive, applies compatibility DLLs, title hooks, shader pack / INI configuration, optional `-NativeHost`, `-Playable` profile, named presets, and `-DryRun`).

For manual performance runs, use `run.ps1 -Action play -TimeoutSeconds 0 -NoDebugger -NoDebugLayer -NoTrace -TelemetryPath <file>` with the title manifest. An explicit zero lets the process run until it exits. Omitting the timeout uses the configured default. The mapped runner waits for process exit before cleaning up the package.

Use `run.ps1 -PhaseProfile` or `passive/playtest.py --phase-profile` for a separate diagnostic run with per-stage D3D12 timing. The playtest report shows the instrumentation state observed in runtime telemetry. Keep phase timing off for baseline acceptance runs.

- `diag/build.ps1` incrementally builds `diag/build/launch_diag.exe` and its PDB using Ninja and the selected BoxPCXS headers. `-Clean` rebuilds the diagnostic outputs and `-BoxPcXsRoot` selects a checkout outside the standard sibling layout.
- `passive/playtest.py` -- automated playtest orchestrator with Win32 window discovery, PrintWindow capture, process-memory sampling, scheduled live input, and `--manifest` / `--analyze-only` support.
- `passive/telemetry_analysis.py` -- parses BoxPCXS telemetry timelines and produces structured reports (exec-list subphases, VRAM peak/steady, descriptor pool, UMA/material stats, indirect clamp batching, FSR Xbox counters, phase profile).
- `pipeline/precompile_shaders/Precompile-Shaders.ps1` runs Compute and captured Graphics prewarm through the deployed BoxPCXS host. Normal runs persist the PSO library with one writer. `-NativeHost` and `-Graphics` support isolated driver-cache workers. `-Adapter` and `-Warp` select the worker's D3D12 adapter, `-Inspect` reads cache hits without compiling, and `-Force` or `-ForceSave` publishes only after all requested PSOs and library stores succeed.
- `runner/`, `collectors/`, `validators/`, `reports/`, `schemas/` -- process isolation, manifest `env_map` binding, structured result & BMP pixel validation, Markdown/JSON reporting, and baseline comparison.

## Manifest Contract (`schemas/manifest.v1.json`)

- **`active_demo`**: declares `executables`, optional `build` & `shaders`, explicit `env_map` (mapping runner options to target environment variables), `modes`, `api_probes`, and `validation` (`expected_checks`, `min_presents`, hook patterns).
- **`mapped_title`**: declares `mapped` (`game_root`, `layout_glob`, `target_exe`, `archive_extensions`, `extra_entries`, `subst_drive`, `package_id`, `title_hooks_dll`, `config_ini`, `default_shader_pack`, `default_pso_cache_dir`, `default_bcpack_cache_dir`, `presets`) and optional `passive` playtest defaults (`scenario`, `window_title`, `window_class`, `duration_seconds`). Presets can pair a `shader_pack` with its `pso_cache_dir`.
- **`passive_title`**: declares custom `passive.launch_script` or `passive.launch_command` alongside optional scenario and telemetry metadata.

Use `mapped.default_bcpack_cache_dir` for a title-owned persistent BCPack
cache. Relative manifest paths resolve against the manifest directory. An
explicit absolute `PC_COMPAT_XCRDAPI_BCPACK_CACHE_DIR` in the caller's
environment takes precedence. Set `PC_COMPAT_XCRDAPI_BCPACK_CACHE=0` to
disable caching for a run. Passive playtests of mapped titles use the same
launcher and manifest.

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

# Build the diagnostic launcher and the runtime used for prewarm
pwsh -NoProfile -File diag/build.ps1
pwsh -NoProfile -File pipeline/precompile_shaders/Precompile-Shaders.ps1 -BuildOnly

# Run an active demo benchmark / validation suite
pwsh -NoProfile -File run.ps1 -Manifest ../xbox-voxel-demo-runner/runner-manifest.json -Mode uma-heavy-stress -Profile Performance

# Launch or play a mapped GDKX title from its runner-manifest.json
pwsh -NoProfile -File run.ps1 -Manifest path/to/runner-manifest.json -Action play
pwsh -NoProfile -File run.ps1 -Manifest path/to/runner-manifest.json -Action launch -NativeHost -TimeoutSeconds 150

# Run automated playtest or read-only telemetry analysis for a mapped/passive title
pwsh -NoProfile -File run.ps1 -Manifest path/to/runner-manifest.json -Action test -NativeHost -Duration 150
pwsh -NoProfile -File run.ps1 -Manifest path/to/runner-manifest.json -Action analyze -AnalyzeDir path/to/verify_dir

# Persist Compute and captured Graphics PSOs using the deployed runtime
pwsh -NoProfile -File run.ps1 -Manifest path/to/runner-manifest.json -Action precompile

# Warm the driver cache with observed Compute identities across four workers
& ./run.ps1 -Manifest path/to/runner-manifest.json -Action precompile -NativeHost -PrecompileArgs @('-KnownCompute', '-Processes', '4')
```

## Further Documentation

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) -- multi-repo boundaries, manifest contract, verification rules, and target onboarding
- [docs/VOXEL_DEMO_HISTORY.md](docs/VOXEL_DEMO_HISTORY.md) -- archived baseline progression for `xbox-voxel-demo`

## Companion Repositories

- [Tiny-Lane/boxpcxs](https://github.com/Tiny-Lane/boxpcxs) -- generic C++20 Xbox Series X|S (Scarlett / GDKX) to Windows x64 runtime compatibility layer
- [Tiny-Lane/xbox-voxel-demo](https://github.com/Tiny-Lane/xbox-voxel-demo) -- pure Windows/Xbox Scarlett deterministic 3D voxel workload and stress benchmark
- [Tiny-Lane/xbox-voxel-demo-runner](https://github.com/Tiny-Lane/xbox-voxel-demo-runner) -- declarative `runner-manifest.json` and cooperative `BoxPcXsTitleHooksV1` adapter for `xbox-voxel-demo`
- [Tiny-Lane/vicebox](https://github.com/Tiny-Lane/vicebox) -- Americas (`game_scarlett_master.exe` v1.0.2.1) runtime hooks (`BoxPcXsTitleHooksV1`), WPF launcher GUI, and title manifest
