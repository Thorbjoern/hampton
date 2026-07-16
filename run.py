#!/usr/bin/env python3
"""
Launcher that needs no installed package -- runs straight from the repo.

    HAMPTON_MODEL=gpt-5-mini python run.py    # cheap iteration run
    python run.py                             # real run (gpt-5.4)
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from hampton.simulation import run_simulation

if __name__ == "__main__":
    run_simulation()
