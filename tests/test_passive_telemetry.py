"""Regression tests for the playtest telemetry analyzer (no game required)."""
import json
from pathlib import Path
import sys
import tempfile
import unittest

FW_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FW_ROOT))

from passive.telemetry_analysis import (
    _extract_descriptor_pool_stats,
    _extract_exec_lists_breakdown,
    _extract_translated_stats,
    analyze_verify_dir,
    format_console_report,
    parse_telemetry_text,
)
from passive.playtest import main as playtest_main


class TelemetryReportTests(unittest.TestCase):
    def test_analyze_only_does_not_write_into_source_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            verify_dir = Path(tmp)
            telemetry = verify_dir / "telemetry.txt"
            telemetry.write_text(
                "[pc_compat][telemetry_meta] pid=7 elapsed_s=1.0 reason=exit flushes=1\n",
                encoding="utf-8",
            )
            before = {path.name: path.read_bytes() for path in verify_dir.iterdir()}

            self.assertEqual(playtest_main(["--analyze-only", str(verify_dir)]), 0)

            after = {path.name: path.read_bytes() for path in verify_dir.iterdir()}
            self.assertEqual(after, before)

    def test_exec_detail_counts_disjoint_timers_once(self):
        telemetry = parse_telemetry_text(
            "[pc_compat][phase_profile_exec] execLists=2 failed=0 "
            "prep=10.00ms nativeDriver=15.00ms retireDestroy=5.00ms "
            "reuseWait=3.00ms mirrorSync=4.00ms uploadSync=1.00ms\n"
            "[pc_compat][phase_profile_exec_detail] nativeCalls=3 "
            "handoff=2.00ms inlineRetire=5.00ms submitFenceWait=3.00ms "
            "submitResidual=4.00ms crossQueue=1.00ms slotUpload=35.00ms "
            "postTrack=4.00ms postValue=3.00ms postDescriptor=2.00ms "
            "postCleanup=6.00ms\n"
        )
        result = _extract_exec_lists_breakdown(
            telemetry, 2, {"total_ms": 90.0, "count": 2}
        )
        self.assertEqual(result["accounted"]["total_ms"], 90.0)
        self.assertEqual(result["unaccounted"]["total_ms"], 0.0)
        self.assertEqual(result["execSubmitResidual"]["total_ms"], 4.0)
        self.assertEqual(result["execSubmitResidual"]["ms_per_3d_frame"], 2.0)
        self.assertEqual(result["execCrossQueue"]["total_ms"], 1.0)
        self.assertEqual(result["execCrossQueue"]["ms_per_3d_frame"], 0.5)
        self.assertEqual(result["execSlotUpload"]["total_ms"], 35.0)
        self.assertEqual(result["execSlotUpload"]["ms_per_3d_frame"], 17.5)
        self.assertEqual(result["execRetireDestroy"]["total_ms"], 5.0)

    def test_legacy_exec_detail_without_cross_queue_or_slot_upload(self):
        telemetry = parse_telemetry_text(
            "[pc_compat][phase_profile_exec] execLists=2 failed=0 "
            "prep=10.00ms nativeDriver=15.00ms retireDestroy=5.00ms\n"
            "[pc_compat][phase_profile_exec_detail] nativeCalls=3 "
            "handoff=2.00ms submitFenceWait=3.00ms submitResidual=40.00ms "
            "postTrack=4.00ms postValue=3.00ms postDescriptor=2.00ms "
            "postCleanup=6.00ms\n"
        )
        result = _extract_exec_lists_breakdown(
            telemetry, 2, {"total_ms": 90.0, "count": 2}
        )
        self.assertIsNone(result["execCrossQueue"])
        self.assertIsNone(result["execSlotUpload"])
        self.assertEqual(result["accounted"]["total_ms"], 90.0)
        self.assertEqual(result["unaccounted"]["total_ms"], 0.0)

    def test_missing_detail_remains_unaccounted(self):
        result = _extract_exec_lists_breakdown(
            {"phase_profile_exec": {"prep_ms": 10.0}}, 1, {"total_ms": 20.0}
        )
        self.assertEqual(result["accounted"]["total_ms"], 10.0)
        self.assertEqual(result["unaccounted"]["total_ms"], 10.0)
        self.assertIsNone(result["execSubmitResidual"])

    def test_empty_sections_fall_back_to_report(self):
        fallback = (
            "[pc_compat][translated_pack_telemetry] csRecorded=21 indSkip=2\n"
            "[pc_compat][translated_gfx_skip_breakdown] rec=3\n"
        )
        result = _extract_translated_stats(
            {"translated_pack_telemetry": {}, "translated_gfx_skip_breakdown": {}},
            fallback,
        )
        self.assertTrue(result["available"])
        self.assertEqual(result["csRecorded"], 21)
        self.assertEqual(result["indSkip"], 2)
        self.assertEqual(result["skip_breakdown"]["rec"], 3)

    def test_fallback_does_not_override_live_stats(self):
        result = _extract_translated_stats(
            {"translated_pack_telemetry": {"csRecorded": 7}},
            "[pc_compat][translated_pack_telemetry] csRecorded=21\n"
            "[pc_compat][translated_gfx_skip_breakdown] rec=3\n",
        )
        self.assertEqual(result["csRecorded"], 7)
        self.assertEqual(result["skip_breakdown"]["rec"], 3)

    def test_descriptor_pool_and_cpu_mirror_telemetry(self):
        telemetry = parse_telemetry_text(
            "[pc_compat][descriptor_pool_telemetry] capacity=262144 peak=198400 "
            "drains=12 oom=3 slices(static=4 dynamic=8) drainTime=14.50ms\n"
            "[pc_compat][cpu_mirror_telemetry] tableSyncs=137021 cbv=208743 srv=668726 "
            "uav=23933 lazy=838894 null=1074 bindlessPages=0 bindlessSlots=13052 ww=0 "
            "resOom=1167 resInv=2 resDir=45 resDyn=137078 poolDrain=1171 "
            "bSweep(ovf=0 frm=7 z=0 inc=157)\n"
        )
        stats = _extract_descriptor_pool_stats(telemetry)
        self.assertTrue(stats["available"])
        self.assertEqual(stats["resOom"], 1167)
        self.assertEqual(stats["poolDrain"], 1171)
        self.assertEqual(stats["resDyn"], 137078)
        self.assertEqual(stats["resDir"], 45)
        self.assertEqual(stats["resInv"], 2)
        self.assertEqual(stats["cpu_mirror_telemetry"]["bSweep"], {"ovf": 0, "frm": 7, "z": 0, "inc": 157})
        self.assertEqual(stats["descriptor_pool_telemetry"]["capacity"], 262144)
        self.assertEqual(stats["descriptor_pool_telemetry"]["peak"], 198400)
        self.assertEqual(stats["descriptor_pool_telemetry"]["slices"], {"static": 4, "dynamic": 8})
        self.assertEqual(stats["descriptor_pool_telemetry"]["drainTime_ms"], 14.5)

        # Optional section absence leaves available=False cleanly.
        self.assertEqual(_extract_descriptor_pool_stats({}), {"available": False})

        # Fallback fills missing section without overriding live cpu_mirror_telemetry.
        live_only_mirror = parse_telemetry_text(
            "[pc_compat][cpu_mirror_telemetry] resOom=5 poolDrain=6 resDyn=100 resDir=10\n"
        )
        merged = _extract_descriptor_pool_stats(
            live_only_mirror,
            fallback_text=(
                "[pc_compat][cpu_mirror_telemetry] resOom=999 poolDrain=999\n"
                "[pc_compat][descriptor_pool_telemetry] capacity=65536 drains=4\n"
            ),
        )
        self.assertEqual(merged["resOom"], 5)
        self.assertEqual(merged["descriptor_pool_telemetry"]["capacity"], 65536)

    def test_translated_3d_diag_and_indirect_clamp_batch_extraction(self):
        telemetry = parse_telemetry_text(
            "[pc_compat][translated_indirect_skip_breakdown] total=577 gPend=11 "
            "exec=566(cs=190 d=372 i=3 m=1 tOom=376) "
            "clampBatch(open=12 add=34 sng=24311 sng1=24300 csOpen=7 csAdd=8) "
            "csBatchBlock(closed=6498 epoch=0 layout=0 other=0 writes=0)\n"
            "[pc_compat][translated_3d_diag] aliasTwinCreated=59 aliasTwinCopied=32723 "
            "aliasTwinSkippedClean=4 cPsoMock=0(null=0 pend=0 drop=0 unreg=0 fail=0) "
            "cPsoNoPlan=0 gNoOvPending=23 gNoOvFailed=0(noSlot=0 noLazy=0) "
            "rootSrvCache(hit=3315 miss=12446 bias=0)\n"
        )
        stats = _extract_translated_stats(telemetry)
        self.assertTrue(stats["available"])
        self.assertEqual(stats["aliasTwinCreated"], 59)
        self.assertEqual(stats["aliasTwinCopied"], 32723)
        self.assertEqual(stats["aliasTwinSkippedClean"], 4)
        self.assertEqual(
            stats["clamp_batch"],
            {"open": 12, "add": 34, "sng": 24311, "sng1": 24300, "csOpen": 7, "csAdd": 8},
        )
        self.assertEqual(stats["indirect_skip_breakdown"]["exec"], 566)
        self.assertEqual(stats["indirect_skip_breakdown"]["exec_detail"]["tOom"], 376)
        self.assertEqual(
            stats["translated_3d_diag"]["rootSrvCache"],
            {"hit": 3315, "miss": 12446, "bias": 0},
        )

    def test_analyze_verify_dir_surfaces_new_metrics_and_preserves_schema(self):
        sample_telemetry = (
            "[pc_compat][telemetry_meta] pid=1234 elapsed_s=10.00 reason=exit flushes=2\n"
            "[pc_compat][phase_profile_ext] execLists=4(100.00ms)\n"
            "[pc_compat][phase_profile_exec] execLists=4 failed=0 "
            "prep=20.00ms nativeDriver=30.00ms retireDestroy=5.00ms\n"
            "[pc_compat][phase_profile_exec_detail] nativeCalls=4 "
            "handoff=5.00ms inlineRetire=5.00ms submitFenceWait=0.00ms "
            "submitResidual=5.00ms crossQueue=5.00ms slotUpload=20.00ms "
            "postTrack=2.50ms postValue=2.50ms postDescriptor=2.50ms postCleanup=2.50ms\n"
            "[pc_compat][descriptor_pool_telemetry] capacity=131072 used=64000 oom=1\n"
            "[pc_compat][cpu_mirror_telemetry] resOom=10 resInv=0 resDir=20 resDyn=300 poolDrain=11\n"
            "[pc_compat][translated_pack_telemetry] loaded=1 entries=100 indSkip=5\n"
            "[pc_compat][translated_indirect_skip_breakdown] total=5 "
            "clampBatch(open=3 add=9 sng=40 sng1=38 csOpen=2 csAdd=6)\n"
            "[pc_compat][translated_3d_diag] aliasTwinCreated=8 aliasTwinCopied=120 aliasTwinSkippedClean=15\n"
            "[pc_compat][frame_stats_all] presents=10 samples=10 dt_median_ms=16.67 dt_p95_ms=20.00 dt_avg_ms=17.00 fps_median=60.0 fps_avg=58.8\n"
            "[pc_compat][frame_stats_3d] frames=4 samples=4 dt_median_ms=25.00 dt_p95_ms=30.00 dt_avg_ms=25.00 fps_median=40.0 fps_avg=40.0 gb_draws_total=400 gb_draws_max=120\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp)
            (vdir / "telemetry.txt").write_text(sample_telemetry, encoding="utf-8")
            report = analyze_verify_dir(vdir, write_report=True)
            saved = json.loads((vdir / "playtest_report.json").read_text(encoding="utf-8"))
            for existing_key in (
                "schema_version",
                "meta",
                "frame_stats_all",
                "frame_stats_3d",
                "phase_profile",
                "exec_lists_breakdown",
                "translated_stats",
                "descriptor_pool_stats",
                "vram_peak",
                "vram_metrics",
            ):
                self.assertIn(existing_key, saved)
            self.assertEqual(saved["exec_lists_breakdown"]["accounted"]["total_ms"], 100.0)
            self.assertEqual(saved["exec_lists_breakdown"]["unaccounted"]["total_ms"], 0.0)
            self.assertEqual(saved["exec_lists_breakdown"]["execCrossQueue"]["total_ms"], 5.0)
            self.assertEqual(saved["exec_lists_breakdown"]["execSlotUpload"]["total_ms"], 20.0)
            self.assertEqual(saved["descriptor_pool_stats"]["resOom"], 10)
            self.assertEqual(saved["descriptor_pool_stats"]["poolDrain"], 11)
            self.assertEqual(saved["descriptor_pool_stats"]["resDyn"], 300)
            self.assertEqual(saved["descriptor_pool_stats"]["resDir"], 20)
            self.assertEqual(saved["descriptor_pool_stats"]["descriptor_pool_telemetry"]["capacity"], 131072)
            self.assertEqual(saved["translated_stats"]["aliasTwinCopied"], 120)
            self.assertEqual(saved["translated_stats"]["aliasTwinSkippedClean"], 15)
            self.assertEqual(saved["translated_stats"]["clamp_batch"]["csAdd"], 6)

            rendered = format_console_report(report)
            self.assertIn("execCrossQueue", rendered)
            self.assertIn("execSlotUpload", rendered)
            self.assertIn("TR_CLAMP : open=3 | add=9 | sng=40 | sng1=38 | csOpen=2 | csAdd=6", rendered)
            self.assertIn("TR_3DDIAG: aliasTwinCreated=8 | aliasTwinCopied=120 | aliasTwinSkippedClean=15", rendered)
            self.assertIn("CPU_MIRR : resOom=10 | poolDrain=11 | resDyn=300 | resDir=20 | resInv=0", rendered)
            self.assertIn("DESC_POOL: capacity=131,072 | used=64,000 | oom=1", rendered)


if __name__ == "__main__":
    unittest.main()
