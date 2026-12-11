"""Regression tests for the worker completion protocol (no GPU required)."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from warm_processes import (
    load_pack_plan,
    main,
    parse_host_results,
    parse_results,
    resolve_graphics_warm_dir,
    run_host_batch,
    select_graphics_records,
    wait_for_persistent_host,
)

A = "a" * 64
B = "b" * 64
R = f"RESULT {A} warmed 2.5\nRESULT {B} warmed 3\n"


def host_report(body=R, targets=2, end="HOST_END elapsed_ms=10 hr=0"):
    return f"HOST_BEGIN pid=123 targets={targets}\n{body}{end}\n"


class WorkerReportTests(unittest.TestCase):
    def test_complete_report(self):
        self.assertEqual(parse_results(R, [A, B]), {A: ("warmed", 2.5), B: ("warmed", 3)})
        self.assertEqual(parse_host_results(host_report(), [A, B], 0),
                         parse_results(R, [A, B]))

    def test_cached_result(self):
        self.assertEqual(parse_results(f"RESULT {A} cached 0\n", [A]), {A: ("cached", 0)})

    def test_inspect_worker_uses_explicit_adapter_and_accepts_cache_misses(self):
        body = f"RESULT {A} cached 2.5\nRESULT {B} missing 0\n"

        def fake_run(cmd, cwd, env, capture_output, text, errors, timeout):
            self.assertEqual(env["PC_COMPAT_D3D12_HOST_PREWARM_MODE"], "inspect")
            self.assertEqual(env["PC_COMPAT_D3D12_HOST_PREWARM_ADAPTER"], "warp")
            self.assertNotIn("PC_COMPAT_D3D12_HOST_PREWARM_PSOLIB", env)
            Path(cmd[3]).with_suffix(".txt.result").write_text(host_report(body), encoding="ascii")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        self.assertFalse(parse_host_results(host_report(body), [A, B], 0, persist_library=True))
        with mock.patch("warm_processes.subprocess.run", side_effect=fake_run):
            results = run_host_batch(Path("pack.pcshp"), [A, B], 30, 2, Path("boxpcxs-host.exe"),
                                     operation="inspect", adapter="warp", quiet=True)
        self.assertEqual(results, {A: ("cached", 2.5), B: ("missing", 0)})

    def test_malformed_duplicate_and_unexpected_records(self):
        for body in (R + f"RESULT {A} warmed 1\n",
                     R + f"RESULT {'c' * 64} warmed 1\n",
                     R.replace("warmed 2.5", "warmed nope"),
                     R.replace("warmed 2.5", "warmed nan"),
                     R.replace("warmed 2.5", "warmed inf"),
                     R.replace("warmed 2.5", "warmed -1"),
                     R.replace("warmed 2.5", "unknown 2.5"),
                     R.replace("warmed 2.5", "warmed"),
                     R + "RESULT\n", R.splitlines()[0]):
            with self.subTest(body=body):
                self.assertFalse(parse_results(body, [A, B]))
                self.assertFalse(parse_host_results(host_report(body=body + "\n"), [A, B], 0))

    def test_exit_and_host_completion_contract(self):
        for raw, code in ((host_report(), 1), (host_report(), -1),
                          (host_report(end="HOST_END elapsed_ms=10 hr=1"), 0),
                          (host_report(targets=3), 0),
                          (host_report(end=""), 0),
                          (host_report().replace("pid=123", "pid=0"), 0),
                          (host_report().replace("elapsed_ms=10", "elapsed_ms=-1"), 0),
                          (host_report(body=R + "HOST_END elapsed_ms=1 hr=0\n"), 0),
                          (host_report(body=R.replace("warmed", "failed", 1)), 0),
                          (host_report(body=R.replace("warmed", "cached", 1)), 0)):
            with self.subTest(raw=raw, code=code):
                self.assertFalse(parse_host_results(raw, [A, B], code))

    def test_duplicate_request_rejected(self):
        self.assertFalse(parse_results(R, [A, A, B]))

    def test_host_batch_strips_psolib_env(self):
        captured = {}

        def fake_run(cmd, cwd, env, capture_output, text, errors, timeout):
            captured["cmd"] = cmd
            captured["env"] = dict(env)
            manifest = Path(cmd[3])
            manifest.with_suffix(".txt.result").write_text(host_report(), encoding="ascii")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        inherited = {
            "PC_COMPAT_D3D12_HOST_PREWARM_PSOLIB": "1",
        }
        with mock.patch.dict(os.environ, inherited, clear=False), \
                mock.patch("warm_processes.subprocess.run", side_effect=fake_run):
            results = run_host_batch(
                Path("shaders_rtx4070.pcshp"), [A, B], timeout=30, jobs=2,
                host_exe=Path("boxpcxs-host.exe"),
            )
        self.assertEqual(results, {A: ("warmed", 2.5), B: ("warmed", 3.0)})
        self.assertNotIn("PC_COMPAT_D3D12_HOST_PREWARM_PSOLIB", captured["env"])
        self.assertNotIn("PC_COMPAT_D3D12_HOST_PREWARM_GPR_SOURCE_DIR", captured["env"])
        self.assertNotIn("PC_COMPAT_D3D12_HOST_PREWARM_REKEY", captured["env"])
        self.assertEqual(captured["env"]["PC_COMPAT_D3D12_ASYNC_PSO_WORKERS"], "2")

    def test_host_batch_cross_pack_gpr_source_dir_env_isolation(self):
        captured = {}

        def fake_run(cmd, cwd, env, capture_output, text, errors, timeout):
            captured["cmd"] = cmd
            captured["env"] = dict(env)
            manifest = Path(cmd[3])
            manifest.with_suffix(".txt.result").write_text(host_report(), encoding="ascii")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with tempfile.TemporaryDirectory() as td:
            src_dir = Path(td) / "old_pack_gprs"
            out_dir = Path(td) / "isolated_pso_cache"
            src_dir.mkdir()
            out_dir.mkdir()
            with mock.patch("warm_processes.subprocess.run", side_effect=fake_run):
                results = run_host_batch(
                    Path("shaders_wave3.pcshp"), [A, B], timeout=30, jobs=1,
                    host_exe=Path("boxpcxs-host.exe"),
                    graphics_dir=out_dir, gpr_source_dir=src_dir,
                )
            self.assertEqual(results, {A: ("warmed", 2.5), B: ("warmed", 3.0)})
            self.assertEqual(captured["cmd"][1], "warm-gfx")
            self.assertEqual(captured["env"]["PC_COMPAT_D3D12_PSO_CACHE_DIR"], str(out_dir.resolve()))
            self.assertEqual(captured["env"]["PC_COMPAT_D3D12_HOST_PREWARM_GPR_SOURCE_DIR"], str(src_dir.resolve()))
            self.assertEqual(captured["env"]["PC_COMPAT_D3D12_HOST_PREWARM_REKEY"], "1")

    def test_persistent_host_batch_honors_cache_dir_and_accepts_cache_hit(self):
        def fake_run(cmd, cwd, env, capture_output, text, errors, timeout):
            self.assertEqual(env["PC_COMPAT_D3D12_HOST_PREWARM_PSOLIB"], "1")
            self.assertEqual(env["PC_COMPAT_D3D12_PSO_CACHE_DIR"], str(Path("cache").resolve()))
            Path(cmd[3]).with_suffix(".txt.result").write_text(
                host_report(R.replace("warmed", "cached", 1)), encoding="ascii")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        with mock.patch("warm_processes.subprocess.run", side_effect=fake_run):
            results = run_host_batch(Path("pack.pcshp"), [A, B], timeout=30, jobs=2,
                                        host_exe=Path("boxpcxs-host.exe"), cache_dir=Path("cache"),
                                        persist_library=True)
        self.assertEqual(results, {A: ("cached", 2.5), B: ("warmed", 3)})

    def test_persistent_stage_keeps_one_host_beyond_driver_batch_limit(self):
        with tempfile.TemporaryDirectory() as td:
            host = Path(td) / "boxpcxs-host.exe"
            host.touch()
            pack_targets = {f"{i:064x}": (i + 1, False) for i in range(41)}
            args = ["warm_processes.py", "--host-exe", str(host), "--pack", "pack.pcshp",
                    "--processes", "1", "--persist-library"]

            def run_batch(pack, targets, timeout, jobs, executable, *mode, progress, **options):
                self.assertEqual(set(targets), set(pack_targets))
                self.assertTrue(options["persist_library"])
                for sha in targets:
                    progress(sha, ("cached", 0))
                return {sha: ("cached", 0) for sha in targets}

            with mock.patch.object(sys, "argv", args), \
                    mock.patch("warm_processes.load_pack_plan", return_value=(17, pack_targets)), \
                    mock.patch("warm_processes.run_host_batch", side_effect=run_batch) as worker, \
                    mock.patch("builtins.print") as emit:
                self.assertEqual(main(), 0)
            worker.assert_called_once()
            self.assertTrue(emit.call_args.args[0].startswith("Summary: total=41 compiled=0 driver_warmed=0 cached=41"))

    def test_native_progress_reads_flushed_rows_until_child_exits(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            report = root / "targets.txt.result"
            rows = []
            child = wait_for_persistent_host(
                [sys.executable, "-c", "import pathlib, sys, time; "
                 "pathlib.Path(sys.argv[1]).write_text(sys.argv[2], encoding='ascii'); time.sleep(.35)",
                 str(report), host_report()], root, os.environ.copy(), 5, report,
                lambda sha, state: rows.append((sha, state)))
            self.assertEqual(child.returncode, 0)
            self.assertEqual(rows, [(A, ("warmed", 2.5)), (B, ("warmed", 3.0))])


class NativePackPlanTests(unittest.TestCase):
    def _load_report(self, text):
        def fake_run(cmd, cwd, check, timeout):
            self.assertEqual(cmd[1], "warm-list")
            self.assertEqual(Path(cmd[2]).name, "shaders.pcshp")
            Path(cmd[3]).write_text(text, encoding="ascii")
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch("warm_processes.subprocess.run", side_effect=fake_run):
            return load_pack_plan(Path("boxpcxs-host.exe"), Path("shaders.pcshp"), 3)

    def test_native_plan_validates_index_without_python_pack_decoder(self):
        fp, targets = self._load_report(f"PACK_FINGERPRINT 17\nTARGET {A} 42 0\nTARGET {B} 60 1\n")
        self.assertEqual(fp, 17)
        self.assertEqual(targets, {A: (42, False), B: (60, True)})

    def test_rejects_invalid_or_duplicate_targets(self):
        for report in ("PACK_FINGERPRINT 0\n", f"PACK_FINGERPRINT 1\nTARGET {A} 0 0\n",
                       f"PACK_FINGERPRINT 1\nTARGET {A} 42 2\n",
                       f"PACK_FINGERPRINT 1\nTARGET {A} 42 0\nTARGET {A} 43 0\n"):
            with self.subTest(report=report), self.assertRaises(ValueError):
                self._load_report(report)


class ChainedPersistentPrewarmTests(unittest.TestCase):
    def test_chained_stages_share_the_pack_plan_and_keep_separate_workers(self):
        for captured in (False, True):
            with self.subTest(captured=captured), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                pack = root / "shaders.pcshp"
                host = root / "boxpcxs-host.exe"
                pack.touch()
                host.touch()
                args = ["warm_processes.py", "--host-exe", str(host), "--pack", str(pack),
                        "--processes", "1", "--host-jobs", "4", "--persist-library",
                        "--graphics-after-compute"]
                stages = []

                def run_batch(path, hashes, timeout, jobs, executable, graphics_dir, source, **options):
                    self.assertEqual(path, pack)
                    self.assertEqual(executable, host)
                    self.assertEqual(options["cache_dir"], root)
                    self.assertTrue(options["persist_library"])
                    stages.append((hashes, jobs, graphics_dir))
                    if captured and graphics_dir is None:
                        # Captures can arrive while Compute is in flight.
                        folder = resolve_graphics_warm_dir(root, 17)
                        folder.mkdir(parents=True)
                        (folder / f"{B}.gpr").write_bytes(b"captured state")
                    return {sha: ("cached", 0) for sha in hashes}

                with mock.patch.object(sys, "argv", args), \
                        mock.patch.dict(os.environ, {}, clear=True), \
                        mock.patch("warm_processes.load_pack_plan", return_value=(17, {A: (42, False)})) as load, \
                        mock.patch("warm_processes.run_host_batch", side_effect=run_batch), \
                        mock.patch("builtins.print"):
                    self.assertEqual(main(), 0)
                load.assert_called_once_with(host, pack, 180)
                self.assertEqual(stages, [([A], 4, None), ([B], 1, root)] if captured else [([A], 4, None)])

    def test_no_graphics_after_failed_compute_or_pack_change(self):
        for changed in (False, True):
            with self.subTest(changed=changed), tempfile.TemporaryDirectory() as td:
                root = Path(td)
                pack = root / "shaders.pcshp"
                host = root / "boxpcxs-host.exe"
                pack.touch()
                host.touch()
                args = ["warm_processes.py", "--host-exe", str(host), "--pack", str(pack),
                        "--processes", "1", "--persist-library", "--graphics-after-compute"]

                def run_batch(*_params, **_opts):
                    if changed:
                        pack.write_bytes(b"replacement")
                        return {A: ("cached", 0)}
                    return {}

                with mock.patch.object(sys, "argv", args), \
                        mock.patch("warm_processes.load_pack_plan", return_value=(17, {A: (42, False)})), \
                        mock.patch("warm_processes.run_host_batch", side_effect=run_batch) as worker, \
                        mock.patch("warm_processes.select_graphics_records") as select, \
                        mock.patch("builtins.print"):
                    if changed:
                        with self.assertRaisesRegex(RuntimeError, "shader pack changed"):
                            main()
                    else:
                        self.assertEqual(main(), 1)
                worker.assert_called_once()
                select.assert_not_called()


class GraphicsWarmDirResolutionTests(unittest.TestCase):
    def test_exact_pack_fingerprint_beats_legacy_active_pointer(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            root = cache / "warm_graphics_v1"
            stale_dir = root / "pack_0000000000000001"
            exact_dir = root / "pack_0000000000000011"
            stale_dir.mkdir(parents=True)
            exact_dir.mkdir()
            (stale_dir / f"{A}.gpr").write_bytes(b"stale")
            (exact_dir / f"{B}.gpr").write_bytes(b"exact")
            (root / f"{A}.gpr").write_bytes(b"flat")
            (root / "shaders.pcshp.active").write_text(stale_dir.name, encoding="ascii")

            self.assertEqual(resolve_graphics_warm_dir(cache, 17), exact_dir)
            self.assertEqual(select_graphics_records(cache, fingerprint=17), [(B, 5)])
            self.assertEqual(select_graphics_records(cache, fingerprint=23), [])

    def test_cold_start_does_not_scan_without_fingerprint(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            root = cache / "warm_graphics_v1"
            other = root / "pack_deadbeefcafebabe"
            other.mkdir(parents=True)
            (other / f"{A}.gpr").write_bytes(b"other")
            (root / f"{B}.gpr").write_bytes(b"flat")
            sentinel = root / "pack_unresolved"
            sentinel.mkdir()
            (sentinel / f"{B}.gpr").write_bytes(b"sentinel")
            for fingerprint in (None, 0):
                self.assertIsNone(resolve_graphics_warm_dir(cache, fingerprint))
                self.assertEqual(select_graphics_records(cache, fingerprint=fingerprint), [])

            # Explicit cross-pack replay reads exactly its supplied directory.
            self.assertEqual(select_graphics_records(cache, gpr_source_dir=other), [(A, 5)])

    def test_list_with_pack_reads_exact_native_fingerprint(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            directory = root / "warm_graphics_v1" / "pack_0000000000000011"
            directory.mkdir(parents=True)
            (directory / f"{B}.gpr").write_bytes(b"b")
            (directory / f"{A}.gpr").write_bytes(b"a")
            (directory / "not_a_sha.gpr").write_bytes(b"x")
            args = ["warm_processes.py", "--list-graphics-targets", "--out-dir", str(root),
                    "--pack", "shaders.pcshp", "--host-exe", "boxpcxs-host.exe"]
            with mock.patch.object(sys, "argv", args), \
                    mock.patch("warm_processes.load_pack_plan", return_value=(17, {})) as load, \
                    mock.patch("builtins.print") as emit:
                self.assertEqual(main(), 0)
            load.assert_called_once_with(Path("boxpcxs-host.exe"), Path("shaders.pcshp"), 180)
            self.assertEqual(emit.call_args_list, [mock.call(A), mock.call(B)])

    def test_pruned_capture_does_not_interrupt_graphics_selection(self):
        with tempfile.TemporaryDirectory() as td:
            directory = Path(td)
            expired = directory / f"{A}.gpr"
            existing = directory / f"{B}.gpr"
            existing.write_bytes(b"state")
            with mock.patch.object(Path, "glob", return_value=iter([expired, existing])):
                self.assertEqual(select_graphics_records(directory, gpr_source_dir=directory), [(B, 5)])


if __name__ == "__main__":
    unittest.main()
