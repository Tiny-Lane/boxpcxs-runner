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
    def test_current_and_archived_timelines_report_the_same_frames_and_memory(self):
        previous = "[pc_compat][frame_stats_3d] frames=5 gb_draws_total=10\n"
        latest = "[pc_compat][frame_stats_3d] frames=15 gb_draws_total=30\n"
        reports = []
        for current in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                directory = Path(tmp)
                (directory / "telemetry.txt").write_text(latest, encoding="utf-8")
                snapshots = []
                for elapsed_ms, raw in ((2000, previous), (3000, latest)):
                    if current:
                        record = {"elapsed_ms": elapsed_ms, "source": "telemetry.txt", "text": raw}
                    else:
                        record = {"wall_elapsed_s": elapsed_ms / 1000, "telemetry": parse_telemetry_text(raw)}
                    snapshots.append(json.dumps({"phase": "3d_cutscene", **record}) + "\n")
                (directory / "telemetry_timeline.jsonl").write_text("".join(snapshots), encoding="utf-8")

                if current:
                    memory = {"elapsed_ms": 3000, "private_bytes": 8 * 1024**2,
                              "working_set_bytes": 4 * 1024**2, "lifetime_peak_working_set_bytes": 5 * 1024**2}
                else:
                    memory = {"wall_elapsed_s": 3, "private_commit_mb": 8.0,
                              "working_set_mb": 4.0, "lifetime_peak_working_set_mb": 5.0}
                (directory / "process_memory_timeline.jsonl").write_text(
                    json.dumps({"pid": 7, "phase": "3d_cutscene", **memory}) + "\n{", encoding="utf-8",
                )
                reports.append(analyze_verify_dir(directory, write_report=False))

        self.assertEqual(reports[0]["segments_3d"], reports[1]["segments_3d"])
        self.assertEqual(reports[0]["process_memory"], reports[1]["process_memory"])
        self.assertEqual(reports[1]["segments_3d"]["segments"]["phase:3d_cutscene"]["frames"], 10)
        self.assertEqual(reports[1]["process_memory"]["sampled_peak_3d"]["private_commit_mb"], 8.0)
        self.assertIn("PROC_MEM : samples=1 | peakPrivate=8.0MiB | peakWS=4.0MiB",
                      format_console_report(reports[1]))

    def test_size_pairs_and_disabled_phase_profile(self):
        telemetry = (
            "[pc_compat][telemetry_meta] phase_profile_enabled=0\n"
            "[pc_compat][phase_profile_ext] execLists=4(0.00ms)\n"
            "[pc_compat][phase_profile_exec_detail] handoff=0.00ms\n"
            "[pc_compat][vram_snapshot] dxgiLocal=505.6/9208.0MB\n"
            "[pc_compat][a06] texStore(kept=455/164.9MB) pollTrim=540/7643.8MB other=1/2MB\n"
        )
        parsed = parse_telemetry_text(telemetry)
        self.assertEqual(parsed["vram_snapshot"]["dxgiLocal_budget_mb"], 9208.0)
        self.assertEqual(parsed["a06"]["texStore"], {"kept": {"count": 455, "mb": 164.9}})
        self.assertEqual(parsed["a06"]["pollTrim"], {"count": 540, "mb": 7643.8})
        self.assertEqual(parsed["a06"]["other"], "1/2MB")
        self.assertNotIn("pollTrim_budget_mb", parsed["a06"])
        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp)
            (vdir / "telemetry.txt").write_text(telemetry, encoding="utf-8")
            report = analyze_verify_dir(vdir, write_report=False)
        self.assertEqual(report["phase_profile"], {})
        self.assertEqual(report["exec_lists_breakdown"], {})
        rendered = format_console_report(report)
        self.assertIn("PHASE PROFILE: instrumentation disabled", rendered)
        self.assertNotIn("EXEC_LISTS SUB-BREAKDOWN", rendered)

    def test_device_failure_sidecars_preserve_crash_and_reclassify_timeout(self):
        marker = (
            "[pc_compat][device_removed] op=QueueDependency hr=0x887A0005 "
            "reason=0x887A0006(DXGI_ERROR_DEVICE_HUNG)"
        )
        for source in ("device_removed_trap.txt", "telemetry.txt.device_fail.txt", "telemetry.txt"):
            for process, status in (
                ("PROCESS_EXIT code=0x80000003 (2147483651)\nSUMMARY exit 2147483651\n", "crashed"),
                ("[TIMEOUT]\n", "gpu_device_failure"),
            ):
                with self.subTest(source=source, status=status), tempfile.TemporaryDirectory() as tmp:
                    verify_dir = Path(tmp)
                    (verify_dir / "report.txt").write_text(process, encoding="utf-8")
                    (verify_dir / source).write_text(marker + "\n", encoding="utf-8")
                    meta = analyze_verify_dir(verify_dir, write_report=False)["meta"]
                    self.assertEqual(meta["exit_status"], status)
                    self.assertEqual(meta["gpu_device_failure"], marker)

    def test_device_failure_requires_exact_runtime_marker_and_failure_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            verify_dir = Path(tmp)
            (verify_dir / "report.txt").write_text("[TIMEOUT]\n", encoding="utf-8")
            (verify_dir / "device_removed_trap.txt").write_text(
                "[pc_compat][queue_diag] hr=0x887A0006\n"
                "[pc_compat][device_removed] op=Probe hr=0x00000000 reason=0x00000000\n"
                "[pc_compat][device_fail] method=Probe hr=0x80070057 devRemoved=0x00000000\n",
                encoding="utf-8",
            )
            meta = analyze_verify_dir(verify_dir, write_report=False)["meta"]
            self.assertEqual(meta["exit_status"], "timeout_ok")
            self.assertIsNone(meta["gpu_device_failure"])

    def test_requested_stop_is_distinct_from_unexpected_exit(self):
        for report, status, crashed in (
            ("PROCESS_STOP_REQUESTED\nSUMMARY Stopped (no-debugger), elapsed 12ms, exit 0\n", "stopped", False),
            ("PROCESS_STOP_REQUESTED\nPROCESS_STOP_FORCED\nSUMMARY Stopped (no-debugger), elapsed 12ms, exit 1223\n", "stopped_forced", False),
            ("SUMMARY exit 0x80000003\n", "crashed", True),
            ("PROCESS_STOP_REQUESTED\nSUMMARY Stopped, elapsed 12ms, exit 5\n", "crashed", True),
        ):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "report.txt").write_text(report, encoding="utf-8")
                meta = analyze_verify_dir(Path(tmp), write_report=False)["meta"]
                self.assertEqual((meta["exit_status"], meta["crashed"]), (status, crashed))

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
            "submitResidual=4.00ms crossQueue=1.00ms slotUpload=1.00ms umaPrologue=34.00ms "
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
        self.assertEqual(result["execSlotUpload"]["total_ms"], 1.0)
        self.assertEqual(result["execSlotUpload"]["ms_per_3d_frame"], 0.5)
        self.assertEqual(result["execUmaPrologue"]["total_ms"], 34.0)
        self.assertEqual(result["execUmaPrologue"]["ms_per_3d_frame"], 17.0)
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
        self.assertIsNone(result["execUmaPrologue"])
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

    def test_nested_groups_multi_heap_and_stage5_metrics(self):
        sample = (
            "[pc_compat][phase_profile] closes=100 computeDispatches=1000 compute=500.00ms\n"
            "[pc_compat][compute_subphase] udResolve=50.00ms tblUma=200.00ms matDirty=100.00ms slotMem=25.00ms\n"
            "[pc_compat][uma_buffer_refresh] calls=500 defSync=10(12.50MB) "
            "skip(roClean=999 hash=42) opt(gpuProm=1 pieceDiff=20(30.25MB) lazy=0/0) "
            "tbl(scans=80 bufSrvs=160) tableOpt(memo=70 dedup=10 spans=5)\n"
            "[pc_compat][translated_pack_telemetry] csRecorded=1000 "
            "csSkip(heap=0 ud=2[c=1 tu=1 tr=0 th=0 tl=0] rd=0)\n"
            "[pc_compat][descriptor_pool_telemetry] heapId=1 capacity=262144 used=100000\n"
            "[pc_compat][descriptor_pool_telemetry] heapId=2 capacity=2048 used=512\n"
            "[pc_compat][arena_refresh_telemetry] initialRead4k=100 existingRead4k=50 "
            "journal(ok=12 fail=3 clean=4) submitJournal(ok=5 fail=1 clean=2) us(read=1000 sync=200)\n"
            "[pc_compat][raw_descriptor_work] srvStaged=400 matHistoryHit=300 matDecode=120 matVisit=110\n"
            "[pc_compat][compute_prewarm] queued=50 ready=50 failed=0\n"
            "[pc_compat][graphics_prewarm] queued=80 ready=79 stale=1 failed=0\n"
            "[pc_compat][frame_stats_3d_wait] frames_3d=10 gpu_frame_avg_ms=12.50 gpu_active_avg_ms=8.25 gpu_busy_pct=66.0\n"
        )
        parsed = parse_telemetry_text(sample)
        self.assertEqual(parsed["uma_buffer_refresh"]["defSync"], {"count": 10, "mb": 12.5})
        self.assertEqual(parsed["uma_buffer_refresh"]["opt"]["pieceDiff"], {"count": 20, "mb": 30.25})
        self.assertEqual(parsed["uma_buffer_refresh"]["opt"]["gpuProm"], 1)
        self.assertEqual(parsed["translated_pack_telemetry"]["csSkip"]["ud"], 2)
        self.assertEqual(parsed["translated_pack_telemetry"]["csSkip"]["ud_detail"]["c"], 1)
        self.assertEqual(parsed["descriptor_pool_telemetry"]["capacity"], 262144)
        self.assertEqual(len(parsed["descriptor_pool_heaps"]), 2)

        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp)
            (vdir / "telemetry.txt").write_text(sample, encoding="utf-8")
            rep = analyze_verify_dir(vdir, write_report=False)
            self.assertEqual(rep["phase_profile"]["compute_us_per_dispatch"], 500.0)
            self.assertEqual(rep["phase_profile"]["compute_subphase"]["tblUma"]["total_ms"], 200.0)
            self.assertEqual(rep["arena_refresh_telemetry"]["journal"]["ok"], 12)
            self.assertEqual(rep["pso_prewarm"]["graphics_prewarm"]["stale"], 1)
            rendered = format_console_report(rep)
            self.assertIn("CS_SUBPH :", rendered)
            self.assertIn("UMA_BUF  :", rendered)
            self.assertIn("ARENA_REF:", rendered)
            self.assertIn("RAW_DESC :", rendered)
            self.assertIn("PREWARM  :", rendered)
            self.assertIn("gpuBusy=66.0%", rendered)


if __name__ == "__main__":
    unittest.main()
