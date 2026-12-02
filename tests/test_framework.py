"""Behavior regressions for the standalone BoxPCXS test framework (no game required)."""
from __future__ import annotations

import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path

FW_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(FW_ROOT))

from reports.report import generate_report, summarize_repeats  # noqa: E402
from validators.compare_bmp import compare_run_directory  # noqa: E402
from validators.validate_run import (  # noqa: E402
    compare_with_baseline,
    parse_telemetry_text,
    validate_stage_outputs,
)


def _write_test_bmp(path: Path, width: int, height: int, rgba: tuple[int, int, int, int]) -> None:
    header = bytearray(54)
    header[0:2] = b"BM"
    struct.pack_into("<I", header, 2, 54 + width * height * 4)
    struct.pack_into("<I", header, 10, 54)
    struct.pack_into("<I", header, 14, 40)
    struct.pack_into("<i", header, 18, width)
    struct.pack_into("<i", header, 22, -height)
    struct.pack_into("<H", header, 26, 1)
    struct.pack_into("<H", header, 28, 32)
    struct.pack_into("<I", header, 34, width * height * 4)
    pixel = bytes([rgba[2], rgba[1], rgba[0], rgba[3]])
    path.write_bytes(bytes(header) + pixel * (width * height))


class BoxPcXsTestFrameworkTests(unittest.TestCase):
    def test_structured_result_pass_and_missing_check_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp) / "xbox-warm"
            stage.mkdir()
            _write_test_bmp(stage / "frame.bmp", 4, 4, (10, 20, 30, 255))
            result = {
                "schema_version": 1,
                "scenario": "uma-tex-tiled",
                "target": "xbox",
                "present": True,
                "status": "completed",
                "frames": 60,
                "presents": 60,
                "checks": {
                    "ray_errors": 0,
                    "reflection_errors": 0,
                    "dynamic_errors": 0,
                    "pattern_errors": 0,
                    "non_sky_pixels": 12000,
                },
                "artifacts": {"final_frame": "frame.bmp"},
            }
            (stage / "result.json").write_text(json.dumps(result), encoding="utf-8")
            ok = validate_stage_outputs(stage, "xbox-warm", 0, expected_frames=60, require_present=True)
            self.assertTrue(ok["passed"])
            self.assertEqual(ok["result_source"], "structured_json")

            # Zero exit code without required present count must fail.
            result["presents"] = 1
            (stage / "result.json").write_text(json.dumps(result), encoding="utf-8")
            bad = validate_stage_outputs(stage, "xbox-warm", 0, expected_frames=60, require_present=True)
            self.assertFalse(bad["passed"])
            self.assertNotEqual(bad["verdict"], 0)

            # GPU validation error must fail even when process exited 0.
            result["presents"] = 60
            result["checks"]["pattern_errors"] = 12
            (stage / "result.json").write_text(json.dumps(result), encoding="utf-8")
            bad_gpu = validate_stage_outputs(stage, "xbox-warm", 0, expected_frames=60, require_present=True)
            self.assertFalse(bad_gpu["passed"])
            result["checks"]["pattern_errors"] = 0
            result["dispatches"] = 4
            result["checks"]["descriptor_errors"] = 0
            (stage / "result.json").write_text(json.dumps(result), encoding="utf-8")
            options = dict(expected_frames=60, require_present=True, expected_scenario="uma-tex-tiled",
                           expected_dispatches=4, expected_checks={"descriptor_errors": 0})
            self.assertTrue(validate_stage_outputs(stage, "xbox-warm", 0, **options)["passed"])
            for key, wrong in (("scenario", "standard"), ("dispatches", 8)):
                original = result[key]
                result[key] = wrong
                (stage / "result.json").write_text(json.dumps(result), encoding="utf-8")
                self.assertFalse(validate_stage_outputs(stage, "xbox-warm", 0, **options)["passed"])
                result[key] = original
            result["checks"]["descriptor_errors"] = 1
            (stage / "result.json").write_text(json.dumps(result), encoding="utf-8")
            self.assertFalse(validate_stage_outputs(stage, "xbox-warm", 0, **options)["passed"])
            del result["checks"]["descriptor_errors"]
            (stage / "result.json").write_text(json.dumps(result), encoding="utf-8")
            self.assertFalse(validate_stage_outputs(stage, "xbox-warm", 0, **options)["passed"])
            (stage / "result.json").unlink()
            self.assertFalse(validate_stage_outputs(stage, "xbox-warm", 0, **options)["passed"])

    def test_missing_validation_and_nonzero_exit_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "run"
            stage = run_dir / "xbox-cold"
            stage.mkdir(parents=True)
            (run_dir / "scenario.txt").write_text(
                "profile=Performance mode=uma-tex-tiled present=True frames=60 dispatches=4 console=XSS\n",
                encoding="ascii",
            )
            (stage / "process-result.json").write_text(
                json.dumps({"launcher_pid": 1, "target_pid": 2, "elapsed_ms": 90000.0, "exit_code": 124, "native_exit_code": -1, "timed_out": True}),
                encoding="utf-8",
            )
            val = validate_stage_outputs(stage, "xbox-cold", 124, expected_frames=60)
            self.assertFalse(val["passed"])
            self.assertEqual(val["verdict"], 124)
            (stage / "validation.json").write_text(json.dumps(val), encoding="utf-8")
            (stage / "verdict.txt").write_text("124\n", encoding="ascii")

            rep = generate_report(run_dir)
            self.assertEqual(rep["runs"]["xbox-cold"]["status"], "fail")
            self.assertEqual(rep["runs"]["xbox-cold"]["verdict"], 124)
            self.assertTrue((run_dir / "report.md").is_file())

    def test_bmp_comparison_exact_and_diff(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for sub in ("pc", "xbox-cold", "xbox-warm"):
                (root / sub).mkdir()
            _write_test_bmp(root / "pc" / "frame.bmp", 4, 2, (100, 120, 140, 255))
            _write_test_bmp(root / "xbox-cold" / "frame.bmp", 4, 2, (100, 120, 140, 255))
            _write_test_bmp(root / "xbox-warm" / "frame.bmp", 4, 2, (112, 120, 140, 255))
            res = compare_run_directory(root)
            self.assertEqual(res["xbox-cold"]["different_pixels"], 0)
            self.assertEqual(res["xbox-warm"]["different_pixels"], 8)
            self.assertEqual(res["xbox-warm"]["pixels_gt10"], 8)
            self.assertEqual(res["cold_vs_warm"]["max_channel_error"], 12)

    def test_telemetry_nested_groups_and_baseline_compare(self) -> None:
        raw = (
            "[pc_compat][phase_profile] closes=2048 computeDispatches=65504 compute=298.26ms\n"
            "[pc_compat][compute_subphase] udResolve=4.29ms tblUma=21.70ms nativeRec=33.16ms\n"
            "calls=0 upSync=0(0.00MB) defSync=2047(8.02MB) tbl(scans=67551 bufSrvs=135102) bindless(scans=0 bufSrvs=0) tableOpt(memo=67550 dedup=0 spans=0)\n"
        )
        parsed = parse_telemetry_text(raw)
        self.assertEqual(parsed["uma_buffer_refresh"]["upSync"], "0(0.00MB)")
        self.assertEqual(parsed["uma_buffer_refresh"]["defSync"], "2047(8.02MB)")
        self.assertEqual(parsed["uma_buffer_refresh"]["tbl.scans"], 67551)
        self.assertEqual(parsed["uma_buffer_refresh"]["bindless.scans"], 0)
        self.assertEqual(parsed["uma_buffer_refresh"]["tableOpt.memo"], 67550)

        base = {
            "scenario": {"profile": "Performance", "mode": "standard", "frames": 2200, "dispatches": 32, "present": "False", "console": "XSS"},
            "runs": {"xbox-warm": {"checks": {"RESULT": {"median_ms": 2.2, "record_avg_ms": 0.25}, "PHASE": {"compute_avg_ms": 0.16}}, "telemetry": parsed}},
        }
        cur_same = {
            "scenario": {"profile": "Performance", "mode": "standard", "frames": 2200, "dispatches": 32, "present": "False", "console": "XSS"},
            "runs": {"xbox-warm": {"checks": {"RESULT": {"median_ms": 1.65, "record_avg_ms": 0.12}, "PHASE": {"compute_avg_ms": 0.08}}, "telemetry": parsed}},
        }
        cmp_ok = compare_with_baseline(cur_same, base)
        self.assertTrue(cmp_ok["comparable"])
        self.assertAlmostEqual(cmp_ok["metrics"]["median_ms"]["pct"], -25.0, places=2)

        cur_mismatch = {
            "scenario": {"profile": "Diagnostic", "mode": "standard", "frames": 2200, "dispatches": 32, "present": "False", "console": "XSS"},
            "runs": cur_same["runs"],
        }
        cmp_bad = compare_with_baseline(cur_mismatch, base)
        self.assertFalse(cmp_bad["comparable"])
        self.assertTrue(any("profile" in m for m in cmp_bad["mismatches"]))

    def test_repeat_summary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dirs = []
            for idx, med in enumerate((2.10, 2.00, 2.30), start=1):
                d = root / f"r{idx}"
                d.mkdir()
                (d / "report.json").write_text(
                    json.dumps({"runs": {"xbox-warm": {"verdict": 0, "checks": {"RESULT": {"median_ms": med, "record_avg_ms": 0.2}}}}}),
                    encoding="utf-8",
                )
                dirs.append(d)
            summary = summarize_repeats(dirs, root / "out")
            self.assertAlmostEqual(summary["aggregate"]["median_ms"]["median"], 2.10, places=4)
            self.assertAlmostEqual(summary["aggregate"]["median_ms"]["spread"], 0.30, places=4)


if __name__ == "__main__":
    unittest.main()
