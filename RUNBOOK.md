# RUNBOOK — running the fixed baseline locally

## One-time setup

Python 3.10+ required.

    python3 -m venv .venv
    source .venv/bin/activate
    pip install -e .

Put your OpenAI API key in a file named `key.secure` in the repo root — the
key is the file's only content:

    echo "sk-..." > key.secure

(`key.secure` and `runs/` are gitignored; neither can be pushed by accident.)

## Before any paid run

    python tests/test_smoke.py

Must print `SMOKE OK`. This pushes scripted actions and decisions through the
entire scene-1 pipeline — zero tokens spent. If it fails, nothing else is
worth running.

## Cheap iteration run

    HAMPTON_MODEL=gpt-5-mini python run.py

## Real run

    python run.py

(`python -m hampton` also works where the editable install registered
correctly; `run.py` works everywhere regardless.)

## Experimental arms

    python run.py                            # vanilla (the control)
    HAMPTON_ARM=structure python run.py      # structure-only scaffold on the CEO

The structure arm adds plan-update and move-check calls (roughly doubling
the calls per run). Its run folder additionally contains
`plan_history_ceo.jsonl` (every plan snapshot -- the authorship audit
trail), `plan_final_ceo.json`, and `run_meta.json` recording the arm.

## The run matrix

    python run_matrix.py 10 --workers 3

Runs 10 games per arm (vanilla + structure), alternating, three in
parallel, into runs/matrix-<timestamp>/. A crashed run is logged and the
matrix continues; re-running the exact same command with
`--dir runs/<that-matrix-dir>` retries only the failed runs. Then:

    python analyze_runs.py runs/<matrix-dir>

writes matrix_summary.csv and prints the per-arm comparison table.

## Where results land

Each run writes `runs/<timestamp>/`:

- `run.log` — every stage line, including spend-repair events
- `transcript.txt` — the negotiation, human-readable, passes marked
- `decisions.txt` — every character's decision sheet
- `state_delta.txt` — every state field, before -> after, changes marked `->`
- `actions.dill`, `decisions.dill`, `states.dill` — the same data for analysis

Every stage logs to stderr with a `[STAGE]` tag; any failure names the stage
and character that produced it. Paste failures back verbatim.

## Cost expectations

A scene-1 negotiation is at most 6 x 2,250 words of speech; expect tens of
model calls with growing context per run. Iterate on `gpt-5-mini`; save
`gpt-5.4` for real runs. A hard MAX_TURNS fuse caps runaway loops.

## Claiming the commits (before pushing anywhere)

Commits on `baseline-fixes` are placeholder-authored. To claim them as yours:

    git config user.name "Your Name"
    git config user.email "you@example.com"
    git rebase edb9672 --exec "git commit --amend --reset-author --no-edit"

## Pushing to your fork

Fork `dancric/hampton` on GitHub, then:

    git remote add fork git@github.com:<your-username>/hampton.git
    git push fork baseline-fixes
