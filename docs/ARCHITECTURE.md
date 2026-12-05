# BoxPCXS Runner Architecture

`boxpcxs-runner` is the unified, target-agnostic execution, diagnostic, offline PSO precompilation, and automated verification engine for [boxpcxs](https://github.com/Tiny-Lane/boxpcxs).

## Repository Boundaries & Dependency Direction

Dependency direction is strictly one-way:

```text
Title Adapter Repo (manifest + title hooks + scenarios/caches)
    -> boxpcxs-runner (launch, monitor, precompile, collect, validate, report)
        -> boxpcxs (generic Xbox Series X|S -> PC native runtime DLLs + host)
```

| Repository | Scope |
| --- | --- |
| `boxpcxs` | Pure runtime compatibility layer (`d3d12_xs`, `xmem`, `xg_xs`, `xcrdapi`, `xgameruntime`, `gameinput`, audio, FSR shim, `boxpcxs-host.exe`) and internal unit/integration tests. Zero runner or title dependencies. |
| `boxpcxs-runner` | Generic CLI/scripts/tools (`run.ps1`, `mapped/launch_mapped.ps1`, `diag/launch_diag.exe`, `passive/`, `pipeline/precompile_shaders/`, `runner/`, `validators/`, `reports/`, `schemas/`). Zero title RVAs, assets, or hardcoded title env names. |
| Game / Benchmark Repo (e.g. `xbox-voxel-demo`) | Pure game/workload source code, shaders, asset generation, and optional structured `result.json` output. |
| Title Adapter Repo (e.g. `xbox-voxel-demo-runner`, `vicebox`) | Declarative `runner-manifest.json`, optional `BoxPcXsTitleHooksV1` DLL, title-specific INI/scenario schedules, optional GUI launcher invoking `boxpcxs-runner`, and local gitignored caches/results. |

## Target Kinds (`schemas/manifest.v1.json`)

1. **`active_demo`**: Dual-target (PC native + Xbox via `boxpcxs-host.exe`) workloads emitting structured `result.json` plus deterministic `frame.bmp`. Runner maps options to target environment variables exclusively through manifest `env_map`, executes optional shader translation (`-Transcoder` or `$env:PC_COMPAT_SHADER_TRANSCODER`), runs PC / Xbox cold / Compute & Graphics PSO prewarm / Xbox warm stages, compares pixels, and enforces every check in `validation.expected_checks`.
2. **`mapped_title`**: Read-only GDKX packaged titles staged onto a temporary `subst` drive by `mapped/launch_mapped.ps1`. Supports `-Action play`, `-Action launch`, `-Action test` (delegating to `passive/playtest.py`), `-Action precompile`, `-Action analyze`, named presets, `-NativeHost`, and `-DryRun`.
3. **`passive_title`**: Custom launch commands or scripts orchestrated by `passive/playtest.py` and `passive/telemetry_analysis.py` without requiring any in-game test IPC.

## Verification & Isolation Invariants

- **Read-only previews**: `-DryRun` resolves the launch, active run, or precompile plan before starting work. Passive previews skip staging and report writes.
- **Isolated runs**: Active benchmarks copy required runtime binaries into a fresh per-run directory and record SHA-256 hashes, Git revision/dirty state, console profile, and runtime switches; they never overwrite `boxpcxs/bin`.
- **No false passes**: Non-zero exit codes, timeouts, missing `result.json`, mismatched scenario/dispatch/present counts, or any non-zero GPU check fail the run. Pixel comparison supplements exact GPU readback validation and never replaces it.
- **Clean separation of profiles**: `Release` and `Performance` disable heavy audit rings, trace dumps, and D3D12 debug layers; `Diagnostic` and `Debug` opt into them explicitly so diagnostic overhead never contaminates performance baselines.
- **Read-only title preservation**: `mapped/launch_mapped.ps1` symlinks immutable game archives onto a temporary drive letter, keeps caches/logs in an isolated staging/work directory, and cleans up the drive mapping on exit.

## Onboarding a New Title

1. Create a title adapter repository containing `runner-manifest.json` conforming to `schemas/manifest.v1.json`.
2. Add an optional `title_hooks/` DLL exporting `BoxPcXsGetTitleHooksV1` (`boxpcxs/common/title_hooks_abi.h`) only when the title needs runtime hot-patches or diagnostic probes.
3. Run `pwsh -NoProfile -File ../boxpcxs-runner/run.ps1 -Manifest ./runner-manifest.json -Action test` (or `-Action launch` / `-Action play` / `-Action precompile`).
