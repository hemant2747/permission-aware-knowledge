"""tools/tests/test_run_logged.py - tests for tools/run_logged.py (the log runner used by start-all).

Purpose
    Prove the promises in run_logged.py's docstring with real processes:
        * output (stdout and stderr) is appended and the service's exit code is passed on;
        * deleting the logs folder while the service runs: the next line recreates it, with a marker line;
        * the periodic check recreates it while the service prints nothing;
        * a big log is moved to <name>.log.1;
        * a stop signal sent only to the runner still stops the service (Linux/macOS).

Usage
    python -m pytest -q tools/tests          (any Python 3.10+ with pytest; start-all's backend venv has it)

Used by
    Makefile / tasks.ps1 "test", CI job "e2e".

Outcome
    one pass/fail per test (pytest -q tools/tests, make test-tools, CI job "backend").
"""
from __future__ import annotations  # postponed annotations

import os  # environment for the runner
import shutil  # delete the logs folder
import signal  # SIGTERM
import subprocess  # start the runner
import sys  # this Python
import time  # waiting
from pathlib import Path  # paths

import pytest  # test framework

# used here by _start
RUNNER = Path(__file__).resolve().parents[1] / "run_logged.py"  # tools/run_logged.py


# used here by test_big_log_is_rotated, test_deleted_logs_folder_comes_back_with_the_next_line,
#   test_output_is_appended_and_exit_code_passed_on, test_periodic_check_recreates_the_folder_while_the_service_is_quiet
def _start(log: Path, code: str, **env: str) -> subprocess.Popen:
    """Start the runner with a small Python program as the 'service'."""
    e = {**os.environ, **env}  # extra settings for this run (FOLDER_CHECK_SECONDS, LOG_MAX_MB)
    return subprocess.Popen([sys.executable, str(RUNNER), str(log), "--", sys.executable, "-c", code], env=e)  # runner + service


# used here by test_deleted_logs_folder_comes_back_with_the_next_line,
#   test_periodic_check_recreates_the_folder_while_the_service_is_quiet, test_stop_signal_to_the_runner_alone_stops_the_service
def _wait_for(pred, seconds: float = 10.0) -> bool:
    """Poll until pred() is true or the time is up."""
    end = time.monotonic() + seconds  # deadline
    while time.monotonic() < end:  # until the deadline
        if pred():  # condition met
            return True  # done
        time.sleep(0.05)  # short pause
    return False  # timed out


# used here by test_big_log_is_rotated, test_deleted_logs_folder_comes_back_with_the_next_line,
#   test_output_is_appended_and_exit_code_passed_on, test_periodic_check_recreates_the_folder_while_the_service_is_quiet
def _text(p: Path) -> str:
    """File content, or "" when it does not exist (yet)."""
    try:  # may be missing
        return p.read_text(encoding="utf-8")  # whole file
    except FileNotFoundError:  # not there
        return ""  # treat as empty


def test_output_is_appended_and_exit_code_passed_on(tmp_path):  # collected and run by pytest
    """stdout and stderr both land in the file, after what was there; the exit code is the service's."""
    log = tmp_path / "logs" / "svc.log"  # folder does not exist yet: created quietly
    log.parent.mkdir()  # simulate start-all's banner
    log.write_text("banner\n", encoding="utf-8")  # existing content must stay
    code = "import sys; print('to stdout'); sys.stderr.write('to stderr\\n'); sys.exit(3)"  # the 'service'
    rc = _start(log, code).wait(30)  # run to completion
    out = _text(log)  # what was written
    assert rc == 3  # exit code passed on
    assert out.startswith("banner\n")  # appended, not replaced
    assert "to stdout" in out and "to stderr" in out  # both streams merged
    assert "missing" not in out  # no recreate marker on a normal run


