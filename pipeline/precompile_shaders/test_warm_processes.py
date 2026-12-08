"""Regression tests for the worker completion protocol (no GPU required)."""
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from warm_processes import (
    compute_pack_fingerprint,
    parse_host_results,
    parse_results,
    resolve_graphics_warm_dir,
    run_host_batch,
    select_graphics_records,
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

    def test_standalone_cached_result(self):
        self.assertEqual(parse_results(f"RESULT {A} cached 0\n", [A]), {A: ("cached", 0)})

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

    def test_host_batch_strips_psolib_and_manifest_env(self):
        captured = {}

        def fake_run(cmd, cwd, env, capture_output, text, errors, timeout):
            captured["cmd"] = cmd
            captured["env"] = dict(env)
            manifest = Path(cmd[3])
            manifest.with_suffix(".txt.result").write_text(host_report(), encoding="ascii")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        inherited = {
            "PC_COMPAT_D3D12_HOST_PREWARM_PSOLIB": "1",
            "PC_COMPAT_D3D12_HOST_PREWARM_MANIFEST": "stale.txt",
        }
        with mock.patch.dict(os.environ, inherited, clear=False), \
                mock.patch("warm_processes.subprocess.run", side_effect=fake_run):
            results, cpu = run_host_batch(
                Path("shaders_rtx4070.pcshp"), [A, B], timeout=30, jobs=2,
                host_exe=Path("boxpcxs-host.exe"),
            )
        self.assertEqual(results, {A: ("warmed", 2.5), B: ("warmed", 3.0)})
        self.assertIsNone(cpu)
        self.assertNotIn("PC_COMPAT_D3D12_HOST_PREWARM_PSOLIB", captured["env"])
        self.assertNotIn("PC_COMPAT_D3D12_HOST_PREWARM_MANIFEST", captured["env"])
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
                results, _ = run_host_batch(
                    Path("shaders_wave3.pcshp"), [A, B], timeout=30, jobs=1,
                    host_exe=Path("boxpcxs-host.exe"),
                    graphics_dir=out_dir, gpr_source_dir=src_dir,
                )
            self.assertEqual(results, {A: ("warmed", 2.5), B: ("warmed", 3.0)})
            self.assertEqual(captured["cmd"][1], "warm-gfx")
            self.assertEqual(captured["env"]["PC_COMPAT_D3D12_PSO_CACHE_DIR"], str(out_dir.resolve()))
            self.assertEqual(captured["env"]["PC_COMPAT_D3D12_HOST_PREWARM_GPR_SOURCE_DIR"], str(src_dir.resolve()))
            self.assertEqual(captured["env"]["PC_COMPAT_D3D12_HOST_PREWARM_REKEY"], "1")


def _write_minimal_pack(path, sha_byte=0x11):
    """Build a minimal valid PCSHPK01 pack with one index entry."""
    index_offset = 48
    payload_offset = 48 + 68
    payload = b"\x00" * 32
    header = (
        b"PCSHPK01"
        + struct.pack("<5I4x2Q", 1, 1, 0x2003, 0, 0, index_offset, payload_offset)
    )
    entry = bytes([sha_byte]) * 32 + b"\x00" * 16 + struct.pack("<2IQI", 0, 0, payload_offset, len(payload))
    path.write_bytes(header + entry + payload)


class GraphicsWarmDirResolutionTests(unittest.TestCase):
    def test_exact_pack_fingerprint_beats_stale_active_pointer(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            pack_a = cache / "shaders.pcshp"
            _write_minimal_pack(pack_a, sha_byte=0x22)
            fp = compute_pack_fingerprint(pack_a)
            self.assertIsNotNone(fp)

            root = cache / "warm_graphics_v1"
            stale_dir = root / "pack_0000000000000001"
            exact_dir = root / f"pack_{fp:016x}"
            stale_dir.mkdir(parents=True)
            exact_dir.mkdir(parents=True)
            (stale_dir / f"{A}.gpr").write_bytes(b"stale")
            (exact_dir / f"{B}.gpr").write_bytes(b"exact")
            (root / "shaders.pcshp.active").write_text("pack_0000000000000001\n", encoding="ascii")

            self.assertEqual(resolve_graphics_warm_dir(cache, pack_a), exact_dir)
            self.assertEqual(select_graphics_records(cache, pack_path=pack_a), [(B, 5)])

    def test_pack_isolation_rejects_unrelated_pack_mtime_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            pack_b = cache / "shaders_b.pcshp"
            _write_minimal_pack(pack_b, sha_byte=0x33)

            root = cache / "warm_graphics_v1"
            other_pack_dir = root / "pack_deadbeefcafebabe"
            other_pack_dir.mkdir(parents=True)
            (other_pack_dir / f"{A}.gpr").write_bytes(b"other")

            self.assertEqual(select_graphics_records(cache, pack_path=pack_b), [])
            # Synthetic non-existent pack path also must not leak another pack's dir.
            self.assertEqual(select_graphics_records(cache, pack_path=cache / "missing.pcshp"), [])

    def test_ignores_legacy_active_pointer_and_flat_gpr_files(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            root = cache / "warm_graphics_v1"
            sub = root / "pack_1234567890abcdef"
            sub.mkdir(parents=True)
            (sub / f"{A}.gpr").write_bytes(b"active")
            (root / "synthetic.pcshp.active").write_text("pack_1234567890abcdef\n", encoding="ascii")

            # Unreadable/synthetic pack path must not use legacy .active pointers.
            self.assertEqual(
                select_graphics_records(cache, pack_path=cache / "synthetic.pcshp"),
                [],
            )
            # Legacy flat .gpr files must be ignored when pack_<fp> does not exist.
            pack_c = cache / "shaders_c.pcshp"
            _write_minimal_pack(pack_c, sha_byte=0x44)
            fp_c = compute_pack_fingerprint(pack_c)
            self.assertIsNotNone(fp_c)
            (root / f"{B}.gpr").write_bytes(b"flat")
            self.assertEqual(resolve_graphics_warm_dir(cache, pack_c), root / f"pack_{fp_c:016x}")
            self.assertEqual(select_graphics_records(cache, pack_path=pack_c), [])

    def test_list_graphics_targets_cli(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            pack_a = cache / "shaders.pcshp"
            _write_minimal_pack(pack_a, sha_byte=0x55)
            fp = compute_pack_fingerprint(pack_a)
            exact_dir = cache / "warm_graphics_v1" / f"pack_{fp:016x}"
            exact_dir.mkdir(parents=True)
            (exact_dir / f"{B}.gpr").write_bytes(b"1")
            (exact_dir / f"{A}.gpr").write_bytes(b"2")
            (exact_dir / "not_a_sha.gpr").write_bytes(b"3")

            script = Path(__file__).resolve().parent / "warm_processes.py"
            proc = subprocess.run(
                [sys.executable, str(script), "--list-graphics-targets",
                 "--out-dir", str(cache), "--pack", str(pack_a)],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(proc.stdout.splitlines(), [A, B])

    def test_select_graphics_records_explicit_gpr_source_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "v3_gprs"
            dst = root / "isolated_dst"
            src.mkdir()
            dst.mkdir()
            (src / f"{B}.gpr").write_bytes(b"11")
            (src / f"{A}.gpr").write_bytes(b"222")
            pack_new = root / "shaders_wave3.pcshp"
            _write_minimal_pack(pack_new, sha_byte=0x77)
            self.assertEqual(
                select_graphics_records(dst, pack_path=pack_new, gpr_source_dir=src),
                [(A, 3), (B, 2)],
            )
            # Without explicit gpr_source_dir, isolated dst stays empty (no leak).
            self.assertEqual(select_graphics_records(dst, pack_path=pack_new), [])

    def test_unified_no_fingerprint_policy_cold_start_missing_and_omitted_pack(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            root = cache / "warm_graphics_v1"
            # Cold-start: warm_graphics_v1 does not exist yet.
            self.assertIsNone(resolve_graphics_warm_dir(cache, None))
            self.assertEqual(select_graphics_records(cache, pack_path=None), [])

            # Even when unrelated pack_* subdirs, legacy flat *.gpr, AND a
            # populated warm_graphics_v1/pack_unresolved sentinel dir exist on
            # disk, omitted/missing/corrupt/zero-fp packs must return None / [].
            other = root / "pack_deadbeefcafebabe"
            other.mkdir(parents=True)
            (other / f"{A}.gpr").write_bytes(b"other")
            (root / f"{B}.gpr").write_bytes(b"flat")
            populated_sentinel = root / "pack_unresolved"
            populated_sentinel.mkdir(parents=True)
            (populated_sentinel / f"{A}.gpr").write_bytes(b"sentinel")
            corrupt = cache / "corrupt.pcshp"
            corrupt.write_bytes(b"NOTAPACK")
            valid_pack = cache / "valid.pcshp"
            _write_minimal_pack(valid_pack, sha_byte=0x88)
            valid_fp = compute_pack_fingerprint(valid_pack)
            self.assertIsNotNone(valid_fp)
            valid_dir = root / f"pack_{valid_fp:016x}"
            valid_dir.mkdir(parents=True)
            (valid_dir / f"{B}.gpr").write_bytes(b"valid12")

            for candidate in (None, cache / "missing.pcshp", corrupt):
                with self.subTest(pack_path=candidate):
                    self.assertIsNone(resolve_graphics_warm_dir(cache, candidate))
                    self.assertEqual(select_graphics_records(cache, pack_path=candidate), [])

            # Zero-fingerprint pack must also return None / [] (never enumerate sentinel).
            with mock.patch("warm_processes.compute_pack_fingerprint", return_value=0):
                self.assertIsNone(resolve_graphics_warm_dir(cache, valid_pack))
                self.assertEqual(select_graphics_records(cache, pack_path=valid_pack), [])

            # Exact valid fingerprint selects only its own pack_<fp> records.
            self.assertEqual(resolve_graphics_warm_dir(cache, valid_pack), valid_dir)
            self.assertEqual(select_graphics_records(cache, pack_path=valid_pack), [(B, 7)])

            # Explicit gpr_source_dir remains supported for offline direct reads.
            self.assertEqual(select_graphics_records(cache, pack_path=None, gpr_source_dir=other), [(A, 5)])
            self.assertEqual(select_graphics_records(None, pack_path=None, gpr_source_dir=other), [(A, 5)])

            script = Path(__file__).resolve().parent / "warm_processes.py"
            proc_omitted = subprocess.run(
                [sys.executable, str(script), "--list-graphics-targets", "--out-dir", str(cache)],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(proc_omitted.stdout.splitlines(), [])
            proc_explicit = subprocess.run(
                [sys.executable, str(script), "--list-graphics-targets", "--gpr-source-dir", str(other)],
                capture_output=True, text=True, check=True,
            )
            self.assertEqual(proc_explicit.stdout.splitlines(), [A])


if __name__ == "__main__":
    unittest.main()
