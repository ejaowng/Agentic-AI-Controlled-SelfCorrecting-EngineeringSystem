#!/usr/bin/env python3
"""Stable binding entrypoint for the Semantic Evaluator seam.

Lives at a space-free path so SEMANTIC_EVAL_CLI="python3 /opt/.../semantic_eval_bind.py"
needs no shell quoting even when the active mission directory contains spaces.
Delegates to the local deterministic rubric scorer shipped with the scaffold.
"""
import runpy
import sys
from pathlib import Path

# The rubric scorer lives beside the scaffold validation tools.
SCORER = Path(__file__).resolve().parent / "local_semantic_eval_cli.py"

if not SCORER.exists():
    sys.stderr.write(f"semantic_eval_bind: scorer not found at {SCORER}\n")
    sys.exit(1)

# Execute the scorer as __main__ (it reads stdin, writes JSON to stdout, sets exit code).
runpy.run_path(str(SCORER), run_name="__main__")
