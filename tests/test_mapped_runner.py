"""Regression tests for generic mapped_title launch & run.ps1 action dispatch."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


RUNNER_ROOT = Path(__file__).resolve().parent.parent
PWSH = shutil.which("pwsh") or "pwsh"


class MappedRunnerTests(unittest.TestCase):
    def _create_sample_mapped_workspace(self, tmp: Path) -> tuple[Path, Path, Path]:
        game_dir = tmp / "game"
        bin_dir = tmp / "boxpcxs_bin"
        cfg_dir = tmp / "title_runner"
        (cfg_dir / "cache").mkdir(parents=True)
        (cfg_dir / "cache" / "preset-pso").mkdir(parents=True)
        (cfg_dir / "config").mkdir(parents=True)
        (cfg_dir / "build").mkdir(parents=True)
        game_dir.mkdir(parents=True)
        bin_dir.mkdir(parents=True)

        default_pack = cfg_dir / "cache" / "default.pcshp"
        preset_pack = cfg_dir / "cache" / "preset.pcshp"
        default_pack.write_bytes(b"PCSHPK01" + bytes(40))
        preset_pack.write_bytes(b"PCSHPK01" + bytes(40))
        (cfg_dir / "config" / "pc_compat_settings.ini").write_text(
            "ConsoleProfile=XSS\nUpscalerMode=Off\n", encoding="utf-8"
        )
        # LockUpscalerOff checks that the FSR shim DLLs exist in runtime bin.
        (bin_dir / "amd_fidelityfx_loader_xbox.dll").write_bytes(b"shim")
        (bin_dir / "amd_fidelityfx_upscaler_xbox.dll").write_bytes(b"shim")

        manifest = {
            "schema_version": 1,
            "name": "Sample Mapped Title",
            "kind": "mapped_title",
            "runtime": {"default_runtime_bin": str(bin_dir)},
            "defaults": {"out_root": str(cfg_dir / "build")},
            "mapped": {
                "game_root": str(game_dir),
                "layout_glob": "layout_*_xs.xml",
                "target_exe": "sample_title.exe",
                "archive_extensions": [".pak"],
                "extra_entries": ["appxmanifest.xml"],
                "subst_drive": "G:",
                "package_id": "SAMPLE_PKG",
                "config_ini": "config/pc_compat_settings.ini",
                "default_shader_pack": "cache/default.pcshp",
                "default_pso_cache_dir": "cache",
                "work_dir": "work",
                "work_override_root": "build",
                "report_dir": "build",
                "play_sessions_dir": "build/play_sessions",
                "session_prefix": "sample",
                "presets": {
                    "locked_off": {
                        "require_console_profile": "XSS",
                        "require_upscaler_mode": "Off",
                        "lock_upscaler_off": True,
                        "shader_pack": "cache/preset.pcshp",
                        "pso_cache_dir": "cache/preset-pso",
                    }
                },
            },
            "passive": {
                "window_title": "SampleWindow",
                "window_class": "SampleClass",
                "duration_seconds": 30,
                "default_console_profile": "XSS",
                "default_upscaler_mode": "Off",
            },
        }
        manifest_path = cfg_dir / "runner-manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return manifest_path, default_pack, preset_pack

    def test_launch_mapped_dry_run_and_play_action(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            manifest_path, default_pack, preset_pack = self._create_sample_mapped_workspace(Path(td))

            proc = subprocess.run(
                [
                    PWSH, "-NoProfile", "-File", str(RUNNER_ROOT / "run.ps1"),
                    "-Manifest", str(manifest_path),
                    "-Action", "play",
                    "-DryRun",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            plan = json.loads(proc.stdout)
            self.assertTrue(plan["playable"])
            self.assertTrue(plan["no_debugger"])
            self.assertTrue(plan["no_debug_layer"])
            self.assertTrue(plan["no_trace"])
            self.assertEqual(plan["timeout_ms"], 600000)
            self.assertEqual(plan["package_id"], "SAMPLE_PKG")
            self.assertEqual(Path(plan["shader_pack"]).resolve(), default_pack.resolve())

            # Preset validation enforces required profile/upscaler and switches shader pack.
            preset_ok = subprocess.run(
                [
                    PWSH, "-NoProfile", "-File", str(RUNNER_ROOT / "run.ps1"),
                    "-Manifest", str(manifest_path),
                    "-Action", "launch",
                    "-ConsoleProfile", "XSS",
                    "-UpscalerMode", "Off",
                    "-Preset", "locked_off",
                    "-NativeHost",
                    "-DryRun",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(preset_ok.returncode, 0, msg=preset_ok.stderr + preset_ok.stdout)
            preset_plan = json.loads(preset_ok.stdout)
            self.assertTrue(preset_plan["lock_upscaler_off"])
            self.assertTrue(preset_plan["native_host"])
            self.assertEqual(Path(preset_plan["shader_pack"]).resolve(), preset_pack.resolve())
            self.assertEqual(
                Path(preset_plan["pso_cache_dir"]).resolve(),
                (manifest_path.parent / "cache" / "preset-pso").resolve(),
            )

            preset_bad = subprocess.run(
                [
                    PWSH, "-NoProfile", "-File", str(RUNNER_ROOT / "run.ps1"),
                    "-Manifest", str(manifest_path),
                    "-Action", "launch",
                    "-ConsoleProfile", "XSX",
                    "-UpscalerMode", "Off",
                    "-Preset", "locked_off",
                    "-DryRun",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(preset_bad.returncode, 0)

    def test_mapped_title_passive_dry_run_builds_mapped_command(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            manifest_path, _, _ = self._create_sample_mapped_workspace(Path(td))
            proc = subprocess.run(
                [
                    PWSH, "-NoProfile", "-File", str(RUNNER_ROOT / "run.ps1"),
                    "-Manifest", str(manifest_path),
                    "-Action", "test",
                    "-NativeHost",
                    "-Duration", "45",
                    "-DryRun",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            self.assertIn("launch_mapped.ps1", proc.stdout)
            self.assertIn("-NativeHost", proc.stdout)
            self.assertIn("-TimeoutMs 45000", proc.stdout)


if __name__ == "__main__":
    unittest.main()

