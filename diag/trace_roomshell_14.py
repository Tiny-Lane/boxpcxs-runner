#!/usr/bin/env python3
"""Object-verified 10-stage data chain tracer & verifier for tw2_01_prn1b_roomshell_14.

Anchors strictly on verified archive ground truth from:
  boxpcxs/cache/p0-scene-20261206/dorm09-opening-geometry.json
  Entity 5: tw2_01_prn1b_roomshell_14 (Archetype 0x675a8530, MLO 0x93105f36, Room 11 0x4a7ac269)
    - Geometry 2 (Main Wall, preset 0xb217b263): Meshlet 0, 1
    - Geometry 1 (Floor,     preset 0x77d8ab27): Meshlet 0, 1, 3, 4

Traces Stages (a) through (j):
  (a) Asset loading           (live title VA scan + exact SHA-256 & meshlet header verification)
  (b) GPU resource contents   (title VA / size / UMA refresh & GpuWritten protection correlation)
  (c) Instance registration   (live VA pointer refs + PackInstances CPU vs GPU verification)
  (d) Portal visibility       (Dorm09 Room 11 camera bounds + portal 24/25/66 + scissor rects)
  (e) Culling inputs/outputs  (BatchCull/Pack scopes + selective UAV readback skip accounting)
  (f) Compact instance list   (compact-list descriptors + table1 slot2 VB/meshlet correlation)
  (g) Indirect arguments      (input-x vs native-xyz, clamping, arg-title/offset)
  (h) Mesh Shader IO          (ms/ps hashes, invocations, primitives, root SRV / table slots)
  (i) Rasterization           (c-invocations, c-primitives, ps-invocations, viewport/scissor/DSV)
  (j) Depth/GBuffer & Screen  (3D reversed-Z projection of G2 M0,1 & G1 M0,1,3,4 onto s0..s3 + color2)
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import struct
import sys
import time
from typing import Any

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore

# Verified ground-truth fingerprints from boxpcxs/cache/p0-scene-20261206/dorm09-opening-geometry.json
ROOMSHELL_14_TRUTH: dict[str, Any] = {
    "entity": 5,
    "name": "tw2_01_prn1b_roomshell_14",
    "archetype_hash": 0x675A8530,
    "mlo_placement": 781,
    "mlo_archetype": 0x93105F36,
    "room_index": 11,
    "room_hash": 0x4A7AC269,
    "room_bounds": (
        (-2756.800537109375, -2920.1047353744507, 11.351499693300866),
        (-2749.461675643921, -2914.407475590706, 14.007259607315063),
    ),
    "world_pos": (-2755.880615234375, -2918.0480954647064, 12.701599717140198),
    "geometries": {
        "geom2_main_wall": {
            "geometry_index": 2,
            "material_index": 2,
            "shader_preset_hash": 0xB217B263,
            "meshlet_count": 7,
            "target_meshlets": [0, 1],
            "vb_byte_length": 21836,
            "vb_quantization_header_hex": "00806bbf00a003c000d0acbf0200000002d8ea340150b634aaf82938",
            "vb_sha256": "169f1e6382ab9f1384cfa14797ed02879b1198333cb01428062e7b0916ac4fa9",
            "meshlet_header_dwords": [0x80000007, 0x00000319, 0x00000291],
            "meshlet_encoded_byte_length": 4610,
            "meshlet_encoded_sha256": "b4dce507ddc00474cd8fcc8a58988675294d75252d6b08b178c51f197ff37780",
            "meshlet_descriptor_first_dwords": [
                0x450E3FE2, 0x44083FFD, 0x442D3FDC, 0x3EA23FD5,
                0x44D5317F, 0x38453FD4, 0x3BD01AA7,
            ],
            "planes": {
                "door_side_lower_x_M0": {
                    "axis": "y",
                    "const": -2920.0296,
                    "u_range": (-2756.80043, -2754.1208),
                    "v_range": (11.3515, 13.64135),
                    "meshlets": [0],
                },
                "door_side_higher_x_M0_M1": {
                    "axis": "y",
                    "const": -2920.0296,
                    "u_range": (-2752.84062, -2749.55047),
                    "v_range": (11.3515, 13.64135),
                    "meshlets": [0, 1],
                },
                "main_wall_full": {
                    "axis": "y",
                    "const": -2920.0296,
                    "u_range": (-2756.80043, -2749.55047),
                    "v_range": (11.3515, 13.64135),
                    "meshlets": [0, 1],
                },
            },
        },
        "geom1_floor": {
            "geometry_index": 1,
            "material_index": 1,
            "shader_preset_hash": 0x77D8AB27,
            "meshlet_count": 6,
            "target_meshlets": [0, 1, 3, 4],
            "vb_byte_length": 13556,
            "vb_quantization_header_hex": "00806bbf00a003c000d0acbf0200000002d8ea340150b634aaf82938",
            "vb_sha256": "d8a5ca0dfb3650fc5ec130d1de8da1c908ab02755d35a1f68b8e09527459f910",
            "meshlet_header_dwords": [0x80000006, 0x0000028D, 0x000001CE],
            "meshlet_encoded_byte_length": 3644,
            "meshlet_encoded_sha256": "69ccab1e591a22901c1ea0d69c7bfb888521e2c9496b6afd94144dbd976c6c0b",
            "meshlet_descriptor_first_dwords": [
                0x41473FD7, 0x42763FD7, 0x440A3FDB, 0x40BA3FD5,
                0x44843FDF, 0x39F5060B,
            ],
            "planes": {
                "floor_in_front_of_blue_door_M0_1_3_4": {
                    "axis": "z",
                    "const": 11.3515,
                    "u_range": (-2754.6208, -2752.34062),
                    "v_range": (-2920.10425, -2917.60425),
                    "meshlets": [0, 1, 3, 4],
                },
                "room_floor_full": {
                    "axis": "z",
                    "const": 11.3515,
                    "u_range": (-2756.80053, -2749.55047),
                    "v_range": (-2920.10425, -2914.49536),
                    "meshlets": [0, 1, 2, 3, 4, 5],
                },
            },
        },
    },
}

VERIFIED_PE_TIMESTAMP = 0x6AF783D4
VERIFIED_PE_SIZE_OF_IMAGE = 0x0B06D000
CAMERA_SELECTORS_RVA = 0xA210D10
CAMERA_RECORDS_RVA = 0xA94BBB0


class MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wintypes.DWORD),
        ("PartitionId", wintypes.WORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD),
        ("Type", wintypes.DWORD),
    ]


MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000
MEM_MAPPED = 0x40000
PAGE_GUARD = 0x100
PAGE_NOACCESS = 0x01
PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400
STILL_ACTIVE = 259


def _open_kernel32() -> ctypes.WinDLL:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.VirtualQueryEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.POINTER(MEMORY_BASIC_INFORMATION),
        ctypes.c_size_t,
    ]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    k32.ReadProcessMemory.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    k32.ReadProcessMemory.restype = wintypes.BOOL
    return k32


def _process_alive(k32: ctypes.WinDLL, handle: int) -> bool:
    code = wintypes.DWORD(0)
    if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
        return False
    return code.value == STILL_ACTIVE


def _rpm(k32: ctypes.WinDLL, handle: int, addr: int, size: int) -> bytes | None:
    buf = ctypes.create_string_buffer(size)
    got = ctypes.c_size_t()
    ok = k32.ReadProcessMemory(handle, ctypes.c_void_p(addr), buf, size, ctypes.byref(got))
    if not ok or got.value != size:
        return None
    return buf.raw


def _try_read_pid_and_base(run_dir: Path | None, pid: int | None, base: int | None) -> tuple[int | None, int | None]:
    if pid is None and run_dir is not None:
        proc_log = run_dir / "process_memory_timeline.jsonl"
        if proc_log.exists():
            for line in proc_log.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                    if "pid" in row and int(row["pid"]) > 0:
                        pid = int(row["pid"])
                        break
                except (ValueError, TypeError, KeyError):
                    continue
        if pid is None:
            for fname in ("launcher_stdout.txt", "telemetry.txt", "report.txt"):
                p = run_dir / fname
                if not p.exists():
                    continue
                txt = p.read_text(encoding="utf-8", errors="ignore")
                m = re.search(r"\bpid=(\d+)\b", txt, re.I)
                if m and int(m.group(1)) > 0:
                    pid = int(m.group(1))
                    break
    if base is None and run_dir is not None:
        launcher = run_dir / "launcher_stdout.txt"
        if launcher.exists():
            m = re.search(
                r"^HOST_TITLE_ENTRY base=(?:0x)?([0-9a-f]+)\b",
                launcher.read_text(encoding="utf-8", errors="ignore"),
                re.I | re.M,
            )
            if m:
                base = int(m.group(1), 16)
    return pid, base


def _discover_pid_and_base(
    run_dir: Path | None,
    pid: int | None,
    base: int | None,
    wait_pid_seconds: float = 180.0,
) -> tuple[int, int | None]:
    deadline = time.monotonic() + max(0.0, wait_pid_seconds)
    while True:
        cur_pid, cur_base = _try_read_pid_and_base(run_dir, pid, base)
        if cur_pid is not None:
            return cur_pid, cur_base
        if time.monotonic() >= deadline:
            break
        time.sleep(0.5)
    raise SystemExit(
        f"Unable to determine target PID after waiting {wait_pid_seconds:.1f}s; "
        "pass --pid or --run with process_memory_timeline.jsonl"
    )


def _read_live_cameras(k32: ctypes.WinDLL, handle: int, title_base: int) -> list[dict[str, Any]]:
    hdr = _rpm(k32, handle, title_base, 4096)
    if not hdr or hdr[:2] != b"MZ":
        return []
    pe = struct.unpack_from("<I", hdr, 0x3C)[0]
    if pe + 84 > len(hdr) or hdr[pe : pe + 4] != b"PE\0\0":
        return []
    ts = struct.unpack_from("<I", hdr, pe + 8)[0]
    sz = struct.unpack_from("<I", hdr, pe + 24 + 56)[0]
    if ts != VERIFIED_PE_TIMESTAMP or sz != VERIFIED_PE_SIZE_OF_IMAGE:
        return []
    sel = _rpm(k32, handle, title_base + CAMERA_SELECTORS_RVA, 8)
    recs = _rpm(k32, handle, title_base + CAMERA_RECORDS_RVA, 16 * 0x730)
    if not sel or not recs or _rpm(k32, handle, title_base + CAMERA_SELECTORS_RVA, 8) != sel:
        return []
    out: list[dict[str, Any]] = []
    for idx in sorted(set(struct.unpack_from("<2i", sel))):
        if not 0 <= idx < 16:
            continue
        mat = list(struct.unpack_from("<16f", recs, idx * 0x730 + 0xC0))
        persp = list(struct.unpack_from("<4f", recs, idx * 0x730 + 0x6D0))
        if all(math.isfinite(x) for x in mat + persp):
            out.append({"index": idx, "matrix": mat, "perspective": persp})
    return out


def _is_near_dorm09_room11(pos: list[float] | tuple[float, float, float], pad: float = 4.0) -> bool:
    lo, hi = ROOMSHELL_14_TRUTH["room_bounds"]
    return (
        lo[0] - pad <= pos[0] <= hi[0] + pad
        and lo[1] - pad <= pos[1] <= hi[1] + pad
        and lo[2] - pad <= pos[2] <= hi[2] + pad
    )


def _scan_process_for_roomshell_14(k32: ctypes.WinDLL, handle: int) -> dict[str, Any]:
    """Scan readable committed process regions for exact roomshell_14 G1 & G2 VB + meshlet buffers."""
    needles: dict[str, bytes] = {}
    for gname, ginfo in ROOMSHELL_14_TRUTH["geometries"].items():
        needles[f"{gname}_meshlet"] = struct.pack("<3I", *ginfo["meshlet_header_dwords"])
    vb_quant = bytes.fromhex(ROOMSHELL_14_TRUTH["geometries"]["geom2_main_wall"]["vb_quantization_header_hex"])

    found: dict[str, list[dict[str, Any]]] = {
        "geom2_main_wall_meshlet": [],
        "geom2_main_wall_vb": [],
        "geom1_floor_meshlet": [],
        "geom1_floor_vb": [],
    }
    regions_scanned = 0
    bytes_scanned = 0
    chunk_size = 4 * 1024 * 1024
    overlap = 32768
    addr = 0x10000
    max_addr = 0x7FFFFFFFFFFF
    mbi = MEMORY_BASIC_INFORMATION()
    mbi_size = ctypes.sizeof(mbi)

    while addr < max_addr:
        res = k32.VirtualQueryEx(handle, ctypes.c_void_p(addr), ctypes.byref(mbi), mbi_size)
        if res == 0:
            break
        rbase = int(mbi.BaseAddress or 0)
        rsize = int(mbi.RegionSize)
        next_addr = rbase + rsize
        if next_addr <= addr:
            break
        addr = next_addr

        if mbi.State != MEM_COMMIT:
            continue
        if mbi.Type not in (MEM_MAPPED, MEM_PRIVATE):
            continue
        prot = mbi.Protect
        if (prot & PAGE_GUARD) or (prot & PAGE_NOACCESS) or (prot & 0xFF) == 0:
            continue
        # Only scan readable pages (R, RW, RX, RWX, WC)
        if (prot & 0xFF) not in (0x02, 0x04, 0x08, 0x20, 0x40, 0x80):
            continue

        regions_scanned += 1
        off = 0
        while off < rsize:
            take = min(chunk_size, rsize - off)
            data = _rpm(k32, handle, rbase + off, take)
            if data is None:
                off += take
                continue
            bytes_scanned += len(data)
            base_va = rbase + off

            # Search meshlet headers first (12-byte unique signatures)
            for gname, ginfo in ROOMSHELL_14_TRUTH["geometries"].items():
                sig = needles[f"{gname}_meshlet"]
                pos = 0
                while True:
                    idx = data.find(sig, pos)
                    if idx < 0:
                        break
                    pos = idx + 4
                    cand_va = base_va + idx
                    ml_len = ginfo["meshlet_encoded_byte_length"]
                    blob = data[idx : idx + ml_len] if idx + ml_len <= len(data) else _rpm(k32, handle, cand_va, ml_len)
                    if not blob or len(blob) != ml_len:
                        continue
                    sha = hashlib.sha256(blob).hexdigest()
                    if sha == ginfo["meshlet_encoded_sha256"]:
                        # Verify descriptor first dwords for target meshlets
                        desc_checks = {}
                        for mi in ginfo["target_meshlets"]:
                            exp_dw = ginfo["meshlet_descriptor_first_dwords"][mi]
                            exp_bytes = struct.pack("<I", exp_dw)
                            desc_checks[str(mi)] = {
                                "expected_first_dword": f"0x{exp_dw:08x}",
                                "present_in_buffer": exp_bytes in blob,
                            }
                        found[f"{gname}_meshlet"].append({
                            "va": f"0x{cand_va:x}",
                            "va_int": cand_va,
                            "bytes": ml_len,
                            "sha256": sha,
                            "mem_type": "MEM_MAPPED" if mbi.Type == MEM_MAPPED else "MEM_PRIVATE",
                            "protect": f"0x{prot:x}",
                            "target_meshlets_verified": desc_checks,
                        })

            # Search shared VB quantization header -> verify exact G2 / G1 VB SHA-256
            pos = 0
            while True:
                idx = data.find(vb_quant, pos)
                if idx < 0:
                    break
                pos = idx + 4
                # Quantization header is inside the VB stream; check candidate starts around idx
                # In RAGE quantized VB, quantization header sits at byte offset 96 (0x60)
                # (confirmed in ms_G1_Depth/ms_G2_Depth RawBufferLoad offsets 96..123); check common offsets too.
                for back in (96, 0, 4, 8, 12, 16, 20, 24, 32, 48, 64, 80, 112, 128):
                    if idx < back:
                        continue
                    cand_va = base_va + idx - back
                    for gname, ginfo in ROOMSHELL_14_TRUTH["geometries"].items():
                        vlen = ginfo["vb_byte_length"]
                        s0 = idx - back
                        blob = data[s0 : s0 + vlen] if s0 + vlen <= len(data) else _rpm(k32, handle, cand_va, vlen)
                        if not blob or len(blob) != vlen:
                            continue
                        sha = hashlib.sha256(blob).hexdigest()
                        if sha == ginfo["vb_sha256"]:
                            entry = {
                                "va": f"0x{cand_va:x}",
                                "va_int": cand_va,
                                "bytes": vlen,
                                "sha256": sha,
                                "quant_header_offset": back,
                                "mem_type": "MEM_MAPPED" if mbi.Type == MEM_MAPPED else "MEM_PRIVATE",
                                "protect": f"0x{prot:x}",
                            }
                            if not any(e["va_int"] == cand_va for e in found[f"{gname}_vb"]):
                                found[f"{gname}_vb"].append(entry)

            if off + take >= rsize:
                break
            off += max(chunk_size - overlap, 4096)

    # Stage (c) pointer reference check: look for 64-bit references to discovered VAs in MEM_PRIVATE heaps
    target_vas = {
        e["va_int"]: k
        for k, lst in found.items()
        for e in lst
    }
    ptr_refs: dict[str, list[str]] = {k: [] for k in found}
    if target_vas:
        packed_targets = {struct.pack("<Q", va): (va, label) for va, label in target_vas.items()}
        addr = 0x10000
        while addr < max_addr:
            res = k32.VirtualQueryEx(handle, ctypes.c_void_p(addr), ctypes.byref(mbi), mbi_size)
            if res == 0:
                break
            rbase = int(mbi.BaseAddress or 0)
            rsize = int(mbi.RegionSize)
            next_addr = rbase + rsize
            if next_addr <= addr:
                break
            addr = next_addr
            if mbi.State != MEM_COMMIT or mbi.Type != MEM_PRIVATE:
                continue
            prot = mbi.Protect
            if (prot & PAGE_GUARD) or (prot & PAGE_NOACCESS) or (prot & 0xFF) not in (0x02, 0x04, 0x08):
                continue
            off = 0
            while off < rsize:
                take = min(chunk_size, rsize - off)
                data = _rpm(k32, handle, rbase + off, take)
                if data:
                    for needle, (va, label) in packed_targets.items():
                        p = 0
                        while len(ptr_refs[label]) < 16:
                            idx = data.find(needle, p)
                            if idx < 0:
                                break
                            p = idx + 8
                            ptr_refs[label].append(f"0x{rbase + off + idx:x}")
                off += take

    return {
        "utc": datetime.now(timezone.utc).isoformat(),
        "regions_scanned": regions_scanned,
        "bytes_scanned": bytes_scanned,
        "matches": found,
        "pointer_references_private_heap": ptr_refs,
    }


def _write_json_atomic(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    tmp.replace(path)


def cmd_live_scan(args: argparse.Namespace) -> int:
    run_dir = Path(args.run) if args.run else None
    wait_s = getattr(args, "wait_pid_seconds", 180.0)
    pid, base = _discover_pid_and_base(
        run_dir, args.pid, int(args.base, 0) if args.base else None, wait_pid_seconds=wait_s
    )
    k32 = _open_kernel32()
    handle = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    out_path = Path(args.out) if args.out else ((run_dir / "live_roomshell_14.json") if run_dir else Path("live_roomshell_14.json"))
    cam_out_path = (run_dir / "live_roomshell_cameras.jsonl") if run_dir else out_path.with_name("live_roomshell_cameras.jsonl")
    try:
        deadline = time.monotonic() + args.duration
        result: dict[str, Any] = {
            "target": ROOMSHELL_14_TRUTH["name"],
            "archetype": f"0x{ROOMSHELL_14_TRUTH['archetype_hash']:08x}",
            "pid": pid,
            "title_base": f"0x{base:x}" if base is not None else None,
            "samples": [],
        }
        while True:
            if not _process_alive(k32, handle):
                print(f"[live-scan] target pid={pid} exited; finalizing {len(result['samples'])} samples", flush=True)
                break
            if base is None and run_dir is not None:
                _, discovered_base = _try_read_pid_and_base(run_dir, pid, None)
                if discovered_base is not None:
                    base = discovered_base
                    result["title_base"] = f"0x{base:x}"
            cams = _read_live_cameras(k32, handle, base) if base is not None else []
            in_room = any(_is_near_dorm09_room11(v["matrix"][12:15]) for v in cams)
            scan = _scan_process_for_roomshell_14(k32, handle)
            scan["cameras"] = cams
            scan["camera_near_dorm09_room11"] = in_room
            result["samples"].append(scan)
            _write_json_atomic(out_path, result)
            if cams:
                with cam_out_path.open("a", encoding="utf-8") as cf:
                    cf.write(json.dumps({"utc": scan["utc"], "pid": pid, "views": cams}) + "\n")
            have_all = all(len(scan["matches"][k]) > 0 for k in scan["matches"])
            min_samples = 1 if args.once else max(1, getattr(args, "min_samples", 3))
            print(
                f"[live-scan] sample={len(result['samples'])}/{min_samples} pid={pid} base={result['title_base']} utc={scan['utc']} in_room11={in_room} "
                + " ".join(f"{k}={len(v)}" for k, v in scan["matches"].items()),
                flush=True,
            )
            if args.once or (len(result["samples"]) >= min_samples and have_all and (in_room or not args.wait_room)) or time.monotonic() >= deadline:
                break
            time.sleep(args.interval)
        _write_json_atomic(out_path, result)
        print(f"Wrote {out_path}", flush=True)
        return 0
    finally:
        k32.CloseHandle(handle)


def _parse_kv(line: str) -> tuple[str, dict[str, str]]:
    parts = line.strip().split()
    if not parts:
        return "", {}
    tag = parts[0]
    kv: dict[str, str] = {}
    for tok in parts[1:]:
        if "=" in tok:
            k, v = tok.split("=", 1)
            kv[k] = v
    return tag, kv


def _project_plane_on_gbuffer(
    camera_view: dict[str, Any],
    plane_spec: dict[str, Any],
    depth: Any,
    rt0: Any | None,
    color_bmp: Any | None,
    width: int = 1280,
    height: int = 720,
    grid_n: int = 240,
) -> dict[str, Any]:
    if np is None:
        return {"error": "numpy not installed"}
    m = np.array(camera_view["matrix"], dtype=np.float64).reshape(4, 4)
    R = m[:3, :3]
    pos = m[3, :3]
    near, far, fov_deg, aspect = camera_view["perspective"]
    tan_half_y = math.tan(math.radians(fov_deg) * 0.5)
    tan_half_x = tan_half_y * aspect

    u = np.linspace(plane_spec["u_range"][0], plane_spec["u_range"][1], grid_n)
    v = np.linspace(plane_spec["v_range"][0], plane_spec["v_range"][1], grid_n)
    UU, VV = np.meshgrid(u, v)
    cval = np.full(UU.size, plane_spec["const"], dtype=np.float64)
    if plane_spec["axis"] == "y":
        pts = np.stack([UU.ravel(), cval, VV.ravel()], axis=1)
    else:
        pts = np.stack([UU.ravel(), VV.ravel(), cval], axis=1)

    d = pts - pos
    c = d @ R.T
    dist = -c[:, 2]
    valid = dist > near
    if not np.any(valid):
        return {"projected_samples": 0, "meshlets": plane_spec["meshlets"]}
    c = c[valid]
    dist = dist[valid]
    ndc_x = c[:, 0] / (dist * tan_half_x)
    ndc_y = c[:, 1] / (dist * tan_half_y)
    z_rev = (near * far / (far - near)) / dist - near / (far - near)
    px = np.floor((ndc_x * 0.5 + 0.5) * width).astype(int)
    py = np.floor((0.5 - ndc_y * 0.5) * height).astype(int)
    inb = (px >= 0) & (px < width) & (py >= 0) & (py < height)
    px, py, z_rev = px[inb], py[inb], z_rev[inb]
    if len(px) == 0:
        return {"projected_samples": 0, "meshlets": plane_spec["meshlets"]}

    obs = depth[py, px]
    err = obs - z_rev
    out: dict[str, Any] = {
        "meshlets": plane_spec["meshlets"],
        "projected_samples": int(len(px)),
        "depth_nonzero": int((obs > 0.0).sum()),
        "within_0_001": int((np.abs(err) < 0.001).sum()),
        "within_0_005": int((np.abs(err) < 0.005).sum()),
        "observed_nearer_0_001": int((err > 0.001).sum()),
        "observed_farther_0_001": int((err < -0.001).sum()),
        "median_depth_error": round(float(np.median(err)), 6),
        "screen_bbox": [int(px.min()), int(py.min()), int(px.max()), int(py.max())],
    }
    if rt0 is not None:
        rgb = rt0[py, px, :3]
        nb_mask = rgb.max(axis=1) > 0
        out["rt0_nonblack"] = int(nb_mask.sum())
        if out["rt0_nonblack"] > 0:
            nb_rgb = rgb[nb_mask].astype(np.float32)
            luma = nb_rgb.mean(axis=1)
            out["rt0_mean_rgb"] = [round(float(nb_rgb[:, c].mean()), 2) for c in range(3)]
            out["rt0_std_luma"] = round(float(luma.std()), 2)
            out["rt0_flat_grey_suspected"] = bool(out["rt0_nonblack"] >= 200 and float(luma.std()) < 2.0)
    if color_bmp is not None:
        ch, cw = color_bmp.shape[:2]
        cpx = np.clip((px * cw) // width, 0, cw - 1)
        cpy = np.clip((py * ch) // height, 0, ch - 1)
        crgb = color_bmp[cpy, cpx, :3]
        out["final_color_nonblack"] = int((crgb.max(axis=1) > 0).sum())
    return out


def _load_bmp_rgb(path: Path) -> Any | None:
    if np is None or not path.exists():
        return None
    raw = path.read_bytes()
    if len(raw) < 54 or raw[:2] != b"BM":
        return None
    off = struct.unpack_from("<I", raw, 10)[0]
    w, h = struct.unpack_from("<ii", raw, 18)
    bpp = struct.unpack_from("<H", raw, 28)[0]
    if bpp not in (24, 32) or w <= 0 or h == 0:
        return None
    top_down = h < 0
    h = abs(h)
    ch = bpp // 8
    stride = ((w * ch + 3) // 4) * 4
    arr = np.frombuffer(raw, dtype=np.uint8, offset=off, count=stride * h).reshape(h, stride)
    img = arr[:, : w * ch].reshape(h, w, ch)[:, :, :3]
    if not top_down:
        img = img[::-1, :, :]
    return img[:, :, ::-1]  # BGR -> RGB


def cmd_analyze(args: argparse.Namespace) -> int:
    run_dir = Path(args.run)
    cap_dir = run_dir / "capture"
    if not cap_dir.exists():
        raise SystemExit(f"No capture/ directory under {run_dir}")

    cap_txts = sorted(cap_dir.glob("capture_f*.txt"))
    if args.frame is not None:
        cap_txts = [p for p in cap_txts if f"capture_f{args.frame:04d}.txt" == p.name]
    if not cap_txts:
        raise SystemExit(f"No matching capture_f*.txt found in {cap_dir}")

    # Parse telemetry summary (for Stage (b) UMA, Stage (e) selective UAV readback, aliasCopies, rbHub)
    telemetry_metrics: dict[str, str] = {}
    r12_telemetry: dict[str, Any] = {
        "alias_copies": None,
        "alias_copy_mb": None,
        "rb_hub_line": "",
        "tex_map_lines": [],
        "gpu_wr_line": "",
    }
    telem_path = run_dir / "telemetry.txt"
    if telem_path.exists():
        for line in telem_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            for key in ("uav_rb_prof", "uma_buffer_refresh", "slot_memory_telemetry", "cmdlist_counters", "cpu_mirror_telemetry", "uma_material_telemetry", "vram_snapshot"):
                if f"[{key}]" in line:
                    telemetry_metrics[key] = line.strip()
            if "[tex_map]" in line:
                r12_telemetry["tex_map_lines"].append(line.strip())
            if "rbHub(" in line:
                r12_telemetry["rb_hub_line"] = line.strip()
            if "gpuWr" in line and "defSync" in line:
                r12_telemetry["gpu_wr_line"] = line.strip()
            m_al = re.search(r"\baliasCopies=(\d+)\b", line)
            if m_al:
                r12_telemetry["alias_copies"] = int(m_al.group(1))
            m_ab = re.search(r"\baliasCopyBytes=(\d+)\b", line)
            if m_ab:
                r12_telemetry["alias_copy_mb"] = round(int(m_ab.group(1)) / (1024.0 * 1024.0), 2)
        if len(r12_telemetry["tex_map_lines"]) > 10:
            r12_telemetry["tex_map_lines"] = r12_telemetry["tex_map_lines"][-10:]
    xray_path = run_dir / "telemetry.txt.pend_dec_xray.txt"
    if xray_path.exists():
        telemetry_metrics["pend_dec_xray"] = xray_path.read_text(encoding="utf-8", errors="ignore").strip()

    # Load live scan if present (Stages a, c)
    live_path = run_dir / "live_roomshell_14.json"
    live_data = json.loads(live_path.read_text(encoding="utf-8")) if live_path.exists() else None

    # Load opening cameras if present (Stage d, j); fall back to live_roomshell_cameras.jsonl / live_roomshell_14.json
    cameras: list[dict[str, Any]] = []
    for cam_path in (run_dir / "opening-cameras.jsonl", run_dir / "live_roomshell_cameras.jsonl"):
        if cam_path.exists():
            for line in cam_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.strip():
                    try:
                        cameras.append(json.loads(line))
                    except ValueError:
                        continue
            if cameras:
                break
    if not cameras and live_data and live_data.get("samples"):
        for sample in live_data["samples"]:
            if sample.get("cameras"):
                cameras.append({"utc": sample.get("utc"), "views": sample["cameras"]})

    # Load Pack protection evidence if present (Stage c, e)
    pack_prot_summary: dict[str, Any] = {}
    pp_path = run_dir / "pack-protection-evidence.jsonl"
    if pp_path.exists():
        rows = [json.loads(l) for l in pp_path.read_text(encoding="utf-8").splitlines() if l.strip()]
        pack_prot_summary = {
            "records": len(rows),
            "total_compared_words": sum(r.get("compare", 0) for r in rows),
            "total_differences": sum(r.get("differences", 0) for r in rows),
            "changed_within_protection": sum(r.get("changedWithinProtection", 0) for r in rows),
            "changed_outside_protection": sum(r.get("changedOutsideProtection", 0) for r in rows),
        }

    # Build known live VA set for Stage (b)/(f) matching
    live_vas: dict[str, list[int]] = {}
    if live_data and live_data.get("samples"):
        for sample in live_data["samples"]:
            for k, lst in sample.get("matches", {}).items():
                for e in lst:
                    live_vas.setdefault(k, [])
                    if e["va_int"] not in live_vas[k]:
                        live_vas[k].append(e["va_int"])

    frame_reports: list[dict[str, Any]] = []
    for cap_txt in cap_txts:
        m = re.match(r"capture_f(\d+)\.txt", cap_txt.name)
        frame_num = int(m.group(1)) if m else -1
        lines = cap_txt.read_text(encoding="utf-8", errors="ignore").splitlines()

        present_num: int | None = None
        gbuffer_snaps: dict[int, dict[str, str]] = {}
        snap_sizes: dict[int, tuple[int, int]] = {}
        static_draws: dict[tuple[str, str, str], dict[str, Any]] = {}
        terrain_draws: dict[tuple[str, str, str], dict[str, Any]] = {}
        pack_dispatches: list[dict[str, str]] = []
        shaders_seen: dict[tuple[str, str], int] = {}
        scissors_seen: dict[str, int] = {}
        va_or_size_hits: list[dict[str, Any]] = []

        # Target byte sizes (in 4-byte dwords for format=39 raw SRV; padded to 16B = 4 dwords)
        target_dwords = {
            ROOMSHELL_14_TRUTH["geometries"]["geom2_main_wall"]["vb_byte_length"] // 4: "geom2_vb_dwords",
            (ROOMSHELL_14_TRUTH["geometries"]["geom2_main_wall"]["vb_byte_length"] + 15) // 16 * 4: "geom2_vb_dwords_aligned16",
            ROOMSHELL_14_TRUTH["geometries"]["geom2_main_wall"]["meshlet_encoded_byte_length"] // 4: "geom2_meshlet_dwords",
            (ROOMSHELL_14_TRUTH["geometries"]["geom2_main_wall"]["meshlet_encoded_byte_length"] + 15) // 16 * 4: "geom2_meshlet_dwords_aligned16",
            ROOMSHELL_14_TRUTH["geometries"]["geom1_floor"]["vb_byte_length"] // 4: "geom1_vb_dwords",
            (ROOMSHELL_14_TRUTH["geometries"]["geom1_floor"]["vb_byte_length"] + 15) // 16 * 4: "geom1_vb_dwords_aligned16",
            ROOMSHELL_14_TRUTH["geometries"]["geom1_floor"]["meshlet_encoded_byte_length"] // 4: "geom1_meshlet_dwords",
            (ROOMSHELL_14_TRUTH["geometries"]["geom1_floor"]["meshlet_encoded_byte_length"] + 15) // 16 * 4: "geom1_meshlet_dwords_aligned16",
        }

        for line in lines:
            tag, kv = _parse_kv(line)
            if tag == "present" and "present" in kv:
                present_num = int(kv["present"])
            elif tag == "gbuffer-record":
                snap = int(kv.get("snap", "-1"))
                gbuffer_snaps[snap] = kv
                if present_num is None and "present" in kv:
                    present_num = int(kv["present"])
            elif tag in ("gbuffer-depth-raw", "gbuffer-rt0-raw") and "snap" in kv and "size" in kv:
                sm = re.match(r"(\d+)x(\d+)", kv["size"])
                if sm:
                    snap_sizes[int(kv["snap"])] = (int(sm.group(1)), int(sm.group(2)))
            elif tag.startswith("static-mesh-") or tag.startswith("mesh-"):
                is_static = tag.startswith("static-mesh-")
                bucket = static_draws if is_static else terrain_draws
                key = (kv.get("list", ""), kv.get("recording", ""), kv.get("op", ""))
                entry = bucket.setdefault(key, {"srvs": []})
                if tag.endswith("-source"):
                    entry["source"] = kv
                    sp = (kv.get("ms", ""), kv.get("ps", ""))
                    shaders_seen[sp] = shaders_seen.get(sp, 0) + 1
                elif tag.endswith("-cb0"):
                    entry["cb0"] = kv
                elif tag.endswith("-raster"):
                    entry["raster"] = kv
                    sc = kv.get("title-scissor0") or kv.get("scissor0") or ""
                    if sc:
                        scissors_seen[sc] = scissors_seen.get(sc, 0) + 1
                elif tag.endswith("-compact-list"):
                    entry["compact_list"] = kv
                elif tag.endswith("-compact-srv"):
                    entry["compact_srv"] = kv
                elif tag.endswith("-gpu-inputs"):
                    entry["gpu_inputs"] = kv
                elif tag.endswith("-root-srv"):
                    entry["root_srv"] = kv
                elif tag.endswith("-title-srv"):
                    entry["srvs"].append(kv)
                    ec = int(kv.get("element-count", "0"))
                    pva = int(kv.get("projection-va", "0"), 16) if kv.get("projection-va", "").startswith("0x") else 0
                    if ec in target_dwords:
                        va_or_size_hits.append({"match": target_dwords[ec], "draw": key, "srv": kv})
                    if pva:
                        for lk, vas in live_vas.items():
                            if pva in vas:
                                va_or_size_hits.append({"match": f"exact_live_va:{lk}", "draw": key, "srv": kv})
                elif tag.endswith("-gpu-readback"):
                    entry["readback"] = kv
            elif tag == "terrain-pack-gpu":
                pack_dispatches.append(kv)

        # Exact roomshell_14 3-geometry contiguous signature matcher & st=0x0 vs st=0x41 pass breakdown
        def _draw_pass_kind(d: dict[str, Any]) -> str:
            r = d.get("raster", {})
            rtv = int(r.get("rtv-count", "-1"))
            vp = r.get("viewport0", "")
            if vp.startswith("0,0,1280,720"):
                return "depth_prepass" if rtv == 0 else "main_gbuffer"
            return f"other(rtv={rtv},vp={vp})"

        def _draw_stencil_ref(d: dict[str, Any]) -> str:
            return d.get("raster", {}).get("stencil-ref", "unknown")

        def _slot2_meshlet_info(d: dict[str, Any]) -> tuple[str, int, int, str, str] | None:
            for s in d.get("srvs", []):
                if s.get("table") == "1" and s.get("slot") == "2" and s.get("format") == "39":
                    tok_parts = s.get("token", "").split(",")
                    gen_hex = f"0x{int(tok_parts[0], 16) >> 36:x}" if len(tok_parts) >= 1 and tok_parts[0] else ""
                    slot_hex = f"0x{int(tok_parts[1], 16) & 0x7FFFFFFF:x}" if len(tok_parts) >= 2 and tok_parts[1] else ""
                    return (
                        s.get("resource", ""),
                        int(s.get("first-element", "-1")),
                        int(s.get("element-count", "-1")),
                        gen_hex,
                        slot_hex,
                    )
            return None

        cull_stream_summary: dict[str, dict[str, int]] = {}
        by_list_rec: dict[tuple[str, str], list[tuple[tuple[str, str, str], dict[str, Any], tuple[str, int, int, str, str], int]]] = {}
        by_list_res_ops: dict[tuple[str, str, str], list[tuple[int, int, int, tuple[str, str, str]]]] = {}
        frame_heap_res_set: set[str] = set()
        for k, d in static_draws.items():
            pk = _draw_pass_kind(d)
            tok = d.get("source", {}).get("arg-token", "?")
            st = _draw_stencil_ref(d)
            ckey = f"{pk}|tok={tok}|st={st}"
            cs = cull_stream_summary.setdefault(ckey, {"total": 0, "active": 0, "sum_input_x": 0, "sum_ps": 0})
            inx = int(d.get("readback", {}).get("input-x", "0"))
            psv = int(d.get("readback", {}).get("ps-invocations", "0"))
            cs["total"] += 1
            if inx > 0:
                cs["active"] += 1
            cs["sum_input_x"] += inx
            cs["sum_ps"] += psv

            for s in d.get("srvs", []):
                if s.get("table") == "0" and s.get("slot") == "86" and s.get("resource"):
                    frame_heap_res_set.add(s["resource"])

            s2 = _slot2_meshlet_info(d)
            if s2 is not None:
                res, first, cnt, _gen, _slot = s2
                vb_str = d.get("root_srv", {}).get("title-va", "0x0")
                vb = int(vb_str, 16) if vb_str.startswith("0x") else 0
                by_list_rec.setdefault((k[0], k[1]), []).append((k, d, s2, vb))
                if k[2].isdigit():
                    by_list_res_ops.setdefault((k[0], k[1], res), []).append((int(k[2]), first * 4, cnt * 4, k))

        # Detect byte-exact JIT bump-allocation chains per (list, rec, meshlet_slab_res)
        jit_chained_draws: set[tuple[str, str, str]] = set()
        for _lr_key, op_rows in by_list_res_ops.items():
            op_rows.sort(key=lambda x: x[0])
            for idx_r, (op_i, off_i, sz_i, dk_i) in enumerate(op_rows):
                chained = False
                if idx_r > 0:
                    prev_end = op_rows[idx_r - 1][1] + op_rows[idx_r - 1][2]
                    if 0 <= off_i - prev_end <= 64:
                        chained = True
                if idx_r + 1 < len(op_rows):
                    cur_end = off_i + sz_i
                    if 0 <= op_rows[idx_r + 1][1] - cur_end <= 64:
                        chained = True
                if chained:
                    jit_chained_draws.add(dk_i)

        roomshell_exact_draws: list[dict[str, Any]] = []
        matched_keys: set[tuple[str, str, str]] = set()
        for (lst, rec), items in by_list_rec.items():
            g0_items = [x for x in items if x[2][2] == 172]
            g1_items = [x for x in items if x[2][2] == 912]
            g2_items = [x for x in items if x[2][2] == 1156]
            for k1, d1, s1, vb1 in g1_items:
                res1, f1, _c1, _gen1, _sl1 = s1
                # Match G2 (cnt=1156) either by exact VB stride (vb1 - vb2 == 0x5550, cross-slab safe!)
                # or by contiguous same-slab meshlet offset (f2 == f1 + 912) when VB VA isn't logged.
                g2_match = None
                match_kind = ""
                if vb1:
                    vb_hits = [x for x in g2_items if x[3] and (vb1 - x[3]) == 0x5550]
                    if vb_hits:
                        g2_match = vb_hits[0]
                        same_slab = (g2_match[2][0] == res1 and g2_match[2][1] == f1 + 912)
                        match_kind = (
                            "exact_contiguous_triplet_vb_stride_0x5550"
                            if same_slab
                            else "exact_cross_slab_vb_stride_0x5550"
                        )
                if g2_match is None:
                    slab_hits = [x for x in g2_items if x[2][0] == res1 and x[2][1] == f1 + 912]
                    if slab_hits:
                        g2_match = slab_hits[0]
                        match_kind = "exact_contiguous_slab_cnt912_1156"
                if g2_match is None:
                    continue
                k2, d2, s2, _vb2 = g2_match
                g0_match = None
                if vb1:
                    g0_vb_hits = [x for x in g0_items if x[3] and (x[3] - vb1) == 0x4710]
                    if g0_vb_hits:
                        g0_match = g0_vb_hits[0]
                if g0_match is None:
                    g0_slab_hits = [x for x in g0_items if x[2][0] == res1 and x[2][1] == f1 - 172]
                    if g0_slab_hits:
                        g0_match = g0_slab_hits[0]
                triplet: list[tuple[str, tuple[str, str, str], dict[str, Any], tuple[str, int, int, str, str]]] = []
                if g0_match is not None:
                    triplet.append(("geom0", g0_match[0], g0_match[1], g0_match[2]))
                triplet.append(("geom1_floor", k1, d1, s1))
                triplet.append(("geom2_main_wall", k2, d2, s2))
                for glabel, gk, gd, gs in triplet:
                    matched_keys.add(gk)
                    src = gd.get("source", {})
                    rb = gd.get("readback", {})
                    cl = gd.get("compact_list", {})
                    rs = gd.get("root_srv", {})
                    roomshell_exact_draws.append({
                        "geometry": glabel,
                        "match_kind": match_kind,
                        "pass": _draw_pass_kind(gd),
                        "draw": f"{gk[0]}/{gk[1]}/op{gk[2]}",
                        "ms": src.get("ms"),
                        "ps": src.get("ps"),
                        "arg_title": src.get("arg-title"),
                        "arg_offset": src.get("arg-offset"),
                        "arg_token": src.get("arg-token"),
                        "stencil_ref": _draw_stencil_ref(gd),
                        "compact_heap_index": cl.get("heap-index"),
                        "compact_first_element": cl.get("first-element"),
                        "root_vb_va": rs.get("title-va"),
                        "meshlet_resource": gs[0],
                        "meshlet_first_dword": gs[1],
                        "meshlet_dwords": gs[2],
                        "meshlet_token_gen": gs[3],
                        "meshlet_pending_slot": gs[4],
                        "jit_slab_chain_eviction_indicator": gk in jit_chained_draws,
                        "scissor0": gd.get("raster", {}).get("scissor0"),
                        "input_x": int(rb.get("input-x", "0")),
                        "native_x": int(rb.get("native-x", "0")),
                        "c_primitives": int(rb.get("c-primitives", "0")),
                        "ps_invocations": int(rb.get("ps-invocations", "0")),
                    })
        # Fallback for single-shader baseline captures (e.g., 5dbc4bd373817984 Geom 0 with VB low16 == 0x9c60 and count == 172)
        if not roomshell_exact_draws:
            for k, d in static_draws.items():
                if k in matched_keys:
                    continue
                s2 = _slot2_meshlet_info(d)
                vb_str = d.get("root_srv", {}).get("title-va", "0x0")
                vb = int(vb_str, 16) if vb_str.startswith("0x") else 0
                if s2 is not None and s2[2] == 172 and (vb & 0xFFFF) == 0x9C60:
                    src = d.get("source", {})
                    rb = d.get("readback", {})
                    cl = d.get("compact_list", {})
                    roomshell_exact_draws.append({
                        "geometry": "geom0",
                        "match_kind": "single_shader_geom0_cnt172_vb_low16_9c60",
                        "pass": _draw_pass_kind(d),
                        "draw": f"{k[0]}/{k[1]}/op{k[2]}",
                        "ms": src.get("ms"),
                        "ps": src.get("ps"),
                        "arg_title": src.get("arg-title"),
                        "arg_offset": src.get("arg-offset"),
                        "arg_token": src.get("arg-token"),
                        "stencil_ref": _draw_stencil_ref(d),
                        "compact_heap_index": cl.get("heap-index"),
                        "compact_first_element": cl.get("first-element"),
                        "root_vb_va": vb_str,
                        "meshlet_resource": s2[0],
                        "meshlet_first_dword": s2[1],
                        "meshlet_dwords": s2[2],
                        "scissor0": d.get("raster", {}).get("scissor0"),
                        "input_x": int(rb.get("input-x", "0")),
                        "native_x": int(rb.get("native-x", "0")),
                        "c_primitives": int(rb.get("c-primitives", "0")),
                        "ps_invocations": int(rb.get("ps-invocations", "0")),
                    })

        # Optional Stage (e) sync archive inspection (cull write scopes, HiZ bindings & indirect events)
        sync_cull_summary: dict[str, Any] = {}
        sync_bin = cap_dir / f"capture_f{frame_num:04d}.sync.bin"
        if sync_bin.exists():
            raw_sync = sync_bin.read_bytes()
            hdr_st = struct.Struct("<qQQQ")
            ent_st = struct.Struct("<qQII7Q")
            if len(raw_sync) >= hdr_st.size:
                tail, cap_n, ver, _pid = hdr_st.unpack_from(raw_sync)
                if ver in (2, 3) and cap_n > 0 and cap_n <= (len(raw_sync) - hdr_st.size) // ent_st.size:
                    cull_counts: dict[str, int] = {}
                    cull_max_span: dict[str, int] = {}
                    hiz_bindings = 0
                    indirect_inputs = 0
                    indirect_producers = 0
                    indirect_execs = 0
                    frame_heap_ints = {int(r, 16) for r in frame_heap_res_set if r}
                    frame_heap_uma_full4k = 0
                    frame_heap_uma_sub4k = 0
                    frame_heap_uma_tiny_le12b = 0
                    for seq in range(max(1, tail - cap_n + 1), tail + 1):
                        off = hdr_st.size + ((seq - 1) % cap_n) * ent_st.size
                        row = ent_st.unpack_from(raw_sync, off)
                        if row[0] != seq:
                            continue
                        kind = row[3]
                        a = row[4:]
                        if kind == 75:  # CAPTURE_CULL_WRITE_SCOPE
                            sh = f"{a[3]:016x}"
                            cull_counts[sh] = cull_counts.get(sh, 0) + 1
                            span = (a[5] - a[4]) if (a[5] > a[4] and a[5] != 0xFFFFFFFFFFFFFFFF) else 0
                            if span > cull_max_span.get(sh, 0):
                                cull_max_span[sh] = span
                        elif kind == 72:  # CAPTURE_HIZ_BINDING
                            hiz_bindings += 1
                        elif kind == 66:  # UMA_UPLOAD_COPY_BEGIN (a[1]=dstRes, a[3]=dstOff, a[5]=bytes)
                            if a[1] in frame_heap_ints:
                                if (a[3] & 0xFFF) == 0 and (a[5] & 0xFFF) == 0:
                                    frame_heap_uma_full4k += 1
                                else:
                                    frame_heap_uma_sub4k += 1
                                    if a[5] <= 12:
                                        frame_heap_uma_tiny_le12b += 1
                        elif kind == 59:  # INDIRECT_INPUT
                            indirect_inputs += 1
                        elif kind == 60:  # INDIRECT_PRODUCER
                            indirect_producers += 1
                        elif kind == 62:  # INDIRECT_EXECUTION
                            indirect_execs += 1
                    sync_cull_summary = {
                        "sync_bin_present": True,
                        "cull_write_scopes_by_shader": cull_counts,
                        "cull_max_declared_span_bytes": cull_max_span,
                        "hiz_bindings": hiz_bindings,
                        "indirect_inputs": indirect_inputs,
                        "indirect_producers": indirect_producers,
                        "indirect_executions": indirect_execs,
                        "frame_heap_resources": sorted(frame_heap_res_set),
                        "frame_heap_uma_full4k_uploads": frame_heap_uma_full4k,
                        "frame_heap_uma_sub4k_uploads": frame_heap_uma_sub4k,
                        "frame_heap_uma_tiny_le12b_uploads": frame_heap_uma_tiny_le12b,
                    }
        else:
            sync_cull_summary = {"sync_bin_present": False, "hint": "pass -KeepTrace or PC_COMPAT_KEEP_TRACE=1"}

        # Stage (j): Check GBuffer s0..s3 + color2 with Dorm09 Room 11 cameras
        room_cams = [
            v
            for row in cameras
            for v in row.get("views", [])
            if _is_near_dorm09_room11(v["matrix"][12:15], pad=2.5)
        ]
        best_cam = room_cams[-1] if room_cams else None
        gbuffer_stage_j: dict[str, Any] = {}
        color_img = None
        color_exposure_check: dict[str, Any] = {}
        if present_num is not None:
            color_path = cap_dir / f"scene_f{frame_num:04d}_p{present_num}_color2.bmp"
            color_img = _load_bmp_rgb(color_path)
            if color_img is not None and np is not None:
                mean_rgb = float(color_img.mean())
                sat_white_pct = round(100.0 * float((color_img.min(axis=2) >= 250).sum()) / (color_img.shape[0] * color_img.shape[1]), 2)
                color_exposure_check = {
                    "file": color_path.name,
                    "mean_luma_0_255": round(mean_rgb, 2),
                    "saturated_white_pct": sat_white_pct,
                    "exposure_blowout_suspected": mean_rgb > 240.0 or sat_white_pct > 75.0,
                }

        if np is not None and present_num is not None:
            snap_ids = sorted(gbuffer_snaps.keys())
            if room_cams and snap_ids:
                last_sid = snap_ids[-1]
                lw, lh = snap_sizes.get(last_sid, (1280, 720))
                last_d_path = cap_dir / f"gbuffer_f{frame_num:04d}_p{present_num}_s{last_sid}_depth.raw"
                if last_d_path.exists() and last_d_path.stat().st_size == lw * lh * 4:
                    last_d = np.fromfile(last_d_path, dtype=np.float32).reshape(lh, lw)
                    wall_spec = ROOMSHELL_14_TRUTH["geometries"]["geom2_main_wall"]["planes"]["main_wall_full"]
                    best_score = -1
                    for cand in room_cams[:: max(1, len(room_cams) // 25)]:
                        proj = _project_plane_on_gbuffer(cand, wall_spec, last_d, None, None, width=lw, height=lh, grid_n=80)
                        sc = proj.get("within_0_001", 0)
                        if sc > best_score:
                            best_score = sc
                            best_cam = cand

            prev_g2_rt0 = 0
            prev_g1_rt0 = 0
            for sid in snap_ids:
                w, h = snap_sizes.get(sid, (1280, 720))
                d_path = cap_dir / f"gbuffer_f{frame_num:04d}_p{present_num}_s{sid}_depth.raw"
                r_path = cap_dir / f"gbuffer_f{frame_num:04d}_p{present_num}_s{sid}_rt0.raw"
                st_path = cap_dir / f"gbuffer_f{frame_num:04d}_p{present_num}_s{sid}_stencil.raw"
                if not d_path.exists() or d_path.stat().st_size != w * h * 4:
                    continue
                d_arr = np.fromfile(d_path, dtype=np.float32).reshape(h, w)
                r_arr = (
                    np.fromfile(r_path, dtype=np.uint8).reshape(h, w, 4)
                    if r_path.exists() and r_path.stat().st_size == w * h * 4
                    else None
                )
                st_arr = (
                    np.fromfile(st_path, dtype=np.uint8).reshape(h, w)
                    if st_path.exists() and st_path.stat().st_size == w * h
                    else None
                )
                list_ptr = gbuffer_snaps[sid].get("native-list")
                snap_entry: dict[str, Any] = {
                    "list": list_ptr,
                    "list_id": gbuffer_snaps[sid].get("list-id"),
                    "size": f"{w}x{h}",
                    "draws": int(gbuffer_snaps[sid].get("draws", "0")),
                    "rts": int(gbuffer_snaps[sid].get("rts", "0")),
                    "depth_nonzero_pct": round(100.0 * float((d_arr > 0).sum()) / d_arr.size, 2),
                }
                if r_arr is not None:
                    nb_mask = r_arr[:, :, :3].max(axis=2) > 0
                    snap_entry["rt0_nonblack_pct"] = round(
                        100.0 * float(nb_mask.sum()) / (w * h), 2
                    )
                    if bool(nb_mask.any()):
                        nb_rgb = r_arr[nb_mask, :3].astype(np.float32)
                        snap_entry["rt0_mean_rgb"] = [round(float(nb_rgb[:, c].mean()), 2) for c in range(3)]
                        snap_entry["rt0_std_luma"] = round(float(nb_rgb.mean(axis=1).std()), 2)
                    r_c = r_arr[:, :, 0].astype(np.int16)
                    g_c = r_arr[:, :, 1].astype(np.int16)
                    b_c = r_arr[:, :, 2].astype(np.int16)
                    orange_mask = (r_c >= 160) & (g_c >= 50) & (g_c <= 150) & (b_c <= 65) & ((r_c - b_c) >= 100)
                    snap_entry["rt0_orange_jumpsuit_px"] = int(orange_mask.sum())
                if st_arr is not None:
                    snap_entry["stencil_ped_body_0x02_px"] = int((st_arr == 0x02).sum())
                    snap_entry["stencil_ped_skin_0x03_px"] = int((st_arr == 0x03).sum())
                    snap_entry["stencil_ped_eyes_0x13_px"] = int((st_arr == 0x13).sum())
                if best_cam is not None:
                    snap_entry["camera_pos"] = [round(x, 4) for x in best_cam["matrix"][12:15]]
                    snap_entry["geom2_main_wall"] = {
                        pname: _project_plane_on_gbuffer(best_cam, pspec, d_arr, r_arr, color_img, width=w, height=h)
                        for pname, pspec in ROOMSHELL_14_TRUTH["geometries"]["geom2_main_wall"]["planes"].items()
                    }
                    snap_entry["geom1_floor"] = {
                        pname: _project_plane_on_gbuffer(best_cam, pspec, d_arr, r_arr, color_img, width=w, height=h)
                        for pname, pspec in ROOMSHELL_14_TRUTH["geometries"]["geom1_floor"]["planes"].items()
                    }
                    cur_g2 = snap_entry["geom2_main_wall"]["main_wall_full"].get("rt0_nonblack", 0)
                    cur_g1 = snap_entry["geom1_floor"]["room_floor_full"].get("rt0_nonblack", 0)
                    snap_entry["geom2_rt0_delta_from_prev_snap"] = cur_g2 - prev_g2_rt0
                    snap_entry["geom1_rt0_delta_from_prev_snap"] = cur_g1 - prev_g1_rt0
                    prev_g2_rt0, prev_g1_rt0 = cur_g2, cur_g1
                # List top probed static draws on this exact command list
                list_draws = [
                    {
                        "op": k[2],
                        "ms": d.get("source", {}).get("ms"),
                        "ps": d.get("source", {}).get("ps"),
                        "input_x": int(d.get("readback", {}).get("input-x", "0")),
                        "ps_invocations": int(d.get("readback", {}).get("ps-invocations", "0")),
                        "c_primitives": int(d.get("readback", {}).get("c-primitives", "0")),
                        "table1_srvs": [
                            {
                                "slot": s.get("slot"),
                                "res": s.get("resource"),
                                "first": s.get("first-element"),
                                "count": s.get("element-count"),
                                "proj_va": s.get("projection-va"),
                            }
                            for s in d.get("srvs", [])
                            if s.get("table") == "1"
                        ],
                    }
                    for k, d in static_draws.items()
                    if list_ptr and k[0].lower() == list_ptr.lower()
                ]
                list_draws.sort(key=lambda x: x["ps_invocations"], reverse=True)
                snap_entry["probed_static_draws_on_list"] = list_draws[:16]
                gbuffer_stage_j[f"s{sid}"] = snap_entry

        # Stage (f) -> (h): Compact-list Meshlet-0 repeat forensic check across all multi-meshlet draws
        cl_multi_total = 0
        cl_multi_div = 0
        cl_multi_nondiv = 0
        cl_srv_resolved = 0
        cl_srv_total = 0
        for d in static_draws.values():
            cl = d.get("compact_list", {})
            csrv = d.get("compact_srv")
            if csrv:
                cl_srv_total += 1
                res_s = csrv.get("resource", "0")
                if res_s and res_s != "0" and res_s != "0000000000000000":
                    cl_srv_resolved += 1
            if cl.get("enabled") != "1":
                continue
            rb = d.get("readback", {})
            ix = int(rb.get("input-x", "0"))
            cp = int(rb.get("c-primitives", "0"))
            if ix > 1 and cp > 0:
                cl_multi_total += 1
                if (cp % ix) == 0:
                    cl_multi_div += 1
                else:
                    cl_multi_nondiv += 1
        compact_list_health = {
            "enabled_multi_meshlet_draws": cl_multi_total,
            "divisible_by_input_x_meshlet0_repeat_suspects": cl_multi_div,
            "non_divisible_distinct_meshlets": cl_multi_nondiv,
            "divisible_pct": round(100.0 * cl_multi_div / cl_multi_total, 2) if cl_multi_total else 0.0,
            "compact_srv_probes": cl_srv_total,
            "compact_srv_non_null_resources": cl_srv_resolved,
        }
        for d in roomshell_exact_draws:
            dk = tuple(d["draw"].replace("/op", "/").split("/"))
            raw_d = static_draws.get(dk, {})
            if "compact_srv" in raw_d:
                d["compact_srv"] = raw_d["compact_srv"]
            if "gpu_inputs" in raw_d:
                d["gpu_inputs"] = raw_d["gpu_inputs"]
            ix = d.get("input_x", 0)
            cp = d.get("c_primitives", 0)
            gi = d.get("gpu_inputs", {})
            cl_dw_str = gi.get("cl-dw0_7", "")
            cl_mask = int(gi.get("mask", "0x0"), 16) if str(gi.get("mask", "")).startswith("0x") else 0
            if (cl_mask & 0x8) != 0 and cl_dw_str and ix > 1:
                cl_vals = [int(x, 16) for x in cl_dw_str.split(",")[: min(ix, 8)]]
                d["compact_list_distinct_meshlets"] = len(set(cl_vals))
                d["meshlet0_repeat_suspect"] = bool(len(set(cl_vals)) <= 1)
            else:
                d["meshlet0_repeat_suspect"] = bool(
                    ix > 1 and cp > 0 and (cp % ix) == 0 and compact_list_health["divisible_pct"] >= 85.0
                )

        # Determine first diverging stage
        static_ps_sum = sum(int(d.get("readback", {}).get("ps-invocations", "0")) for d in static_draws.values())
        stage_status: dict[str, Any] = {
            "a_asset_loading": (
                "PASS"
                if live_vas and all(live_vas.get(k) for k in ("geom2_main_wall_vb", "geom2_main_wall_meshlet", "geom1_floor_vb", "geom1_floor_meshlet"))
                else (
                    "PASS_MESHLET_SHA256_VERIFIED"
                    if live_vas and all(live_vas.get(k) for k in ("geom2_main_wall_meshlet", "geom1_floor_meshlet"))
                    else "UNVERIFIED_NO_LIVE_SCAN"
                )
            ),
            "b_gpu_resource_contents": {
                "live_va_or_size_matches": len(va_or_size_hits),
                "uma_buffer_refresh": telemetry_metrics.get("uma_buffer_refresh", ""),
                "pend_dec_xray": telemetry_metrics.get("pend_dec_xray", ""),
                "uma_material_telemetry": telemetry_metrics.get("uma_material_telemetry", ""),
            },
            "c_instance_registration": {
                "pack_dispatches": len(pack_dispatches),
                "pack_protection_evidence": pack_prot_summary,
            },
            "d_portal_visibility": {
                "room11_cameras_observed": len(room_cams),
                "scissors_seen": scissors_seen,
            },
            "e_culling_inputs_outputs": {
                "cull_stream_active_by_pass_and_st": cull_stream_summary,
                "sync_archive": sync_cull_summary,
                "uav_rb_prof": telemetry_metrics.get("uav_rb_prof", ""),
                "slot_memory_telemetry": telemetry_metrics.get("slot_memory_telemetry", ""),
            },
            "f_compact_instance_list": {
                "compact_list_health": compact_list_health,
                "static_draws_probed": len(static_draws),
                "terrain_draws_probed": len(terrain_draws),
                "roomshell_14_exact_draws": roomshell_exact_draws,
                "va_or_size_hits": va_or_size_hits[:10],
            },
            "g_indirect_arguments": {
                "roomshell_14_draws": [
                    {
                        "geometry": d["geometry"],
                        "pass": d["pass"],
                        "draw": d["draw"],
                        "arg_title": d["arg_title"],
                        "arg_offset": d["arg_offset"],
                        "stencil_ref": d["stencil_ref"],
                        "input_x": d["input_x"],
                        "native_x": d["native_x"],
                        "c_primitives": d["c_primitives"],
                        "ps_invocations": d["ps_invocations"],
                    }
                    for d in roomshell_exact_draws
                ],
                "static_draws_count": len(static_draws),
                "static_draws_active_count": sum(1 for d in static_draws.values() if int(d.get("readback", {}).get("input-x", "0")) > 0),
            },
            "h_mesh_shader_io": {
                "unique_ms_ps_probed": {f"{ms}/{ps}": cnt for (ms, ps), cnt in shaders_seen.items()},
                "static_probe_total_ps_invocations": static_ps_sum,
            },
            "i_rasterization": {
                "scissors": scissors_seen,
            },
            "j_depth_gbuffer_writes": {
                "color2_exposure": color_exposure_check,
                "snapshots": gbuffer_stage_j,
            },
        }

        # Pinpoint first diverging stage for Geometry 2 (Main Wall) and Geometry 1 (Floor)
        first_div = "UNKNOWN_NEEDS_ALL_MESH_SHADER_CAPTURE"
        last_snap = gbuffer_stage_j.get(f"s{max(gbuffer_snaps.keys())}") if gbuffer_snaps else None
        g2_main = [d for d in roomshell_exact_draws if d["geometry"] == "geom2_main_wall" and d["pass"] in ("depth_prepass", "main_gbuffer")]
        g1_main = [d for d in roomshell_exact_draws if d["geometry"] == "geom1_floor" and d["pass"] in ("depth_prepass", "main_gbuffer")]
        if pack_prot_summary.get("changed_within_protection", 0) > 0:
            first_div = "Stage (b)/(c): CPU->GPU ownership drop on 174 MiB projected frame heap (changedWithinProtection > 0)"
        elif g2_main and g1_main:
            g2_inx = max(d["input_x"] for d in g2_main)
            g1_inx = max(d["input_x"] for d in g1_main)
            g2_ps = max(d["ps_invocations"] for d in g2_main)
            g1_ps = max(d["ps_invocations"] for d in g1_main)
            if g2_inx == 0 and g1_inx == 0:
                jit_flag = any(d.get("jit_slab_chain_eviction_indicator") for d in g2_main + g1_main)
                full4k_n = sync_cull_summary.get("frame_heap_uma_full4k_uploads", 0)
                causes = []
                if jit_flag:
                    causes.append("UmaBufferSlabPool_bindless_eviction_JIT_chain")
                if full4k_n > 0:
                    causes.append(f"frame_heap_full4k_uma_uploads={full4k_n}")
                cause_str = f" [indicators: {', '.join(causes)}]" if causes else ""
                first_div = (
                    "Stage (e)/(g): CS_BatchCullMeshlets (st=0x0) produced input_x=0 for BOTH "
                    f"roomshell_14 Geom 2 (Main Wall, {g2_main[0]['arg_title']}) and Geom 1 (Floor, {g1_main[0]['arg_title']}){cause_str}"
                )
            elif g2_inx == 0 or g1_inx == 0:
                first_div = f"Stage (e)/(g): partial cull failure (Geom 2 max input_x={g2_inx}, Geom 1 max input_x={g1_inx})"
            elif g2_ps == 0 and g1_ps == 0:
                first_div = f"Stage (h)/(i): Mesh Shader/Rasterization produced 0 PS invocations despite input_x>0 (G2={g2_inx}, G1={g1_inx})"
            elif any(d.get("meshlet0_repeat_suspect") for d in g2_main + g1_main):
                g2_cp = max(d["c_primitives"] for d in g2_main)
                g1_cp = max(d["c_primitives"] for d in g1_main)
                first_div = (
                    "Stage (f)->(h): Compact-list direct-bindless SRV readback zero -> Meshlet 0 repeated input-x times "
                    f"(G2 ix={g2_inx} cp={g2_cp}, G1 ix={g1_inx} cp={g1_cp}; "
                    f"scene-wide {cl_multi_div}/{cl_multi_total} = {compact_list_health['divisible_pct']}% divisible)"
                )
            elif color_exposure_check.get("exposure_blowout_suspected"):
                first_div = (
                    f"Stage (j) Final Screen Exposure Blowout (RND-10): G2/G1 rasterized "
                    f"(G2 inx={g2_inx} ps={g2_ps}, G1 inx={g1_inx} ps={g1_ps}), "
                    f"but color2 mean={color_exposure_check['mean_luma_0_255']} white={color_exposure_check['saturated_white_pct']}%"
                )
            else:
                first_div = (
                    f"PASS_TO_STAGE_J: Geom 2 (Main Wall) inx={g2_inx} ps={g2_ps}, "
                    f"Geom 1 (Floor) inx={g1_inx} ps={g1_ps}"
                )
        elif last_snap and "geom2_main_wall" in last_snap:
            g2_wall = last_snap["geom2_main_wall"]["main_wall_full"]
            g1_floor = last_snap["geom1_floor"]["room_floor_full"]
            if g2_wall.get("within_0_001", 0) > 1000 and g2_wall.get("rt0_nonblack", 0) > 1000:
                first_div = (
                    f"PASS_AT_STAGE_J_FOR_G2_WALL (list={last_snap['list']}, rt0_nonblack={g2_wall['rt0_nonblack']}/{g2_wall['projected_samples']}); "
                    f"G1_floor_within_0_005={g1_floor.get('within_0_005', 0)}"
                )
            else:
                first_div = (
                    f"FAIL_AT_STAGE_J: G2 wall depth matches={g2_wall.get('within_0_001', 0)}, "
                    f"G1 floor matches(<0.005)={g1_floor.get('within_0_005', 0)} (re-run with live-scan + STATIC_BATCH=all)"
                )

        frame_reports.append({
            "frame": frame_num,
            "present": present_num,
            "first_diverging_stage": first_div,
            "stages": stage_status,
        })

    frame_p0_exposure: list[dict[str, Any]] = []
    if np is not None:
        for bf in sorted(cap_dir.glob("frame_*_p0.bmp")):
            arr = _load_bmp_rgb(bf)
            if arr is None:
                continue
            luma = arr.mean(axis=2)
            mean_v = round(float(luma.mean()), 2)
            white_v = round(100.0 * float((arr.min(axis=2) >= 245).mean()), 2)
            frame_p0_exposure.append({
                "file": bf.name,
                "mean_luma": mean_v,
                "white_pct": white_v,
                "overexposed_suspected": bool(mean_v > 195.0 or white_v > 25.0),
            })

    report = {
        "target": ROOMSHELL_14_TRUTH["name"],
        "archetype": f"0x{ROOMSHELL_14_TRUTH['archetype_hash']:08x}",
        "run_dir": str(run_dir),
        "r12_coherency_telemetry": r12_telemetry,
        "present_p0_exposure_summary": {
            "total_frames": len(frame_p0_exposure),
            "overexposed_count": sum(1 for r in frame_p0_exposure if r["overexposed_suspected"]),
            "frames": frame_p0_exposure,
        },
        "frames": frame_reports,
    }
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"Wrote {args.out}")
    else:
        print(json.dumps(report, indent=2))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_live = sub.add_parser("live-scan", help="Scan live game process for verified roomshell_14 VAs & SHA-256")
    p_live.add_argument("--run", help="Run directory containing process_memory_timeline.jsonl & launcher_stdout.txt")
    p_live.add_argument("--pid", type=int, help="Explicit game process PID")
    p_live.add_argument("--base", help="Explicit title image base hex address")
    p_live.add_argument("--duration", type=float, default=120.0)
    p_live.add_argument("--interval", type=float, default=2.0)
    p_live.add_argument("--wait-pid-seconds", type=float, default=180.0, help="Wait up to N seconds for process_memory_timeline.jsonl / PID to appear")
    p_live.add_argument("--once", action="store_true")
    p_live.add_argument("--min-samples", type=int, default=3, help="Minimum samples to capture before early exit (default 3)")
    p_live.add_argument("--wait-room", action="store_true", help="Keep polling until camera enters Dorm09 room 11")
    p_live.add_argument("--out", help="Output JSON path (default: <run>/live_roomshell_14.json)")

    p_an = sub.add_parser("analyze", help="Analyze capture directory across all 10 stages (a)-(j)")
    p_an.add_argument("--run", required=True, help="Run directory containing capture/ & telemetry.txt")
    p_an.add_argument("--frame", type=int, help="Specific capture frame ordinal (e.g. 24, 118)")
    p_an.add_argument("--out", help="Optional output JSON path")

    args = ap.parse_args()
    if args.cmd == "live-scan":
        return cmd_live_scan(args)
    return cmd_analyze(args)


if __name__ == "__main__":
    sys.exit(main())
