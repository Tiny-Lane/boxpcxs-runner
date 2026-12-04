"""Isolated D3D12 driver-cache prewarm with one compiler process per batch."""
import argparse
import collections
import concurrent.futures
import os
import math
from pathlib import Path
import struct
import subprocess
import tempfile
import time

_FNV1A64_OFFSET = 14695981039346656037
_FNV1A64_PRIME = 1099511628211
_FNV1A64_MASK = (1 << 64) - 1
_PACK_HEADER_BYTES = 48
_PACK_INDEX_ENTRY_BYTES = 68
_PACK_FORMAT_VERSION = 1


def _fnv1a64_update(seed, data):
    h = seed
    for b in data:
        h = ((h ^ b) * _FNV1A64_PRIME) & _FNV1A64_MASK
    return h


def compute_pack_fingerprint(pack_path):
    """Compute the exact PackCache::PackFingerprint() for a PCSHPK01 file."""
    path = Path(pack_path)
    if not path.is_file():
        return None
    try:
        total_bytes = path.stat().st_size
        if total_bytes < _PACK_HEADER_BYTES:
            return None
        with path.open("rb") as f:
            hdr_bytes = f.read(_PACK_HEADER_BYTES)
            if len(hdr_bytes) != _PACK_HEADER_BYTES or hdr_bytes[:8] != b"PCSHPK01":
                return None
            version, entry_count, target_flags, view_heap_limit, raw_views_base = struct.unpack_from(
                "<5I", hdr_bytes, 8
            )
            index_offset, payload_offset = struct.unpack_from("<2Q", hdr_bytes, 32)
            if version != _PACK_FORMAT_VERSION or entry_count == 0 or entry_count > 250000:
                return None
            index_bytes = entry_count * _PACK_INDEX_ENTRY_BYTES
            if (index_offset < _PACK_HEADER_BYTES or index_offset > total_bytes or
                    index_bytes > total_bytes - index_offset or payload_offset > total_bytes or
                    payload_offset < index_offset + index_bytes):
                return None
            f.seek(index_offset)
            raw_idx = f.read(index_bytes)
            if len(raw_idx) != index_bytes:
                return None
    except OSError:
        return None

    # Matches boxpcxs PackHeader layout (<5I4x2Q = 40 bytes) + totalBytes (<Q) + per-entry fields.
    fp = _FNV1A64_OFFSET
    fp = _fnv1a64_update(fp, struct.pack(
        "<5I4x2Q", version, entry_count, target_flags, view_heap_limit, raw_views_base,
        index_offset, payload_offset,
    ))
    fp = _fnv1a64_update(fp, struct.pack("<Q", total_bytes))
    mv = memoryview(raw_idx)
    for i in range(entry_count):
        base = i * _PACK_INDEX_ENTRY_BYTES
        fp = _fnv1a64_update(fp, mv[base:base + 32])
        fp = _fnv1a64_update(fp, mv[base + 48:base + 68])
    return fp if fp else 1


def parse_results(raw, hashes):
    """Accept exactly one finite timing/result per requested identity.

    Extra diagnostic lines are allowed, but malformed RESULT records,
    duplicates and unexpected identities invalidate the report.
    """
    expected = set(hashes)
    if not expected or len(expected) != len(hashes):
        return {}
    results = {}
    for line in raw.splitlines():
        fields = line.split()
        if not fields or fields[0] != "RESULT":
            continue
        if (len(fields) != 4 or fields[1] not in expected or
                fields[1] in results or fields[2] not in ("cached", "warmed", "failed")):
            return {}
        try:
            ms = float(fields[3])
        except ValueError:
            return {}
        if not math.isfinite(ms) or ms < 0:
            return {}
        results[fields[1]] = (fields[2], ms)
    return results if set(results) == expected else {}


