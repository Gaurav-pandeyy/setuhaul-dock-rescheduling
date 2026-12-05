"""Runs the no-network adversarial unit subset. PostgreSQL attacks use run.py instead."""
import subprocess,sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
raise SystemExit(subprocess.run([sys.executable,"-m","pytest","-q",
    "tests/test_flow.py","tests/test_openrouter.py","tests/test_core.py"],cwd=ROOT).returncode)
