"""Use ngfx-capture as the mapped runner's native-host diagnostic launcher."""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import psutil


def command_for(nsight: Path, host: Path, workdir: str, title: str, prepared: str, destination: Path) -> list[str]:
    command = [
        str(nsight), "--exe", str(host), "--working-dir", workdir, "--output-dir", str(destination.parent),
        "--output-file", destination.name, "--frame-count", "1", "--no-hud", "--no-bundle-replayer",
        "--non-portable", "--compression-library-zstd", "--terminate-after-capture",
    ]
    if os.environ.get("BOXPCXS_NSIGHT_ALLOW_LOW_OUTPUT_SPACE") == "1":
        command.append("--no-low-disk-space-check")
    countdown = os.environ.get("BOXPCXS_NSIGHT_CAPTURE_COUNTDOWN_MS")
    if countdown is None:
        command.append("--capture-hotkey")
    else:
        if not countdown.isdecimal() or int(countdown) <= 0:
            raise ValueError("BOXPCXS_NSIGHT_CAPTURE_COUNTDOWN_MS must be a positive integer")
        command.extend(("--capture-countdown-timer", countdown))
    # Nsight's --args consumes a vector of arguments, so keep it last.
    return command + ["--args", "run-prepared-exe", title, prepared]


def hosted_processes(host: Path, prepared: str, launch_time: float):
    """Identify only the process for this run's private prepared title image."""
    for process in psutil.process_iter(["exe", "cmdline", "create_time"]):
        row = process.info
        exe, args, started = row["exe"], row["cmdline"], row["create_time"]
        if (exe and args and started and started >= launch_time - 1
                and os.path.normcase(exe) == os.path.normcase(str(host))
                and any(os.path.normcase(arg) == os.path.normcase(prepared) for arg in args[1:])):
            yield process


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-debugger", action="store_true", required=True)
    parser.add_argument("--hosted-image", metavar=("TITLE", "PREPARED"), nargs=2, required=True)
    parser.add_argument("target", type=Path)
    parser.add_argument("dll_dir")
    parser.add_argument("workdir")
    parser.add_argument("timeout_ms", type=int)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    if args.target.name.lower() != "boxpcxs-host.exe" or args.timeout_ms < 1000:
        parser.error("Nsight capture requires a native BoxPCXS host and a positive timeout")
    default_dir = Path(os.environ["ProgramFiles"]) / "NVIDIA Corporation" / "Nsight Graphics 2026.4.1"
    default_exe = default_dir / "host" / "windows-desktop-nomad-x64" / "ngfx-capture.exe"
    nsight = Path(os.environ.get("BOXPCXS_NSIGHT_CAPTURE_EXE", str(default_exe))).resolve(strict=True)
    title, prepared = args.hosted_image
    host = args.target.resolve(strict=True)
    destination = args.report.resolve().with_name("boxpcxs-scene.ngfx-capture")
    if destination.exists():
        raise ValueError(f"Capture already exists: {destination}")
    env = os.environ.copy()
    env["PATH"] = args.dll_dir + os.pathsep + env.get("PATH", "")
    launch_time = time.time()
    started = time.monotonic()
    deadline = started + args.timeout_ms / 1000
    status = 1
    summary = "Nsight capture did not produce a file"
    pid = None
    pid_file = os.environ.get("BOXPCXS_NSIGHT_PID_FILE")
    command = command_for(nsight, host, args.workdir, title, prepared, destination)
    print(subprocess.list2cmdline(command), flush=True)
    with subprocess.Popen(command, env=env, cwd=args.workdir) as capture:
        try:
            while capture.poll() is None and time.monotonic() < deadline:
                if pid is None:
                    pid = next((child.pid for child in hosted_processes(host, prepared, launch_time)), None)
                    if pid is not None and pid_file:
                        # Let the resource guard see the hosted process before the first Present.
                        Path(pid_file).write_text(json.dumps({"pid": pid, "image": str(host)}), encoding="utf-8")
                time.sleep(0.25)
            if capture.poll() is None:
                summary = "Nsight capture timed out before reporting a complete file"
            elif capture.returncode != 0:
                summary = f"Nsight capture launcher failed, exit {capture.returncode}"
            elif destination.is_file() and destination.stat().st_size:
                summary = f"Nsight capture saved {destination.name}"
                status = 0
        finally:
            for child in hosted_processes(host, prepared, launch_time):
                try:
                    child.kill()
                    child.wait(5)
                except psutil.NoSuchProcess:
                    pass
            if capture.poll() is None:
                capture.kill()
                capture.wait(5)
    elapsed_ms = round((time.monotonic() - started) * 1000)
    report = ["DEBUGGER_MODE no-debugger", f"TARGET {host}", f"HOSTED_TITLE {title}",
              f"PREPARED_IMAGE {prepared}"]
    if pid is not None:
        report.append(f"PROCESS_STARTED pid={pid}")
    report.extend((f"CAPTURE_ELAPSED_MS {elapsed_ms}", f"SUMMARY {summary}"))
    args.report.write_text("\n".join(report) + "\n", encoding="utf-8")
    print(summary)
    return status


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, psutil.Error) as error:
        print(f"Nsight diagnostic: {error}", file=sys.stderr)
        raise SystemExit(2)
