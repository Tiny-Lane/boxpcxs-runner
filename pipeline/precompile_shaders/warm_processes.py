"""Isolated D3D12 driver-cache prewarm with one compiler process per batch."""
import argparse
import collections
import concurrent.futures
import os
import math
from pathlib import Path
import stat
import subprocess
import tempfile
import time

def is_sha256(value):
    return len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def pack_file_identity(pack):
    info = pack.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def load_pack_plan(host, pack, timeout):
    """Ask the runtime to enumerate its validated pack index without creating a device."""
    with tempfile.TemporaryDirectory(prefix="boxpcxs-warm-list-") as directory:
        report = Path(directory) / "pack.txt"
        subprocess.run([str(host.resolve()), "warm-list", str(pack.resolve()), str(report)],
                       cwd=host.resolve().parent, check=True, timeout=timeout)
        with report.open(encoding="ascii") as stream:
            label, fingerprint = stream.readline().split()
            fingerprint = int(fingerprint)
            if label != "PACK_FINGERPRINT" or not 0 < fingerprint < (1 << 64):
                raise ValueError("invalid prewarm pack fingerprint")
            targets = {}
            for line in stream:
                label, sha, size, samplers = line.split()
                size = int(size)
                if (label != "TARGET" or not is_sha256(sha) or sha in targets or
                        size <= 0 or samplers not in {"0", "1"}):
                    raise ValueError(f"invalid prewarm pack target: {line.rstrip()}")
                targets[sha] = (size, samplers == "1")
    return fingerprint, targets


def parse_result_line(line):
    fields = line.split()
    if not fields or fields[0] != "RESULT":
        return None
    if len(fields) != 4 or fields[2] not in ("cached", "warmed", "failed"):
        raise ValueError("invalid RESULT line")
    ms = float(fields[3])
    if not math.isfinite(ms) or ms < 0:
        raise ValueError("invalid RESULT timing")
    return fields[1], (fields[2], ms)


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
        try:
            parsed = parse_result_line(line)
        except ValueError:
            return {}
        if parsed is None:
            continue
        sha, outcome = parsed
        if sha not in expected or sha in results:
            return {}
        results[sha] = outcome
    return results if set(results) == expected else {}


def parse_host_results(raw, hashes, returncode, persist_library=False):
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
    accepted = {"cached", "warmed"} if persist_library else {"warmed"}
    return results if all(state in accepted for state, _ in results.values()) else {}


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


def wait_for_persistent_host(cmd, cwd, env, timeout, report, progress):
    """Stream flushed report rows without re-opening the PSO library for every batch."""
    diagnostics = report.with_suffix(".log")
    offset = 0
    deadline = time.monotonic() + timeout
    with diagnostics.open("wb") as log, subprocess.Popen(
            cmd, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT) as child:
        while True:
            if report.is_file():
                with report.open("rb") as stream:
                    stream.seek(offset)
                    while line := stream.readline():
                        if not line.endswith(b"\n"):
                            break
                        offset += len(line)
                        try:
                            parsed = parse_result_line(line.decode("ascii"))
                        except ValueError:
                            # Ignore malformed progress. The complete report still fails validation.
                            continue
                        if parsed is not None:
                            progress(*parsed)
            if child.poll() is not None:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                child.kill()
                raise subprocess.TimeoutExpired(cmd, timeout)
            try:
                child.wait(timeout=min(0.25, remaining))
            except subprocess.TimeoutExpired:
                pass
    # The complete result is validated separately, including rows written
    # after the final polling read and the process exit/SHUTDOWN marker.
    with diagnostics.open("rb") as log:
        log.seek(max(0, diagnostics.stat().st_size - 2200))
        tail = log.read().decode("utf-8", errors="replace")
    return subprocess.CompletedProcess(cmd, child.returncode, tail, "")


