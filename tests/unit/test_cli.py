"""Unit tests for Skynet CLI commands (reset, seed, demo)."""

from pathlib import Path
from app.db.session import resolve_db_path
import subprocess
import sys


def test_cli_reset_and_seed():
    """Verify cli.py reset and seed execute without errors."""
    res_reset = subprocess.run([sys.executable, "cli.py", "reset"], capture_output=True, text=True)
    assert res_reset.returncode == 0
    assert "Database reset successfully" in res_reset.stdout

    res_seed = subprocess.run([sys.executable, "cli.py", "seed"], capture_output=True, text=True)
    assert res_seed.returncode == 0
    assert "Database seeded successfully" in res_seed.stdout


def test_cli_demo_level1():
    """Verify cli.py demo --level 1 executes successfully."""
    res = subprocess.run([sys.executable, "cli.py", "demo", "D1", "--level", "1"], capture_output=True, text=True)
    assert res.returncode == 0
    assert "Level 1 run completed. Status: completed" in res.stdout
    assert "Zero database mutations committed" in res.stdout


def test_cli_demo_level2():
    """Verify cli.py demo --level 2 executes successfully."""
    res = subprocess.run([sys.executable, "cli.py", "demo", "D1", "--level", "2"], capture_output=True, text=True)
    assert res.returncode == 0
    assert "ATOMIC APPLY SUCCESS!" in res.stdout
    assert "Idempotent replay verified" in res.stdout
    assert "STALE APPLY SAFELY BLOCKED" in res.stdout
