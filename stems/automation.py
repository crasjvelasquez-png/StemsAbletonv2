from __future__ import annotations

import os
import subprocess
import sys
import threading
import time


def osascript(script: str, timeout: int = 5, runner=subprocess.run) -> str:
    result = runner(["osascript", "-e", script], capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        error = result.stderr.strip()
        return f"ERROR: osascript failed: {error}" if error else "ERROR: osascript failed"
    return result.stdout.strip()


_APP_PATH_SCRIPT = """
tell application "System Events"
    set procs to every process whose name is "Live"
    if procs is {} then set procs to every process whose name starts with "Ableton"
    if procs is {} then return ""
    return POSIX path of (application file of item 1 of procs)
end tell"""


def find_ableton_app_path(runner=subprocess.run) -> str | None:
    """Path of the running Ableton Live app, in one osascript call.

    Modern Live's process is called "Live", so that is checked first; older
    "Ableton..." process names are the fallback inside the same script.
    """
    try:
        result = runner(
            ["osascript", "-e", _APP_PATH_SCRIPT],
            capture_output=True,
            text=True,
            timeout=3,
        )
    except Exception:
        return None
    path = (result.stdout or "").strip()
    return path or None


def live_window_snapshot(script_runner=osascript) -> str:
    raw = script_runner(
        '''
tell application "System Events"
    tell process "Live"
        set out to ""
        try
            repeat with w in every window
                set out to out & "WIN:[" & name of w & "] sheets=" & (count of sheets of w) & "\n"
                repeat with s in every sheet of w
                    set out to out & "  SHEET:[" & name of s & "]\n"
                    try
                        repeat with tf in every text field of s
                            set out to out & "    FIELD:[" & value of tf & "]\n"
                        end repeat
                    end try
                end repeat
            end repeat
        end try
        return out
    end tell
end tell''',
        timeout=8,
    )
    return raw or ""


def live_window_names_snapshot(script_runner=osascript) -> str:
    """Just Live's window names and sheet counts: what the waits need.

    Same "WIN:[name] sheets=N" lines as live_window_snapshot, without walking
    every sheet and text field on each poll.
    """
    raw = script_runner(
        '''
tell application "System Events"
    tell process "Live"
        set out to ""
        try
            repeat with w in every window
                set out to out & "WIN:[" & name of w & "] sheets=" & (count of sheets of w) & "\n"
            end repeat
        end try
        return out
    end tell
end tell''',
        timeout=5,
    )
    return raw or ""


WINDOW_POLL_SECONDS = 0.1


def wait_for_live_window(
    name: str,
    timeout: float = 8.0,
    snapshotter=live_window_names_snapshot,
    clock=time.time,
    sleep=time.sleep,
) -> bool:
    deadline = clock() + timeout
    while clock() < deadline:
        if f"WIN:[{name}]" in snapshotter():
            return True
        sleep(WINDOW_POLL_SECONDS)
    return False


def wait_for_live_frontmost(timeout: float = 1.5, script_runner=osascript) -> bool:
    """True once Ableton Live is the frontmost app (polled inside one osascript).

    Keystrokes go to whichever app is in front, so callers must not send any
    until this says yes. False means "not confirmed": fall back to waiting.
    """
    polls = max(1, int(timeout / 0.05))
    result = script_runner(
        f'''
tell application "System Events"
    repeat {polls} times
        try
            if frontmost of process "Live" then return "front"
        end try
        delay 0.05
    end repeat
end tell
return "timeout"''',
        timeout=int(timeout) + 3,
    )
    return result == "front"


def bring_process_to_front(pid: int | None = None, script_runner=osascript, background: bool = False) -> bool:
    """Bring this app's process to the front on macOS via System Events.

    background=True returns at once and runs the ~60 ms osascript on a helper
    thread, so the UI thread never blocks on it.
    """
    if sys.platform != "darwin":
        return False
    target_pid = os.getpid() if pid is None else pid
    if background:
        threading.Thread(
            target=bring_process_to_front,
            kwargs={"pid": target_pid, "script_runner": script_runner},
            daemon=True,
        ).start()
        return True
    try:
        result = script_runner(
            f'tell application "System Events" to set frontmost of first process whose unix id is {target_pid} to true',
            timeout=3,
        )
    except Exception:
        return False
    return not result.startswith("ERROR")
