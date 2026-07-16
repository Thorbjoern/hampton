#!/usr/bin/env python3
"""
run_matrix.py -- the experiment's run matrix.

Runs N scene-1 games per arm (vanilla and structure), alternating arms to
control for time-of-day drift, each into its own folder under a single
matrix directory. Failure-tolerant: a crashed run is logged and skipped,
the matrix continues. Resumable: re-running the same matrix directory
skips runs that already completed (their folder contains state_delta.txt).

    python run_matrix.py 10                     # 10 vanilla + 10 structure
    python run_matrix.py 10 --workers 3         # 3 games in parallel
    python run_matrix.py 10 --dir runs/matrix-a # name / resume a matrix

Analyze afterwards:

    python analyze_runs.py runs/<matrix-dir>
"""
import argparse
import os
import sys
import datetime
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

ROOT = Path(__file__).resolve().parent


def one_run(arm: str, out_dir: str) -> tuple[str, bool, str]:
    """Executed in a worker process: one full game on one arm."""
    os.environ["HAMPTON_ARM"] = arm
    from hampton.simulation import run_simulation  # import after env is set

    try:
        run_simulation(scene=1, out_dir=out_dir)
        return (out_dir, True, "")
    except Exception as e:  # keep the matrix alive
        return (out_dir, False, f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("n", type=int, help="runs per arm")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--dir", default=None, help="matrix directory (default: runs/matrix-<timestamp>)")
    args = ap.parse_args()

    matrix_dir = Path(args.dir) if args.dir else ROOT / "runs" / (
        "matrix-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    )
    matrix_dir.mkdir(parents=True, exist_ok=True)

    # Alternate arms so neither arm owns a time block.
    jobs = []
    for i in range(args.n):
        for arm in ("vanilla", "structure"):
            out = matrix_dir / f"{arm}-{i + 1:02d}"
            if (out / "state_delta.txt").exists():
                print(f"skip (already complete): {out.name}")
                continue
            jobs.append((arm, str(out)))

    if not jobs:
        print("nothing to do -- matrix complete")
        return

    print(f"{len(jobs)} runs to execute -> {matrix_dir}")
    done = failed = 0
    pool = ProcessPoolExecutor(max_workers=args.workers)
    try:
        futures = {pool.submit(one_run, arm, out): (arm, out) for arm, out in jobs}
        for fut in as_completed(futures):
            out_dir, ok, err = fut.result()
            name = Path(out_dir).name
            if ok:
                done += 1
                print(f"DONE  {name}  ({done + failed}/{len(jobs)})")
            else:
                failed += 1
                print(f"FAIL  {name}  ({done + failed}/{len(jobs)})\n{err}")
        pool.shutdown(wait=True)
    except KeyboardInterrupt:
        # Ctrl-C must actually stop the spending: terminate the worker
        # processes instead of orphaning them mid-API-call. Interrupted
        # runs have no state_delta.txt and are retried on resume.
        print("\ninterrupted -- terminating worker processes...")
        for proc in pool._processes.values():
            proc.terminate()
        pool.shutdown(wait=False, cancel_futures=True)
        print(f"stopped: {done} complete, {failed} failed; resume with --dir {matrix_dir}")
        return

    print(f"\nmatrix finished: {done} complete, {failed} failed -> {matrix_dir}")
    if failed:
        print("re-run the same command to retry failed runs (completed ones are skipped)")


if __name__ == "__main__":
    main()
