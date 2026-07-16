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


def log(stage: str, msg: str) -> None:
    ts = datetime.datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] [{stage}] {msg}", file=sys.stderr, flush=True)


def fail(stage: str, msg: str) -> None:
    log(stage, f"FATAL: {msg}")
    raise StageError(f"[{stage}] {msg}")
