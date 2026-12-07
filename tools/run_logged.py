"""tools/run_logged.py - run one service and append its output to a log file that comes back when it is deleted.

Purpose
    start-all.sh and start-all.ps1 start every service through this small runner instead of a shell redirection
    (`>> logs/agent.log 2>&1`). A shell redirection opens the log once and keeps that file open for the whole run:
    delete logs/ and, on Linux/macOS, every later line goes into a file that no longer has a name (lost); on
    Windows the folder cannot even be deleted while a service runs. This runner works differently:

        * it opens the log for each write and closes it again, so nothing holds the file open
          (on Windows too: logs/ can be deleted while everything runs);
        * a missing logs/ folder or log file is recreated with the next line, after a marker line
          "===== <time> agent.log was missing (deleted) - recreated by run_logged.py =====";
        * every FOLDER_CHECK_SECONDS (default 5; 0 = off) it also checks while the service prints nothing, so a
          deleted folder comes back within seconds even when the service is idle;
        * a log larger than LOG_MAX_MB (default 20) is moved to <name>.log.1 and a new file is started.

    The service's stdout and stderr are merged, exactly like `>> file 2>&1`. Lines that cannot be written at
    once (the file is locked for a moment by an editor or a virus scanner) are kept and written with the next one.
    The runner exits with the service's exit code. Stopping the runner (stop-all, Ctrl+C, SIGTERM) stops the
    service: the signal usually reaches both already (process group / process tree); if only the runner got it,
    it passes it on after a short grace period, and kills the service if it is still running 10 s later.

Usage
    python tools/run_logged.py logs/agent.log -- ai/.venv/bin/python -m agent_api
    python tools/run_logged.py logs/frontend.log -- npm run dev -- --hostname 127.0.0.1 --port 3010
    (the first "--" separates the log file from the command; everything after it is the command, unchanged)

Uses
    The Python standard library only, so any Python 3.10+ can run it (a service's venv or the system Python).

Used by
    start-all.sh (start_bg), start-all.ps1 (Start-Bg).

Tested by
    tools/tests/test_run_logged.py, e2e/recreate.py (deletes logs/ while the stack runs).

Outcome
    the service runs with its output appended to the log file; the runner exits with the service's exit code.
"""
from __future__ import annotations  # postponed annotations

import os  # environment, os.replace
import shutil  # shutil.which: "npm" -> npm.cmd on Windows
import signal  # SIGTERM / SIGINT handling
import subprocess  # the service process
import sys  # arguments, exit code
import threading  # periodic check + stop grace timer
from datetime import datetime  # time stamps in marker lines
from pathlib import Path  # file paths

# used here by LogFile.write
KEEP_PENDING = 10_000  # most lines kept while the log cannot be written (oldest dropped beyond that)
# used here by LogFile._rotate_if_big
ROTATE_EVERY = 200  # check the file size every N writes (a stat per line is not needed)
# used here by _stop_service
GRACE_SECONDS = 3.0  # after a stop signal: time for the service to stop on its own before the runner passes it on
# used here by _stop_service
KILL_SECONDS = 10.0  # after passing the signal on: time before the service is killed


def _number(name: str, default: float) -> float:  # used here by run
    """A numeric environment variable, or the default when unset, empty or not a number."""
    try:  # the value may be anything
        return float(os.environ.get(name, "") or default)  # "" -> default
    except ValueError:  # e.g. "five"
        return default  # ignore a bad value instead of failing to start the service


def _stamp(text: str) -> bytes:  # used here by LogFile._recreate_if_missing, LogFile._rotate_if_big
    """A marker line in the same style as start-all's banners."""
    return f"===== {datetime.now():%Y-%m-%d %H:%M:%S} {text} =====\n".encode()  # bytes, like the service output


class LogFile:  # used here by run
    """Append-only log file that is reopened for every write and recreated when it was deleted."""

    # used here by run
    def __init__(self, path: Path, max_bytes: int):  # max_bytes: rotate above this size (0 = never)
        self.path = path  # e.g. <repo>/logs/agent.log (absolute, so the service's working directory does not matter)
        self.max_bytes = max_bytes  # LOG_MAX_MB in bytes
        self._lock = threading.Lock()  # the reader loop and the periodic check write from different threads
        self._pending: list[bytes] = []  # lines not written yet (file locked for a moment)
        self._writes = 0  # writes since the last size check
        self.path.parent.mkdir(parents=True, exist_ok=True)  # first start: create logs/ quietly (no "missing" marker)
        self.path.touch(exist_ok=True)  # and an empty file if there is none yet

    def _recreate_if_missing(self) -> None:  # used here by LogFile.write
        """Create logs/ and the file with a marker line when either was deleted (caller holds the lock)."""
        if self.path.exists():  # the normal case: one stat call
            return  # nothing to do
        self.path.parent.mkdir(parents=True, exist_ok=True)  # logs/ (and parents) again
        with open(self.path, "ab") as fh:  # creates the file
            fh.write(_stamp(f"{self.path.name} was missing (deleted) - recreated by run_logged.py"))  # explain the gap

    def _rotate_if_big(self) -> None:  # used here by LogFile.write
        """Move a log over the size limit to <name>.log.1 (caller holds the lock)."""
        self._writes += 1  # one more write
        if not self.max_bytes or self._writes < ROTATE_EVERY:  # rotation off, or not time to check yet
            return  # skip the stat call
        self._writes = 0  # restart the count
        try:  # the file may be gone or locked
            if self.path.stat().st_size > self.max_bytes:  # over the limit
                os.replace(self.path, self.path.with_name(self.path.name + ".1"))  # keep one previous file
                with open(self.path, "ab") as fh:  # start the new file
                    fh.write(_stamp(f"earlier lines are in {self.path.name}.1 (LOG_MAX_MB reached)"))  # where they went
        except OSError:  # deleted or locked (e.g. Windows: someone has it open without sharing)
            pass  # try again at the next check

    def write(self, data: bytes) -> None:  # used here by LogFile.check, check
        """Append data (one or more lines); recreate the folder/file first if they are gone."""
        with self._lock:  # one writer at a time
            if data:  # an empty write is only a check
                self._pending.append(data)  # queue it behind anything not written yet
            try:  # the file may be locked for a moment, or deleted between the check and the open
                self._recreate_if_missing()  # logs/ deleted? -> back now
                if self._pending:  # something to write
                    self._rotate_if_big()  # keep the file under LOG_MAX_MB
                    with open(self.path, "ab") as fh:  # open, append, close: nothing stays open
                        fh.write(b"".join(self._pending))  # everything queued, in order
                    self._pending.clear()  # written
            except OSError:  # keep the lines and try again with the next write or check
                if len(self._pending) > KEEP_PENDING:  # do not grow without limit
                    del self._pending[: len(self._pending) - KEEP_PENDING]  # drop the oldest

    # -> nothing; recreates the folder and file when they were deleted (called every FOLDER_CHECK_SECONDS)
    def check(self) -> None:
        """Periodic check while the service is quiet: recreate the folder/file, flush queued lines."""
        self.write(b"")  # same code path, nothing new to add