def test_deleted_logs_folder_comes_back_with_the_next_line(tmp_path):  # collected and run by pytest
    """Delete logs/ while the service runs: its next line recreates the folder, after a marker line."""
    log = tmp_path / "logs" / "svc.log"  # target
    go = tmp_path / "go"  # the service waits for this file before its second line
    # a service that prints, waits while the test deletes logs/, then prints again
    code = (f"import pathlib, time\nprint('first line', flush=True)\n"
            f"while not pathlib.Path({str(go)!r}).exists(): time.sleep(0.05)\nprint('second line')")  # the 'service'
    proc = _start(log, code, FOLDER_CHECK_SECONDS="0")  # no periodic check: only the next line may recreate it
    assert _wait_for(lambda: "first line" in _text(log))  # first line written
    shutil.rmtree(log.parent)  # delete logs/ while the service runs
    go.touch()  # let the service print again
    assert proc.wait(30) == 0  # service ended normally
    out = _text(log)  # recreated file
    assert "second line" in out  # the line after the delete was not lost
    assert "first line" not in out  # the deleted lines stay deleted
    assert "svc.log was missing (deleted) - recreated" in out  # marker explains the gap


def test_periodic_check_recreates_the_folder_while_the_service_is_quiet(tmp_path):  # collected and run by pytest
    """The service prints nothing after the delete; the check every FOLDER_CHECK_SECONDS recreates it anyway."""
    log = tmp_path / "logs" / "svc.log"  # target
    code = "import time\nprint('hello', flush=True)\ntime.sleep(4)"  # quiet for 4 s
    proc = _start(log, code, FOLDER_CHECK_SECONDS="0.2")  # check 5 times a second
    assert _wait_for(lambda: "hello" in _text(log))  # running
    shutil.rmtree(log.parent)  # delete logs/
    assert _wait_for(log.exists, 3)  # back within a few checks, while the service is silent
    assert "recreated" in _text(log)  # with the marker line
    proc.wait(30)  # let it finish


def test_big_log_is_rotated(tmp_path):  # collected and run by pytest
    """Over LOG_MAX_MB the file moves to <name>.log.1 and a new file starts."""
    log = tmp_path / "logs" / "svc.log"  # target
    code = "for i in range(1000): print('x' * 50, i)"  # about 55 kB of output
    assert _start(log, code, LOG_MAX_MB="0.01").wait(30) == 0  # limit about 10 kB
    old = log.with_name("svc.log.1")  # the previous file
    assert old.exists()  # rotated at least once
    assert "LOG_MAX_MB reached" in _text(log)  # the new file says where the earlier lines went


# collected and run by pytest
@pytest.mark.skipif(os.name == "nt", reason="POSIX signals")
# the runner receives the stop signal: the service it started must end too
def test_stop_signal_to_the_runner_alone_stops_the_service(tmp_path):
    """SIGTERM only to the runner (not its process group): the service is stopped too, the runner exits."""
    log = tmp_path / "logs" / "svc.log"  # target
    code = "import os, time\nprint('pid', os.getpid(), flush=True)\ntime.sleep(60)"  # would run for a minute
    proc = _start(log, code)  # runner + service
    assert _wait_for(lambda: "pid " in _text(log))  # service started and reported its pid
    child = int(_text(log).split("pid ")[1].split()[0])  # the service's pid
    proc.send_signal(signal.SIGTERM)  # only the runner
    proc.wait(20)  # grace period (3 s) + the service's own stop
    assert _wait_for(lambda: not _alive(child), 5)  # the service is gone as well


def _alive(pid: int) -> bool:  # used here by test_stop_signal_to_the_runner_alone_stops_the_service
    """True while a process with this pid exists (and is not a zombie we cannot reap)."""
    try:  # signal 0 only checks
        os.kill(pid, 0)  # raises when gone
    except OSError:  # no such process
        return False  # gone
    try:  # a finished child of the runner may linger as a zombie for a moment
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:  # Linux only
            return fh.read().split()[2] != "Z"  # zombie = finished
    except OSError:  # macOS: no /proc
        return True  # still there
