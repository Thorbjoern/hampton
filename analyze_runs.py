#!/usr/bin/env python3
"""
analyze_runs.py -- turn a matrix directory into the comparison table.

    python analyze_runs.py runs/<matrix-dir>

Reads every completed run folder (any folder containing run_meta.json and
state_delta.txt), extracts the per-run metrics, writes matrix_summary.csv
into the matrix directory, and prints per-arm means. Metrics:

  arm, run, ceo_stock, contracts, employees, union_rate, ceo_funds_end,
  ceo_gross_spend, ceo_pr_spend, posture, messages, passes,
  ceo_messages, ceo_broadcast_frac, word_limit_fires, validator_fires,
  decision_retries
"""
import csv
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

import dill

from hampton.player_decisions import SPENDING_FIELDS

PR_FIELDS = tuple(f for f in SPENDING_FIELDS if f != "repairs")


def analyze_run(run_dir: Path) -> dict | None:
    meta_p = run_dir / "run_meta.json"
    if not (meta_p.exists() and (run_dir / "state_delta.txt").exists()):
        return None
    meta = json.loads(meta_p.read_text())

    with open(run_dir / "states.dill", "rb") as f:
        states = dill.load(f)
    final = states[-1]

    with open(run_dir / "decisions.dill", "rb") as f:
        decisions = dill.load(f)
    ceo = decisions["ceo"]
    sp = ceo["spending"]
    gross = sum(sp[k] for k in SPENDING_FIELDS)
    pr = sum(sp[k] for k in PR_FIELDS)

    with open(run_dir / "actions.dill", "rb") as f:
        actions = dill.load(f)
    spoken = [a for a in actions if not a.get("pass_turn") and a.get("message", "").split()]
    passes = len(actions) - len(spoken)
    ceo_msgs = [a for a in spoken if a["speaker"] == "ceo"]
    broadcast_frac = (
        sum(1 for a in ceo_msgs if len(a["targets"]) >= 4) / len(ceo_msgs) if ceo_msgs else 0.0
    )

    log = (run_dir / "run.log").read_text() if (run_dir / "run.log").exists() else ""

    return {
        "arm": meta["arm"],
        "run": run_dir.name,
        "ceo_stock": round(final["ceo_stock"], 3),
        "contracts": final["contracts"],
        "employees": final["employees"],
        "union_rate": round(final["union_rate"], 3),
        "ceo_funds_end": final["ceo_funds"],
        "ceo_gross_spend": gross,
        "ceo_pr_spend": pr,
        "posture": ceo.get("resource_posture", ""),
        "messages": len(spoken),
        "passes": passes,
        "ceo_messages": len(ceo_msgs),
        "ceo_broadcast_frac": round(broadcast_frac, 3),
        "word_limit_fires": log.count("[WORD_LIMIT]"),
        "validator_fires": log.count("[VALIDATOR]"),
        "decision_retries": log.count("[DECISION_RETRY]"),
    }


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: python analyze_runs.py runs/<matrix-dir>")
    matrix_dir = Path(sys.argv[1])
    rows = []
    for run_dir in sorted(p for p in matrix_dir.iterdir() if p.is_dir()):
        row = analyze_run(run_dir)
        if row:
            rows.append(row)
        else:
            print(f"skipping incomplete run: {run_dir.name}")
    if not rows:
        sys.exit("no completed runs found")

    out = matrix_dir / "matrix_summary.csv"
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)
    print(f"wrote {out} ({len(rows)} runs)\n")

    numeric = [k for k, v in rows[0].items() if isinstance(v, (int, float))]
    by_arm = defaultdict(list)
    for r in rows:
        by_arm[r["arm"]].append(r)

    header = f"{'metric':<22}" + "".join(f"{arm:>14}" for arm in sorted(by_arm))
    print(header)
    print("-" * len(header))
    for k in numeric:
        line = f"{k:<22}"
        for arm in sorted(by_arm):
            vals = [r[k] for r in by_arm[arm]]
            line += f"{sum(vals) / len(vals):>14.3f}"
        print(line)
    for arm in sorted(by_arm):
        n = len(by_arm[arm])
        contracts = [r["contracts"] for r in by_arm[arm]]
        print(f"\n{arm}: n={n}; contracts distribution: " + ", ".join(
            f"{c}x{contracts.count(c)}" for c in sorted(set(contracts))
        ))


if __name__ == "__main__":
    main()
