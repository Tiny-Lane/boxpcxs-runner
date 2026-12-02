"""Regression tests for the worker completion protocol (no GPU required)."""
import os
from pathlib import Path
import subprocess
import unittest
from unittest import mock
from warm_processes import parse_results, parse_host_results, run_host_batch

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
        self.assertEqual(captured["env"]["PC_COMPAT_D3D12_ASYNC_PSO_WORKERS"], "2")


if __name__ == "__main__":
    unittest.main()
