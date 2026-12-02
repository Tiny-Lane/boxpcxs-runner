# BoxPCXS Test Framework

Standalone verification and performance benchmark layer for BoxPCXS targets (Xbox Voxel Demo and future title adapters).

**Dependency direction:** `boxpcxs-test -> target manifest / built artifacts -> boxpcxs`. BoxPCXS has zero dependency on this repository.

## Structure

- `run.ps1`: Single entry point reading a Manifest V1 JSON file and isolating each run directory.
- `runner/process.ps1`: Child process execution, real target PID discovery, memory sampling, timeout and process-tree cleanup.
- `collectors/telemetry.ps1`: Git provenance, host GPU/driver metadata, and binary SHA-256 manifests.
- `pipeline/prewarm.ps1`: External PCSH shader transcoder invocation and Compute/Graphics PSO replay prewarm.
- `validators/compare_bmp.py`: Zero-dependency 32-bit BMP pixel comparison.
- `validators/validate_run.py`: Structured `result.json` V1 validation, legacy stdout fallback, nested telemetry parsing, and baseline comparison.
- `reports/report.py`: Unified `report.json` / `report.md` and repeat-run aggregation.
- `schemas/`: Manifest V1 and Result V1 JSON schemas.
- `tests/test_framework.py`: Framework behavior regression tests.

## Profiles

| Profile | Phase Profile | Shader Audit | XMem Audit | Trace | D3D12 Debug | Intended use |
| --- | :---: | :---: | :---: | :---: | :---: | --- |
| `Release` | 0 | 0 | 0 | 0 | 0 | Pure frame-time / memory baseline |
| `Performance` | 1 | 0 | 0 | 0 | 0 | Performance A/B with lightweight phase telemetry |
| `Diagnostic` | 1 | 1 | 1 | 0 | 0 | Full correctness + hook/audit diagnostics |
| `Debug` | 1 | 1 | 1 | 0 | 1 | D3D12 Debug Layer validation |

## Usage

```powershell
# Run framework self-tests
python -m unittest discover -s tests -v

# Run Xbox Voxel Demo foreground pure-UMA texture test
pwsh -NoProfile -File run.ps1 -Manifest ..\gdkx-3d-demo\test-manifest.json -Profile Performance -Mode uma-tex-tiled -Present -Frames 120 -Dispatches 4

# Run performance benchmark against a previous baseline
pwsh -NoProfile -File run.ps1 -Manifest ..\gdkx-3d-demo\test-manifest.json -Profile Performance -Mode standard -Frames 2200 -Dispatches 32 -D3D12Dll ..\boxpcxs\d3d12_xs\build_ninja\d3d12_xs.dll -Baseline ..\gdkx-3d-demo\results\<prev>
```