def _resolve(cmd: list[str]) -> list[str]:  # used here by run
    """Find the program on PATH the way a shell would (Windows: "npm" -> ...\\npm.cmd through PATHEXT)."""
    exe = shutil.which(cmd[0]) or cmd[0]  # unchanged when it is already a path or not found (Popen reports it)
    return [exe, *cmd[1:]]  # same arguments


def run(log_path: str, cmd: list[str]) -> int:  # used here by main
    """Run cmd with its output appended to log_path; return the service's exit code."""
    log = LogFile(Path(log_path).absolute(), int(_number("LOG_MAX_MB", 20) * 1024 * 1024))  # the log file
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}  # Python services: no buffering, UTF-8
    try:  # the program may not exist
        proc = subprocess.Popen(_resolve(cmd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,  # merged output
                                stderr=subprocess.STDOUT, env=env)  # the service's errors go to the same log
    except OSError as exc:  # not found, not executable
        log.write(f"run_logged.py: cannot start {cmd[0]!r}: {exc}\n".encode())  # visible in the service's log
        return 127  # shell convention for "command not found"

    stop = threading.Event()  # set when the service has ended

    def _check_loop(interval: float) -> None:  # background thread: check the log file every interval seconds
        """Recreate the log every `interval` seconds even when the service prints nothing."""
        while not stop.wait(interval):  # returns True (and ends the loop) once stop is set
            log.check()  # folder + file exist; queued lines written

    interval = _number("FOLDER_CHECK_SECONDS", 5)  # same setting the services use for their data folders
    if interval > 0:  # 0 = no periodic check (the next line still recreates the file)
        threading.Thread(target=_check_loop, args=(interval,), name="log-check", daemon=True).start()  # background

    def _stop_service() -> None:  # stop the service (and its children) when the runner is told to stop
        """Pass a stop on to the service if it did not stop by itself, then kill it if it still runs."""
        if stop.wait(GRACE_SECONDS):  # the service ended on its own (the signal reached it too)
            return  # nothing to do
        proc.terminate()  # SIGTERM on Linux/macOS, TerminateProcess on Windows
        if not stop.wait(KILL_SECONDS):  # still running
            proc.kill()  # last resort

    def _on_signal(signum, frame) -> None:  # the signal handler signature Python requires
        """SIGTERM / SIGINT to the runner: let the service stop, without signalling it twice at once."""
        threading.Thread(target=_stop_service, name="log-stop", daemon=True).start()  # do not block the reader

    for sig in (signal.SIGTERM, signal.SIGINT):  # stop-all / kill, and Ctrl+C
        signal.signal(sig, _on_signal)  # handled in the main thread between reads
    if hasattr(signal, "SIGHUP"):  # Linux/macOS: the terminal that started it was closed
        signal.signal(signal.SIGHUP, signal.SIG_IGN)  # keep running, like nohup

    assert proc.stdout is not None  # stdout=PIPE above
    for line in iter(proc.stdout.readline, b""):  # one line at a time until the service closes its output
        log.write(line)  # append (recreating logs/ if needed)
    code = proc.wait()  # the service's exit code
    stop.set()  # end the periodic check and any stop timer
    log.check()  # write anything still queued
    return code  # passed on as the runner's exit code


def main(argv: list[str] | None = None) -> int:  # used here by  and at module level
    """Command line: run_logged.py <log file> -- <command...>"""
    args = sys.argv[1:] if argv is None else argv  # without the script name
    if len(args) < 3 or args[1] != "--":  # log file, "--", at least one command word
        print(__doc__.split("Usage")[1].split("Uses")[0].strip(), file=sys.stderr)  # the usage block
        return 2  # usage error
    return run(args[0], args[2:])  # everything after the first "--" is the command


if __name__ == "__main__":  # python tools/run_logged.py ...
    sys.exit(main())  # exit with the service's code
