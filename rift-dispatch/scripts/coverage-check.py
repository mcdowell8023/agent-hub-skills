#!/usr/bin/env python3
"""Validate the current catalog or explicitly replay a historical check."""
import os
from pathlib import Path
import sys

scripts = Path(__file__).resolve().parent
if sys.argv[1:] == ["--historical"]:
    snapshot = scripts.parent / "history" / "pre-personal-plans" / "scripts" / Path(__file__).name
    os.execv(sys.executable, [sys.executable, str(snapshot)])
print(f"历史回放请加 --historical。当前路由测试请运行 python3 -m unittest discover -s {scripts}", file=sys.stderr)
sys.exit(2)