def parse_host_results(raw, hashes, returncode):
    # Completion is a child-process contract, not merely the presence of a
    # final string. A crashed/partially reported batch must be retried.
    if returncode != 0:
        return {}
    lines = [line for line in raw.splitlines() if line.strip()]
    if (len(lines) < 3 or not lines[0].startswith("HOST_BEGIN ") or
            not lines[-1].startswith("HOST_END ")):
        return {}
    begin, end = lines[0].split(), lines[-1].split()
    if (len(begin) != 3 or not begin[1].startswith("pid=") or
            begin[2] != f"targets={len(hashes)}" or len(end) != 3 or
            not end[1].startswith("elapsed_ms=") or end[2] != "hr=0"):
        return {}
    try:
        if int(begin[1][4:]) <= 0 or int(end[1][11:]) < 0:
            return {}
    except ValueError:
        return {}
    if any(line.startswith(("HOST_BEGIN", "HOST_END")) for line in lines[1:-1]):
        return {}
    results = parse_results("\n".join(lines[1:-1]), hashes)
    return results if all(state == "warmed" for state, _ in results.values()) else {}


def run_batch(exe, common, hashes, timeout):
    args = [str(exe), *common, "--driver-worker", "--jobs", "1", "--quiet"]
    for sha in hashes:
        args.extend(("--target-sha", sha))
    started = time.monotonic()
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
        print(f"START pid={child.pid} targets={len(hashes)}", flush=True)
        try:
            raw, _ = child.communicate(timeout=timeout)
            status = f"exit={child.returncode}"
        except subprocess.TimeoutExpired:
            child.kill()
            raw, _ = child.communicate()
            status = "timeout"
    decoded = raw.decode("utf-8", errors="replace")
    results = parse_results(decoded, hashes) if status == "exit=0" else {}
    cpu = None
    timing = None
    for line in decoded.splitlines():
        fields = line.split()
        try:
            if len(fields) == 2 and fields[0] == "WORKER_CPU":
                value = float(fields[1])
                if math.isfinite(value) and value >= 0:
                    cpu = value
            elif len(fields) == 6 and fields[0] == "WORKER_TIMING":
                values = [float(value) for value in fields[1:]]
                if all(math.isfinite(value) and value >= 0 for value in values):
                    timing = values
        except ValueError:
            # Diagnostic timings never determine the success of a PSO.
            pass
    # The driver can finalize cache writes during device/process teardown.
    # A successful CreatePipelineState before a forced kill is not evidence
    # of a completed warmup. Retry the batch (split by the controller).
    elapsed = time.monotonic() - started
    print(f"END pid={child.pid} {status} results={len(results)}/{len(hashes)} "
          f"wall={elapsed:.2f}s cpu={cpu if cpu is not None else 'unknown'}", flush=True)
    if timing is not None:
        device, prime, setup, release, native = timing
        print(f"TIMING pid={child.pid} device={device:.1f}ms prime={prime:.1f}ms "
              f"setup={setup:.1f}ms release={release:.1f}ms native={native:.1f}ms "
              f"outside_native={max(0.0, elapsed * 1000 - native):.1f}ms", flush=True)
    if not results:
        print(raw.decode("utf-8", errors="replace")[-1500:], flush=True)
    return results, cpu


