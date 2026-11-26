#!/usr/bin/env python3
"""
Workflow PREFLIGHT check — run before executing the workflow-prompt.

The workflow-prompt.md is an LLM-orchestrated spec: the agent drives the retry loop and invokes the
deterministic validators/gates under validation/. This preflight makes a run FAIL FAST with a clear
message instead of breaking midway, by asserting that every piece the workflow depends on is present
and healthy:

  1. runtime dependency (jsonschema) importable
  2. every referenced validator (validate_*.py / fix_validator.py / validate_metrics.py) exists,
     compiles, and exposes a CLI (argparse main)
  3. every referenced *-schema.json is present and is itself a valid JSON Schema (Draft 2020-12)
  4. every referenced *.example.json is present, parses, and conforms to its sibling schema
  5. the mission's required source docs / injected env vars / constraints referenced by the gates
     are present (best-effort; missing ones are reported, not fatal, since some are hook-injected)

Exit 0 => the workflow is ready to execute. Exit 1 => at least one hard prerequisite is missing.
"""
import json
import subprocess
import sys
from pathlib import Path

MISSION = Path(__file__).resolve().parent.parent
VAL = MISSION / "validation"
PY = sys.executable

errors = []   # hard failures -> exit 1
warns = []    # soft (hook-injected / optional) -> reported only


def hard(msg):
    errors.append(msg)
    print(f"  [FAIL] {msg}")


def warn(msg):
    warns.append(msg)
    print(f"  [WARN] {msg}")


def ok(msg):
    print(f"  [ OK ] {msg}")


def _feature_doc_name():
    """Resolve the feature-doc filename from mission.env ($FEATURE_DOC) instead of
    hardcoding a per-feature title. Best-effort: mission.env may be hook-injected
    at run time, so fall back to None (reported as a soft warning) when it or the
    FEATURE_DOC key is absent. Searches the mission dir and the active-mission
    symlink used by the workflow."""
    candidates = [
        MISSION / "mission.env",
        MISSION.parent / "missions" / "active" / "mission.env",
    ]
    for env_path in candidates:
        try:
            if not env_path.exists():
                continue
            for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip() == "FEATURE_DOC":
                    return v.strip().strip('"').strip("'")
        except Exception:
            continue
    return None


# 1) runtime dependency ------------------------------------------------------
print("1) Runtime dependency")
try:
    import jsonschema  # noqa: F401
    from jsonschema import Draft202012Validator
    ok("jsonschema importable")
except Exception as exc:  # pragma: no cover
    hard(f"jsonschema not importable ({exc}); run: pip install -r validation/requirements.txt")
    print("\nPREFLIGHT RESULT: FAIL (cannot proceed without jsonschema)")
    sys.exit(1)

# 2) validators --------------------------------------------------------------
print("\n2) Deterministic validators (exist + compile + CLI)")
VALIDATORS = [
    "validate_test_planner.py", "validate_planner_quality.py",
    "validate_test_coder.py", "validate_command.py", "validate_command_security.py",
    "validate_command_integrity.py", "validate_log_download.py",
    "validate_test_analyzer.py", "validate_test_verifier.py",
    "validate_test_report_generator.py", "validate_test_rca_analyzer.py",
    "validate_rca_quality.py", "fix_validator.py", "validate_test_ticket_generator.py",
    "validate_metrics.py",
    "validate_deviation.py", "validate_plan_integrity.py",
]
for v in VALIDATORS:
    p = VAL / v
    if not p.exists():
        hard(f"missing validator: validation/{v}")
        continue
    comp = subprocess.run([PY, "-m", "py_compile", str(p)], capture_output=True, text=True)
    if comp.returncode != 0:
        hard(f"validator does not compile: validation/{v}\n        {comp.stderr.strip()}")
        continue
    # a CLI validator responds to --help with exit 0
    h = subprocess.run([PY, str(p), "--help"], capture_output=True, text=True)
    if h.returncode != 0:
        hard(f"validator has no working CLI (--help failed): validation/{v}")
    else:
        ok(f"validation/{v}")

# 3) + 4) schemas and examples ----------------------------------------------
print("\n3+4) Schemas valid + examples conform")