def run_host_batch(pack, hashes, timeout, jobs, host_exe, graphics_dir=None, gpr_source_dir=None,
                   *, cache_dir=None, persist_library=False, progress=None):
    """Run the shared runtime compiler in an isolated BoxPCXS host process."""
    if host_exe is None:
        raise ValueError("host_exe is required for a host batch")
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="boxpcxs-host-warm-") as directory:
        root = Path(directory)
        manifest = root / "targets.txt"
        manifest.write_text("\n".join(hashes) + "\n", encoding="ascii")
        env = os.environ.copy()
        # Many independent children may warm the driver cache. Only a serial
        # controller may write the shared library, and it must request that mode.
        if persist_library:
            env["PC_COMPAT_D3D12_HOST_PREWARM_PSOLIB"] = "1"
        else:
            env.pop("PC_COMPAT_D3D12_HOST_PREWARM_PSOLIB", None)
        env["PC_COMPAT_D3D12_ASYNC_PSO_WORKERS"] = str(jobs)
        env.pop("PC_COMPAT_D3D12_HOST_PREWARM_GPR_SOURCE_DIR", None)
        env.pop("PC_COMPAT_D3D12_HOST_PREWARM_REKEY", None)
        mode = "warm-gfx" if graphics_dir is not None else "warm"
        if graphics_dir is not None:
            cache_dir = graphics_dir
        if cache_dir is not None:
            env["PC_COMPAT_D3D12_PSO_CACHE_DIR"] = str(cache_dir.resolve())
        if gpr_source_dir is not None:
            env["PC_COMPAT_D3D12_HOST_PREWARM_GPR_SOURCE_DIR"] = str(gpr_source_dir.resolve())
            env["PC_COMPAT_D3D12_HOST_PREWARM_REKEY"] = "1"
        cmd = [str(host_exe.resolve()), mode, str(pack.resolve()), str(manifest)]
        print(f"HOST_START targets={len(hashes)} jobs={jobs} "
              "mode=boxpcxs-host", flush=True)
        output = manifest.with_suffix(".txt.result")
        try:
            if progress is None:
                child = subprocess.run(cmd, cwd=host_exe.resolve().parent, env=env, capture_output=True,
                                       text=True, errors="replace", timeout=timeout)
            else:
                child = wait_for_persistent_host(cmd, host_exe.resolve().parent, env, timeout, output, progress)
        except subprocess.TimeoutExpired:
            print("HOST_END timeout; no successful persistence assumed", flush=True)
            return {}, None
        raw = output.read_text(encoding="ascii", errors="replace") if output.is_file() else ""
        results = parse_host_results(raw, hashes, child.returncode, persist_library)
        complete = bool(results)
        print(f"HOST_END exit={child.returncode} complete={complete} "
              f"results={len(results)}/{len(hashes)} wall={time.monotonic()-started:.2f}s", flush=True)
        if not persist_library or not complete:
            print(raw[-6000:] if persist_library else raw, end="", flush=True)
        if not complete:
            print((child.stdout + child.stderr)[-2200:], flush=True)
            return {}, None
        return results, None


def resolve_graphics_warm_dir(directory, fingerprint=None):
    """Resolve the pack-isolated warm_graphics_v1 directory.

    Unified no-fingerprint policy: only a readable PCSHPK01 pack with a
    non-zero fingerprint resolves to warm_graphics_v1/pack_<fingerprint>.
    Missing, unreadable, omitted, or zero-fingerprint packs return None so
    callers never guess across pack_* directories, scan legacy flat *.gpr
    files, or enumerate a populated sentinel directory. Offline direct
    directory consumers pass --gpr-source-dir explicitly.
    """
    if directory is None or not fingerprint:
        return None
    return Path(directory) / "warm_graphics_v1" / f"pack_{fingerprint:016x}"


def select_graphics_records(directory, start=0, limit=None, fingerprint=None, gpr_source_dir=None):
    """Select exact content-addressed native state records, not shader pairs."""
    if gpr_source_dir is not None:
        warm_dir = Path(gpr_source_dir)
    else:
        warm_dir = resolve_graphics_warm_dir(directory, fingerprint)
    if warm_dir is None or not warm_dir.is_dir():
        return []
    records = []
    for path in warm_dir.glob("*.gpr"):
        if not is_sha256(path.stem):
            continue
        try:
            info = path.stat()
        except FileNotFoundError:
            # A prune or atomic replacement can remove a listed entry.
            continue
        if stat.S_ISREG(info.st_mode):
            records.append((path.stem, info.st_size))
    records.sort()
    return records[start:] if limit is None else records[start:start + limit]


