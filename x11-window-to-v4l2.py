#!/usr/bin/env python3
import os
import re
import subprocess
import sys
import time


def run(*args: str) -> str:
    return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL)


def parse_client_list() -> list[str]:
    output = run("xprop", "-root", "_NET_CLIENT_LIST")
    match = re.search(r"# (.+)$", output.strip())
    if not match:
        return []
    return [window_id.strip() for window_id in match.group(1).split(",")]


def prop(window_id: str, *names: str) -> str:
    return run("xprop", "-id", window_id, *names)


def find_window_id(pid: str, title_hint: str) -> str | None:
    title_hint = title_hint.lower()
    for window_id in parse_client_list():
        try:
            info = prop(window_id, "_NET_WM_PID", "WM_CLASS", "_NET_WM_NAME", "WM_NAME")
        except subprocess.CalledProcessError:
            continue

        pid_match = re.search(r"_NET_WM_PID\(CARDINAL\) = (\d+)", info)
        if not pid_match or pid_match.group(1) != pid:
            continue

        lowered = info.lower()
        if title_hint and title_hint not in lowered and "chromium" not in lowered:
            continue
        return window_id
    return None


def main() -> int:
    if len(sys.argv) != 7:
        print(
            "Usage: x11-window-to-v4l2.py <pid> <title-hint> <device> <width> <height> <fps>",
            file=sys.stderr,
        )
        return 1

    pid, title_hint, device, width, height, fps = sys.argv[1:]

    if not subprocess.call(["bash", "-lc", "command -v ffmpeg >/dev/null 2>&1"]) == 0:
        print("Missing required command: ffmpeg", file=sys.stderr)
        return 1
    if not subprocess.call(["bash", "-lc", "command -v xprop >/dev/null 2>&1"]) == 0:
        print("Missing required command: xprop", file=sys.stderr)
        return 1

    deadline = time.time() + 15.0
    window_id = None
    while time.time() < deadline:
        window_id = find_window_id(pid, title_hint)
        if window_id:
            break
        time.sleep(0.25)

    if not window_id:
        print(f"Could not find X11 window for Chromium pid={pid}", file=sys.stderr)
        return 1

    display = os.environ.get("DISPLAY", ":0")
    print(f"Capturing X11 window {window_id} on {display} -> {device}")
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-fflags",
        "nobuffer",
        "-f",
        "x11grab",
        "-draw_mouse",
        "0",
        "-framerate",
        fps,
        "-window_id",
        window_id,
        "-i",
        display,
        "-vf",
        f"scale={width}:{height},fps={fps},format=yuyv422",
        "-pix_fmt",
        "yuyv422",
        "-f",
        "v4l2",
        device,
    ]
    return subprocess.call(cmd)


if __name__ == "__main__":
    raise SystemExit(main())
