#!/usr/bin/env python3
"""Validate the current catalog or explicitly replay a historical check."""
import os
from pathlib import Path
import sys

scripts = Path(__file__).resolve().parent
if sys.argv[1:] == ["--historical"]:
    snapshot = scripts.parent / "history" / "pre-personal-plans" / "scripts" / Path(__file__).name
    os.execv(sys.executable, [sys.executable, str(snapshot)])
if len(sys.argv) == 1:
    os.execv(sys.executable, [sys.executable, str(scripts / "dispatch_control.py"), "catalog-check"])
sys.exit("Usage: consistency-check.py [--historical]")