# (schema file, [example files that must conform])
SCHEMA_EXAMPLES = {
    "test-planner-input-schema.json": [],
    "test-planner-output-schema.json": ["test-planner-output.example.json"],
    "planner-quality-output-schema.json": ["planner-quality-output.example.json"],
    "test-coder-input-schema.json": ["test-coder-input.example.json"],
    "test-coder-output-schema.json": ["test-coder-output.example.json"],
    "command-contract-schema.json": ["command-contract.example.json"],
    "cmd-security-validator-input-schema.json": ["cmd-security-validator-input.example.json"],
    "cmd-security-validator-output-schema.json": ["cmd-security-validator-output.example.json"],
    "cmd-integrity-auditor-input-schema.json": ["cmd-integrity-auditor-input.example.json"],
    "cmd-integrity-auditor-output-schema.json": ["cmd-integrity-auditor-output.example.json"],
    "log-download-attempt-schema.json": ["log-download-attempt.example.json",
                                         "log-download-attempt.failure.example.json"],
    "test-analyzer-input-schema.json": ["test-analyzer-input.example.json"],
    "test-analyzer-output-schema.json": ["test-analyzer-output.example.json"],
    "test-verifier-input-schema.json": ["test-verifier-input.example.json"],
    "test-verifier-output-schema.json": ["test-verifier-output.example.json"],
    "test-report-generator-input-schema.json": ["test-report-generator-input.example.json"],
    "test-report-generator-output-schema.json": ["test-report-generator-output.example.json"],
    "test-rca-analyzer-input-schema.json": ["test-rca-analyzer-input.example.json"],
    "test-rca-analyzer-output-schema.json": ["test-rca-analyzer-output.example.json"],
    "rca-quality-output-schema.json": ["rca-quality-output.example.json"],
    "fix-validator-input-schema.json": ["fix-validator-input.example.json"],
    "fix-validator-output-schema.json": ["fix-validator-output.example.json",
                                         "fix-validator-output.rejected.example.json"],
    "test-ticket-generator-input-schema.json": ["test-ticket-generator-input.example.json"],
    "test-ticket-generator-output-schema.json": ["test-ticket-generator-output.example.json"],
    "critic-output-schema.json": [],
    "metrics-schema.json": ["metrics.example.json", "metrics.populated.example.json"],
    "health-score-schema.json": ["health-score.example.json"],
    "deviation-proposal-schema.json": ["deviation-proposal.example.json"],
    "deviation-result-schema.json": ["deviation-result.example.json"],
    "active-plan-schema.json": [],
    "plan-revision-schema.json": ["plan-revision.example.json"],
}

for schema_name, examples in SCHEMA_EXAMPLES.items():
    sp = VAL / schema_name
    if not sp.exists():
        hard(f"missing schema: validation/{schema_name}")
        continue
    try:
        schema = json.loads(sp.read_text())
        Draft202012Validator.check_schema(schema)
    except Exception as exc:
        hard(f"invalid JSON Schema: validation/{schema_name} ({exc})")
        continue
    validator = Draft202012Validator(schema)
    ok(f"schema OK: validation/{schema_name}")
    for ex in examples:
        ep = VAL / ex
        if not ep.exists():
            hard(f"missing example: validation/{ex}")
            continue
        try:
            inst = json.loads(ep.read_text())
        except Exception as exc:
            hard(f"example does not parse: validation/{ex} ({exc})")
            continue
        errs = list(validator.iter_errors(inst))
        if errs:
            hard(f"example does not conform to {schema_name}: validation/{ex}\n"
                 f"        {errs[0].message}")
        else:
            ok(f"example conforms: validation/{ex}")

# 5) mission sources / state files (best-effort) -----------------------------
print("\n5) Mission sources & state files (best-effort — some are hook-injected at run time)")
_feature_doc = _feature_doc_name()
_mission_checks = [
    ("mission.env", "mission env"),
    ("results", "results dir"),
    ("context", "context dir"),
    ("validation/README.md", "validation docs"),
]
if _feature_doc:
    _mission_checks.append((_feature_doc, "feature doc ($FEATURE_DOC)"))
else:
    warn("feature doc ($FEATURE_DOC) not resolved: mission.env missing or no FEATURE_DOC key "
         "(ok if injected by hook at run time)")
for rel, kind in _mission_checks:
    p = MISSION / rel
    if p.exists():
        ok(f"{kind}: {rel}")
    else:
        warn(f"{kind} not found: {rel} (ok if injected by hook at run time)")

for rel, kind in [
    ("../../constraints/test-coder-constraints.md", "coder constraints"),
    ("../../constraints/test-planner-constraints.md", "planner constraints"),
    ("../../knowledge/MOBasic.txt", "MOBasic knowledge"),
    ("../../networkNodes/DL15.txt", "DL15 snapshot"),
    ("../../networkNodes/BS1216.txt", "BS1216 snapshot"),
]:
    p = (MISSION / rel)
    if p.exists():
        ok(f"{kind}: {rel}")
    else:
        warn(f"{kind} not found: {rel} (ok if injected by hook / repo layout differs)")

# summary --------------------------------------------------------------------
print("\n" + "=" * 78)
if errors:
    print(f"PREFLIGHT RESULT: FAIL — {len(errors)} hard prerequisite(s) missing, "
          f"{len(warns)} warning(s).")
    print("The workflow is NOT ready to execute until the [FAIL] items are resolved.")
    sys.exit(1)
print(f"PREFLIGHT RESULT: PASS — all deterministic validators, schemas, and examples are ready "
      f"({len(warns)} soft warning(s)).")
print("The workflow is ready to execute: an agent can now drive workflow-prompt.md, and every "
      "gate it invokes exists and is healthy.")
sys.exit(0)