def run_host_batch(pack, hashes, timeout, jobs, host_exe, graphics_dir=None, gpr_source_dir=None):
    """Run the shared runtime compiler in an isolated BoxPCXS host process."""
    if host_exe is None:
        raise ValueError("host_exe is required for a host batch")
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="boxpcxs-host-warm-") as directory:
        root = Path(directory)
        manifest = root / "targets.txt"
        manifest.write_text("\n".join(hashes) + "\n", encoding="ascii")
        env = os.environ.copy()
        # Keep isolated driver-cache workers from opening or writing the shared
        # single-writer .psolib even if the caller shell exported this opt-in.
        env.pop("PC_COMPAT_D3D12_HOST_PREWARM_PSOLIB", None)
        env["PC_COMPAT_D3D12_ASYNC_PSO_WORKERS"] = str(jobs)
        env.pop("PC_COMPAT_D3D12_HOST_PREWARM_MANIFEST", None)
        env.pop("PC_COMPAT_D3D12_HOST_PREWARM_GPR_SOURCE_DIR", None)
        env.pop("PC_COMPAT_D3D12_HOST_PREWARM_REKEY", None)
        mode = "warm-gfx" if graphics_dir is not None else "warm"
        if graphics_dir is not None:
            env["PC_COMPAT_D3D12_PSO_CACHE_DIR"] = str(graphics_dir.resolve())
        if gpr_source_dir is not None:
            env["PC_COMPAT_D3D12_HOST_PREWARM_GPR_SOURCE_DIR"] = str(gpr_source_dir.resolve())
            env["PC_COMPAT_D3D12_HOST_PREWARM_REKEY"] = "1"
        cmd = [str(host_exe.resolve()), mode, str(pack.resolve()), str(manifest)]
        print(f"HOST_START targets={len(hashes)} jobs={jobs} "
              "mode=boxpcxs-host", flush=True)
        try:
            child = subprocess.run(cmd, cwd=host_exe.resolve().parent, env=env, capture_output=True,
                                   text=True, errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            print("HOST_END timeout; no successful persistence assumed", flush=True)
            return {}, None
        output = manifest.with_suffix(".txt.result")
        raw = output.read_text(encoding="ascii", errors="replace") if output.is_file() else ""
        results = parse_host_results(raw, hashes, child.returncode)
        complete = bool(results)
        print(f"HOST_END exit={child.returncode} complete={complete} "
              f"results={len(results)}/{len(hashes)} wall={time.monotonic()-started:.2f}s", flush=True)
        print(raw, end="", flush=True)
        if not complete:
            print((child.stdout + child.stderr)[-2200:], flush=True)
            return {}, None
        return results, None


def resolve_graphics_warm_dir(directory, pack_path=None):
    """Resolve the pack-isolated warm_graphics_v1 directory.

    When pack_path is provided, prefers the exact pack_<fingerprint> subdir
    derived from the PCSHPK01 index (or <packName>.active if pack_path is not a
    readable pack file), falling back only to legacy flat warm_graphics_v1/*.gpr
    and never crossing into an unrelated pack_* directory by mtime.
    """
    root = Path(directory) / "warm_graphics_v1"
    if pack_path is not None:
        pack_file = Path(pack_path)
        fp = compute_pack_fingerprint(pack_file)
        if fp is not None:
            exact = root / f"pack_{fp:016x}"
            if exact.is_dir():
                return exact
            if root.is_dir() and any(root.glob("*.gpr")):
                return root
            return exact
        ptr = root / f"{pack_file.name}.active"
        if ptr.is_file():
            sub_lines = ptr.read_text(encoding="utf-8", errors="replace").strip().splitlines()
            if sub_lines:
                sub = sub_lines[0].strip()
                if sub and Path(sub).name == sub and sub not in (".", ".."):
                    candidate = root / sub
                    if candidate.is_dir():
                        return candidate
        return root
    if root.is_dir() and not any(root.glob("*.gpr")):
        pack_dirs = sorted(
            (p for p in root.glob("pack_*") if p.is_dir()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if pack_dirs:
            return pack_dirs[0]
    return root


def select_graphics_records(directory, start=0, limit=None, pack_path=None, gpr_source_dir=None):
    """Select exact content-addressed native state records, not shader pairs."""
    warm_dir = Path(gpr_source_dir) if gpr_source_dir is not None else resolve_graphics_warm_dir(directory, pack_path)
    if not warm_dir.is_dir():
        return []
    records = sorted((p.stem, p.stat().st_size)
                     for p in warm_dir.glob("*.gpr")
                     if len(p.stem) == 64 and all(c in "0123456789abcdef" for c in p.stem))
    return records[start:] if limit is None else records[start:start + limit]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--graphics", action="store_true",
                        help="Replay captured native Graphics PSO records using the native host")
    parser.add_argument("--list-graphics-targets", action="store_true",
                        help="Print sorted pack-isolated warm_graphics_v1 target hashes and exit")
    parser.add_argument("--gpr-source-dir", type=Path,
                        help="Read-only source directory of captured .gpr records for cross-pack rekey prewarm")
    parser.add_argument("--pack", type=Path)
    parser.add_argument("--out-dir", type=Path)
    parser.add_argument("--adapter", type=int)
    parser.add_argument("--warp", action="store_true")
    parser.add_argument("--known-compute", action="store_true")
    parser.add_argument("--static-only", action="store_true")
    parser.add_argument("--host-exe", type=Path,
                        help="Use boxpcxs-host.exe for isolated prewarm workers")
    parser.add_argument("--host-jobs", type=int, default=6)
    parser.add_argument("--start-index", type=int, default=0)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--max-record-bytes", type=int)
    # CPU concurrency is configurable independently of native worker threads.
    parser.add_argument("--processes", type=int, default=min(6, max(1, (os.cpu_count() or 2) * 2 // 3)))
    parser.add_argument("--batch-size", type=int, default=40)
    parser.add_argument("--timeout", type=float, default=180)
    args = parser.parse_args()
    if args.list_graphics_targets:
        if args.start_index < 0 or (args.limit is not None and args.limit <= 0):
            parser.error("invalid target window")
        graphics_dir = args.out_dir or (
            Path(os.environ["PC_COMPAT_D3D12_PSO_CACHE_DIR"])
            if os.environ.get("PC_COMPAT_D3D12_PSO_CACHE_DIR")
            else (args.pack.resolve().parent if args.pack is not None else None)
        )
        if graphics_dir is None and args.gpr_source_dir is None:
            parser.error("--list-graphics-targets requires --out-dir, --pack, --gpr-source-dir, or PC_COMPAT_D3D12_PSO_CACHE_DIR")
        for sha, _ in select_graphics_records(graphics_dir, args.start_index, args.limit, args.pack, args.gpr_source_dir):
            print(sha)
        return 0
    if not (1 <= args.processes <= 64 and 1 <= args.batch_size <= 100 and args.timeout > 0):
        parser.error("invalid processes, batch size, or timeout")
    hosted = args.host_exe is not None
    if hosted and (args.batch_size > 40 or args.pack is None or args.warp or
                   args.adapter is not None or not 1 <= args.host_jobs <= 16):
        parser.error("hosted workers need --pack, batch-size <=40, host-jobs 1..16 "
                     "and default adapter selection")
    if args.host_exe and not args.host_exe.is_file():
        parser.error("host executable does not exist")
    if args.gpr_source_dir is not None and not args.graphics:
        parser.error("--gpr-source-dir requires --graphics")
    if args.gpr_source_dir is not None and not args.gpr_source_dir.is_dir():
        parser.error("gpr source directory does not exist")
    if args.graphics:
        if not args.host_exe or args.known_compute or args.static_only or args.max_record_bytes is not None:
            parser.error("graphics replay requires --host-exe and no compute target filters")
    elif not args.exe or not args.exe.is_file():
        parser.error("compute target selection requires --exe")
    if args.start_index < 0 or (args.limit is not None and args.limit <= 0):
        parser.error("invalid target window")
    common = []
    for name in ("pack", "out_dir", "adapter"):
        value = getattr(args, name)
        if value is not None:
            common += ["--" + name.replace("_", "-"), str(value)]
    if args.warp:
        common += ["--warp"]
    graphics_dir = None
    if args.graphics:
        graphics_dir = args.out_dir or Path(os.environ.get(
            "PC_COMPAT_D3D12_PSO_CACHE_DIR") or args.pack.resolve().parent)
        targets = select_graphics_records(
            graphics_dir, args.start_index, args.limit, args.pack, args.gpr_source_dir)
    else:
        select = [str(args.exe.resolve()), *common, "--driver-worker", "--list-targets", "--quiet"]
        if args.known_compute:
            select += ["--known-compute"]
        if args.static_only:
            select += ["--static-only"]
        if args.max_record_bytes is not None:
            select += ["--max-record-bytes", str(args.max_record_bytes)]
        if args.start_index:
            select += ["--start-index", str(args.start_index)]
        if args.limit is not None:
            select += ["--limit", str(args.limit)]
        listed = subprocess.run(select, capture_output=True, text=True, errors="replace", check=True)
        targets = [(s, int(n)) for line in listed.stdout.splitlines()
                   if line.startswith("TARGET ") for _, s, n in [line.split()]]
    if not targets:
        raise RuntimeError("no captured Graphics records" if args.graphics else "native tool returned no targets")
    # Largest first, distribute by estimated size rather than putting every
    # large shader at the tail. Native compiler still owns exact selection.
    targets.sort(key=lambda item: (-item[1], item[0]))
    batch_count = (len(targets) + args.batch_size - 1) // args.batch_size
    batches = collections.deque(
        [sha for sha, _ in targets[i::batch_count]] for i in range(batch_count)
    )
    results, failures = {}, set()
    cpu_total, cpu_samples, launches = 0.0, 0, 0
    started = time.monotonic()
    print(f"Selected {len(targets)} PSOs; {args.processes} independent processes; "
          f"up to {args.batch_size} targets per child; native jobs={1 if args.graphics else args.host_jobs if hosted else 1}", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.processes) as pool:
        active = {}
        while batches or active:
            while batches and len(active) < args.processes:
                batch = batches.popleft()
                if hosted:
                    f = pool.submit(run_host_batch, args.pack, batch, args.timeout,
                                    args.host_jobs, args.host_exe, graphics_dir, args.gpr_source_dir)
                else:
                    f = pool.submit(run_batch, args.exe.resolve(), common, batch, args.timeout)
                active[f] = batch
                launches += 1
            done, _ = concurrent.futures.wait(active, return_when=concurrent.futures.FIRST_COMPLETED)
            for f in done:
                batch = active.pop(f)
                outcome, cpu = f.result()
                if cpu is not None:
                    cpu_total += cpu
                    cpu_samples += 1
                for sha, (state, ms) in outcome.items():
                    if state == "failed":
                        failures.add(sha)
                    else:
                        results[sha] = (state, ms)
                remaining = [sha for sha in batch if sha not in outcome]
                if len(batch) == 1:
                    failures.update(remaining)
                elif remaining:
                    cut = max(1, len(remaining) // 2)
                    batches.appendleft(remaining[:cut])
                    if remaining[cut:]:
                        batches.appendleft(remaining[cut:])
                print(f"PROGRESS {len(results) + len(failures)}/{len(targets)} "
                      f"ok={len(results)} failed={len(failures)}", flush=True)
    elapsed = time.monotonic() - started
    counts = collections.Counter(state for state, _ in results.values())
    # Hosted workers currently report native creation times but not full
    # process CPU accounting. Missing measurements are not zero CPU usage.
    cpu_summary = (f"cpu={cpu_total:.2f}s ({cpu_samples}/{launches} children measured) "
                   f"average_cores={cpu_total / max(elapsed, 0.001):.2f}"
                   if cpu_samples else "cpu=unmeasured average_cores=unmeasured")
    print(f"SUMMARY total={len(targets)} cached={counts['cached']} warmed={counts['warmed']} "
          f"failed={len(failures)} processes_launched={launches} wall={elapsed:.2f}s "
          f"{cpu_summary}", flush=True)
    for sha in sorted(failures):
        print(f"FAILED {sha}", flush=True)
    for sha, (state, ms) in sorted(results.items(), key=lambda item: -item[1][1])[:10]:
        print(f"SLOW {sha} {state} {ms:.1f}ms", flush=True)
    return int(bool(failures) or len(results) != len(targets))


if __name__ == "__main__":
    raise SystemExit(main())