def run_persistent_stage(args, targets, jobs, cache_dir, graphics_dir=None):
    # Keep the potentially large library open exactly once per stage.
    # The native host bounds its in-flight compile window independently.
    hashes = [sha for sha, _ in targets]
    expected = set(hashes)
    counts = collections.Counter()
    completed = set()
    started = time.monotonic()

    def notify(sha, outcome):
        if sha not in expected or sha in completed:
            return
        completed.add(sha)
        counts[outcome[0]] += 1
        if len(completed) % 10 == 1 or len(completed) == len(targets):
            print(f"[{len(completed)}/{len(targets)}] compiled={counts['warmed']} driver_warmed=0 "
                  f"cached={counts['cached']} failed={counts['failed']} "
                  f"elapsed={time.monotonic()-started:.2f}s", flush=True)

    timeout = args.timeout * max(1, math.ceil(len(targets) / args.batch_size))
    outcome, _ = run_host_batch(args.pack, hashes, timeout, jobs, args.host_exe,
                                graphics_dir, args.gpr_source_dir, cache_dir=cache_dir,
                                persist_library=True, progress=notify)
    if not outcome:
        return 1
    # Reconcile any rows written between the final report poll and exit.
    final = collections.Counter(state for state, _ in outcome.values())
    print(f"Summary: total={len(targets)} compiled={final['warmed']} driver_warmed=0 "
          f"cached={final['cached']} failed=0 skipped=0 elapsed={time.monotonic()-started:.2f}s",
          flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--graphics", action="store_true",
                        help="Replay captured native Graphics PSO records using the native host")
    parser.add_argument("--graphics-after-compute", action="store_true",
                        help="After persistent Compute prewarm, replay captured Graphics for the same pack")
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
    parser.add_argument("--host-jobs", type=int)
    parser.add_argument("--persist-library", action="store_true",
                        help="Allow one native child at a time to update the shared PSO library")
    parser.add_argument("--skip-missing-graphics", action="store_true",
                        help="Accept a cache with no captured Graphics records yet")
    parser.add_argument("--start-index", type=int, default=0)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--max-record-bytes", type=int)
    # CPU concurrency is configurable independently of native worker threads.
    parser.add_argument("--processes", type=int, default=4)
    parser.add_argument("--batch-size", type=int, default=40)
    parser.add_argument("--timeout", type=float, default=180)
    args = parser.parse_args()
    cache_dir = args.out_dir or (
        Path(os.environ["PC_COMPAT_D3D12_PSO_CACHE_DIR"])
        if os.environ.get("PC_COMPAT_D3D12_PSO_CACHE_DIR")
        else (args.pack.resolve().parent if args.pack is not None else None)
    )
    if args.list_graphics_targets:
        if args.start_index < 0 or (args.limit is not None and args.limit <= 0):
            parser.error("invalid target window")
        if cache_dir is None and args.gpr_source_dir is None:
            parser.error("--list-graphics-targets requires --out-dir, --pack, --gpr-source-dir, or PC_COMPAT_D3D12_PSO_CACHE_DIR")
        fingerprint = None
        if args.pack is not None and args.gpr_source_dir is None:
            if not args.host_exe:
                parser.error("--pack with --list-graphics-targets requires --host-exe")
            fingerprint, _ = load_pack_plan(args.host_exe, args.pack, args.timeout)
        for sha, _ in select_graphics_records(cache_dir, args.start_index, args.limit, fingerprint, args.gpr_source_dir):
            print(sha)
        return 0
    if not (1 <= args.processes <= 64 and 1 <= args.batch_size <= 100 and args.timeout > 0):
        parser.error("invalid processes, batch size, or timeout")
    hosted = args.host_exe is not None
    host_jobs = args.host_jobs if args.host_jobs is not None else max(1, 8 // args.processes)
    if hosted and (args.batch_size > 40 or args.pack is None or args.warp or
                   args.adapter is not None or not 1 <= host_jobs <= 8):
        parser.error("hosted workers need --pack, batch-size <=40, host-jobs 1..8 "
                     "and default adapter selection")
    if (host_jobs if hosted else 1) * args.processes > 8:
        parser.error("combined PSO worker count must be at most 8")
    if args.persist_library and (not hosted or args.processes != 1):
        parser.error("--persist-library requires a single native host process")
    if args.graphics_after_compute and (not args.persist_library or args.graphics or args.known_compute or
                                        args.static_only or args.start_index or args.limit is not None or
                                        args.max_record_bytes is not None):
        parser.error("--graphics-after-compute requires unfiltered persistent Compute prewarm")
    if args.host_exe and not args.host_exe.is_file():
        parser.error("host executable does not exist")
    if args.gpr_source_dir is not None and not args.graphics:
        parser.error("--gpr-source-dir requires --graphics")
    if args.gpr_source_dir is not None and not args.gpr_source_dir.is_dir():
        parser.error("gpr source directory does not exist")
    if args.graphics:
        if not args.host_exe or args.known_compute or args.static_only or args.max_record_bytes is not None:
            parser.error("graphics replay requires --host-exe and no compute target filters")
    elif not hosted and (not args.exe or not args.exe.is_file()):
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
    pack_identity = pack_file_identity(args.pack) if args.graphics_after_compute else None
    graphics_dir = None
    if hosted and args.gpr_source_dir is None:
        fingerprint, pack_targets = load_pack_plan(args.host_exe, args.pack, args.timeout)
    else:
        fingerprint, pack_targets = None, {}
    if args.graphics:
        graphics_dir = cache_dir
        targets = select_graphics_records(
            graphics_dir, args.start_index, args.limit, fingerprint, args.gpr_source_dir)
        if not targets and args.skip_missing_graphics:
            print("Graphics prewarm skipped: no captured replay records", flush=True)
            return 0
    elif hosted:
        known = None
        if args.known_compute:
            history = cache_dir / "warm_compute_psos.txt"
            if not history.is_file():
                raise RuntimeError(f"observed Compute history is missing: {history}")
            known = {line for line in history.read_text(encoding="ascii").splitlines() if is_sha256(line)}
        targets = [(sha, size) for sha, (size, samplers) in pack_targets.items()
                   if (known is None or sha in known)
                   and (not args.static_only or samplers)
                   and (args.max_record_bytes is None or size <= args.max_record_bytes)]
        # Match the legacy selector's ascending size/identity window before
        # distributing large/short compiles across workers below.
        targets.sort(key=lambda item: (item[1], item[0]))
        stop = None if args.limit is None else args.start_index + args.limit
        targets = targets[args.start_index:stop]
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
        listed = subprocess.run(select, capture_output=True, text=True, errors="replace", check=True,
                                timeout=args.timeout)
        targets = [(s, int(n)) for line in listed.stdout.splitlines()
                   if line.startswith("TARGET ") for _, s, n in [line.split()]]
    if not targets:
        raise RuntimeError("no captured Graphics records" if args.graphics else "native tool returned no targets")
    # Largest first, distribute by estimated size rather than putting every
    # large shader at the tail. Native compiler still owns exact selection.
    targets.sort(key=lambda item: (-item[1], item[0]))
    if args.persist_library:
        status = run_persistent_stage(args, targets, host_jobs, cache_dir, graphics_dir)
        if status or not args.graphics_after_compute:
            return status
        # Keep the two native stages on the pack selected by the original
        # warm-list even when an outside build replaces the file in place.
        if pack_file_identity(args.pack) != pack_identity:
            raise RuntimeError("shader pack changed during Compute prewarm")
        print("Starting captured Graphics PSO prewarm...", flush=True)
        graphics_targets = select_graphics_records(cache_dir, fingerprint=fingerprint)
        if not graphics_targets:
            print("Graphics prewarm skipped: no captured replay records", flush=True)
            return 0
        graphics_targets.sort(key=lambda item: (-item[1], item[0]))
        return run_persistent_stage(args, graphics_targets, 1, cache_dir, cache_dir)
    batch_count = (len(targets) + args.batch_size - 1) // args.batch_size
    batches = collections.deque(
        [sha for sha, _ in targets[i::batch_count]] for i in range(batch_count)
    )
    results, failures = {}, set()
    counts = collections.Counter()
    cpu_total, cpu_samples, launches = 0.0, 0, 0
    started = time.monotonic()
    print(f"Selected {len(targets)} PSOs; {args.processes} independent processes; "
          f"up to {args.batch_size} targets per child; native jobs={host_jobs if hosted else 1}", flush=True)
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.processes) as pool:
        active = {}
        while batches or active:
            while batches and len(active) < args.processes:
                batch = batches.popleft()
                if hosted:
                    f = pool.submit(run_host_batch, args.pack, batch, args.timeout,
                                    host_jobs, args.host_exe, graphics_dir, args.gpr_source_dir,
                                    cache_dir=cache_dir)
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
                        counts[state] += 1
                remaining = [sha for sha in batch if sha not in outcome]
                if len(batch) == 1:
                    failures.update(remaining)
                elif remaining:
                    cut = max(1, len(remaining) // 2)
                    batches.appendleft(remaining[:cut])
                    if remaining[cut:]:
                        batches.appendleft(remaining[cut:])
                print(f"[{len(results) + len(failures)}/{len(targets)}] compiled=0 "
                      f"driver_warmed={counts['warmed']} cached={counts['cached']} failed={len(failures)} "
                      f"elapsed={time.monotonic()-started:.2f}s", flush=True)
    elapsed = time.monotonic() - started
    # Hosted workers currently report native creation times but not full
    # process CPU accounting. Missing measurements are not zero CPU usage.
    cpu_summary = (f"cpu={cpu_total:.2f}s ({cpu_samples}/{launches} children measured) "
                   f"average_cores={cpu_total / max(elapsed, 0.001):.2f}"
                   if cpu_samples else "cpu=unmeasured average_cores=unmeasured")
    print(f"Summary: total={len(targets)} compiled=0 driver_warmed={counts['warmed']} "
          f"cached={counts['cached']} failed={len(failures)} skipped=0 elapsed={elapsed:.2f}s "
          f"processes_launched={launches} "
          f"{cpu_summary}", flush=True)
    for sha in sorted(failures):
        print(f"FAILED {sha}", flush=True)
    for sha, (state, ms) in sorted(results.items(), key=lambda item: -item[1][1])[:10]:
        print(f"SLOW {sha} {state} {ms:.1f}ms", flush=True)
    return int(bool(failures) or len(results) != len(targets))


if __name__ == "__main__":
    raise SystemExit(main())
