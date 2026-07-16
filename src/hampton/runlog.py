"""
runlog.py

Stage-tagged logging so every failure names itself.

Lesson imported from running an unattended pipeline in production: a
harness that fails silently teaches you nothing. Every risky operation
logs (or raises) with the name of the pipeline stage that produced it.
"""
import sys
import datetime


class StageError(RuntimeError):
    """An error that identifies which pipeline stage raised it."""


_log_file = None


def set_log_file(path) -> None:
    """Mirror all subsequent log lines into a file (the run directory's
    run.log). Terminal output scrolls away; evidence should not."""
    global _log_file
    _log_file = open(path, "a")


def log(stage: str, msg: str) -> None:
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] [{stage}] {msg}"
    print(line, file=sys.stderr, flush=True)
    if _log_file is not None:
        _log_file.write(line + "\n")
        _log_file.flush()


def fail(stage: str, msg: str) -> None:
    log(stage, f"FATAL: {msg}")
    raise StageError(f"[{stage}] {msg}")
