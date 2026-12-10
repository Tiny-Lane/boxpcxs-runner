"""Regression tests for generic mapped_title launch & run.ps1 action dispatch."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


RUNNER_ROOT = Path(__file__).resolve().parent.parent
PWSH = shutil.which("pwsh") or "pwsh"


class MappedRunnerTests(unittest.TestCase):
    def _run(self, manifest: Path, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [PWSH, "-NoProfile", "-File", str(RUNNER_ROOT / "run.ps1"),
             "-Manifest", str(manifest), *args],
            capture_output=True, text=True, timeout=30, check=False,
        )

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

            proc = self._run(manifest_path, "-Action", "play", "-DryRun")
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            plan = json.loads(proc.stdout)
            self.assertTrue(plan["playable"])
            self.assertTrue(plan["no_debugger"])
            self.assertTrue(plan["no_debug_layer"])
            self.assertTrue(plan["no_trace"])
            self.assertEqual(plan["timeout_ms"], 600000)
            self.assertEqual(plan["package_id"], "SAMPLE_PKG")
            self.assertEqual(Path(plan["shader_pack"]).resolve(), default_pack.resolve())

            untimed = self._run(manifest_path, "-Action", "play", "-TimeoutSeconds", "0", "-DryRun")
            self.assertEqual(untimed.returncode, 0, msg=untimed.stderr + untimed.stdout)
            self.assertEqual(json.loads(untimed.stdout)["timeout_ms"], 0)

            # Preset validation enforces required profile/upscaler and switches shader pack.
            preset_ok = self._run(
                manifest_path, "-Action", "launch", "-ConsoleProfile", "XSS",
                "-UpscalerMode", "Off", "-Preset", "locked_off", "-NativeHost", "-DryRun",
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

            preset_bad = self._run(
                manifest_path, "-Action", "launch", "-ConsoleProfile", "XSX",
                "-UpscalerMode", "Off", "-Preset", "locked_off", "-DryRun",
            )
            self.assertNotEqual(preset_bad.returncode, 0)
            self.assertIn("requires -ConsoleProfile XSS", preset_bad.stderr)

    def test_mapped_title_passive_dry_run_builds_mapped_command(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            manifest_path, _, _ = self._create_sample_mapped_workspace(Path(td))
            proc = self._run(
                manifest_path, "-Action", "test", "-NativeHost", "-DebugLayer", "-Duration", "45", "-DryRun",
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            self.assertIn("launch_mapped.ps1", proc.stdout)
            self.assertIn("-NativeHost", proc.stdout)
            self.assertIn("-EnableD3D12Debug", proc.stdout)
            self.assertIn("-TimeoutMs 45000", proc.stdout)
            self.assertEqual(list((manifest_path.parent / "build").iterdir()), [])

    def test_crash_debugger_trace_and_debug_layer_have_independent_switches(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            manifest_path, _, _ = self._create_sample_mapped_workspace(Path(td))
            for args, expected in (
                (("-EnableDebug",), (False, True, True, False)),
                (("-EnableTrace",), (True, True, False, False)),
                (("-EnableD3D12Debug",), (True, False, True, False)),
                (("-EnableDebugger", "-EnableWin32DebugHeap"), (False, True, True, True)),
            ):
                with self.subTest(args=args):
                    proc = self._run(manifest_path, "-Action", "play", "-DryRun", *args)
                    self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
                    plan = json.loads(proc.stdout)
                    self.assertEqual(tuple(plan[key] for key in (
                        "no_debugger", "no_debug_layer", "no_trace", "win32_debug_heap",
                    )), expected)

            with patch.dict(os.environ, {"PC_COMPAT_TRACE": "1", "PC_COMPAT_D3D12_DEBUG": "1"}):
                proc = self._run(manifest_path, "-Action", "play", "-NoTrace", "-DryRun")
            self.assertEqual(proc.returncode, 0, msg=proc.stderr + proc.stdout)
            plan = json.loads(proc.stdout)
            self.assertTrue(plan["no_trace"])
            self.assertFalse(plan["no_debug_layer"])

    def test_play_uses_same_ini_as_direct_mapped_launch(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            manifest_path, _, selected_pack = self._create_sample_mapped_workspace(Path(td))
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["defaults"]["console_profile"] = "XSX"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            settings_path = manifest_path.parent / "config" / "pc_compat_settings.ini"
            settings_path.write_text(
                "[Console]\nconsoleProfile=Auto\n"
                "[Upscaler]\nupscalerMode=FSR\nupscalerQuality=Balanced\n"
                "[ShaderPrewarm]\nmenuPrewarmMode=ColdOnly\n"
                "[Launcher]\nconsoleProfile=XSS\nvsync=1\ngpuUploadHeap=0\ninPlaceHeap=1\n"
                "lazyTranslatedPso=0\nnoDebugger=0\ndebugLayer=1\ntraceLog=1\n"
                "runTimeout=180s\nnativeHost=1\nenableMouseLook=1\n"
                "translatedShaderPack=cache/preset.pcshp\npsoCacheDir=cache/preset-pso\n"
                "gameInputScript=hold A;wait 20\n", encoding="utf-8",
            )
            cli = self._run(manifest_path, "-Action", "play", "-DryRun")
            direct = subprocess.run(
                [PWSH, "-NoProfile", "-File", str(RUNNER_ROOT / "mapped" / "launch_mapped.ps1"),
                 "-Manifest", str(manifest_path), "-Playable", "-DryRun"],
                capture_output=True, text=True, timeout=30, check=False,
            )
            self.assertEqual(cli.returncode, 0, msg=cli.stderr + cli.stdout)
            self.assertEqual(direct.returncode, 0, msg=direct.stderr + direct.stdout)
            plans = [json.loads(result.stdout) for result in (cli, direct)]
            for plan in plans:
                self.assertEqual(Path(plan["config_ini"]), settings_path)
                self.assertEqual(Path(plan["shader_pack"]), selected_pack)
                self.assertEqual(Path(plan["pso_cache_dir"]), selected_pack.parent / "preset-pso")
                self.assertEqual(plan["console_profile"], "XSX")
                self.assertEqual(plan["upscaler_mode"], "FSR")
                self.assertEqual(plan["upscaler_quality"], "Balanced")
                self.assertEqual(plan["menu_prewarm"], "ColdOnly")
                self.assertEqual(plan["game_input_script"], "hold A;wait 20")
                self.assertEqual(plan["timeout_ms"], 180000)
                self.assertTrue(plan["native_host"])
                self.assertTrue(plan["mouse_look"])
                self.assertFalse(plan["no_debugger"])
                self.assertFalse(plan["no_debug_layer"])
                self.assertFalse(plan["no_trace"])
                self.assertEqual(plan["launcher_env"], {
                    "PC_COMPAT_D3D12_VSYNC": "1",
                    "PC_COMPAT_GPU_UPLOAD_HEAP": "0",
                    "PC_COMPAT_INPLACE_HEAP": "1",
                    "PC_COMPAT_D3D12_LAZY_PSO_SYNC_ON_BIND": "1",
                })
            self.assertFalse((manifest_path.parent / "work").exists())

    def test_active_and_precompile_dry_runs_do_not_execute(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest = root / "runner-manifest.json"
            forbidden = [sys.executable, "-c", "raise SystemExit('dry run executed a build command')"]
            manifest.write_text(json.dumps({
                "schema_version": 1,
                "kind": "active_demo",
                "build": {"command": forbidden, "materials_command": forbidden},
                "shaders": {"pack_dir": "cache", "pack_name": "demo.pcshp", "inputs": ["shader.cso"]},
            }), encoding="utf-8")
            active = self._run(manifest, "-DryRun", "-Build", "-Translate", "-Frames", "24")
            self.assertEqual(active.returncode, 0, msg=active.stderr + active.stdout)
            self.assertEqual(json.loads(active.stdout)["frames"], 24)

            precompile = self._run(manifest, "-Action", "precompile", "-NativeHost", "-DryRun")
            self.assertEqual(precompile.returncode, 0, msg=precompile.stderr + precompile.stdout)
            self.assertEqual(json.loads(precompile.stdout)["arguments"],
                             ["-PackPath", str(root / "cache" / "demo.pcshp"),
                              "-OutDir", str(root / "cache"), "-NativeHost"])
            self.assertEqual(list(root.iterdir()), [manifest])


if __name__ == "__main__":
    unittest.main()

