#!/usr/bin/env python3
"""Offline verification for the bounded-retry probe hardening in
generate_test_coder_input.py. No live network: _run and time.sleep are mocked.

Covers:
  1. immediate success (no retry, no transient flag)
  2. transient failure then recovery (retries, succeeds, transient flag set)
  3. persistent transient timeout (exhausts attempts, fail-closed, transient flag)
  4. authentication failure (NOT retried, fail-closed, transient flag NOT set)
  5. shared endpoint: two probes hitting the same host each retry independently
"""
import importlib.util, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("g", HERE / "generate_test_coder_input.py")
g = importlib.util.module_from_spec(spec); spec.loader.exec_module(g)

# Capture sleep calls instead of actually sleeping; advance a fake clock so the
# budget logic is exercised deterministically.
_fake_now = [0.0]
_sleeps = []
def fake_sleep(s):
    _sleeps.append(s); _fake_now[0] += s
# monotonic advances by sleeps only (probe execution assumed ~instant in test)
g_time = time
orig_monotonic = time.monotonic
orig_sleep = time.sleep

def patch_time():
    time.monotonic = lambda: _fake_now[0]
    time.sleep = fake_sleep
def unpatch_time():
    time.monotonic = orig_monotonic
    time.sleep = orig_sleep

def run_case(name, responses, expect_ok, expect_attempts, expect_transient,
             expect_sleeps=None, attempts=3, budget=60.0):
    """responses: list of (ok, out) returned by successive _run calls."""
    calls = {"n": 0}
    def fake_run(cmd, timeout=25):
        i = min(calls["n"], len(responses) - 1)
        calls["n"] += 1
        return responses[i]
    g._run = fake_run
    _sleeps.clear(); _fake_now[0] = 0.0
    patch_time()
    try:
        ok, out, transient = g._run_with_retry(["x"], timeout=10, attempts=attempts, budget=budget)
    finally:
        unpatch_time()
    errs = []
    if ok != expect_ok: errs.append(f"ok={ok} expected {expect_ok}")
    if calls["n"] != expect_attempts: errs.append(f"attempts={calls['n']} expected {expect_attempts}")
    if transient != expect_transient: errs.append(f"transient={transient} expected {expect_transient}")
    if expect_sleeps is not None and _sleeps != expect_sleeps:
        errs.append(f"sleeps={_sleeps} expected {expect_sleeps}")
    status = "PASS" if not errs else "FAIL"
    print(f"[{status}] {name}: attempts={calls['n']} ok={ok} transient={transient} sleeps={_sleeps}")
    for e in errs: print(f"        - {e}")
    return not errs

TIMEOUT = (False, "ssh: connect to host 10.0.0.1 port 22: Connection timed out")
REFUSED = (False, "ssh: connect to host 10.0.0.1 port 22: Connection refused")
AUTH    = (False, "Permission denied, please try again.")
OKRESP  = (True,  "Total: 14394 MOs")

all_ok = True

# 1. immediate success — no retry, no transient
all_ok &= run_case("immediate success", [OKRESP], True, 1, False, expect_sleeps=[])

# 2. transient then recovery — fail once (transient), backoff 5s, then succeed
all_ok &= run_case("transient then recovery", [TIMEOUT, OKRESP], True, 2, True, expect_sleeps=[5.0])

# 2b. two transient then recovery — 5s, 10s backoff, succeed on 3rd
all_ok &= run_case("two transient then recovery", [TIMEOUT, REFUSED, OKRESP], True, 3, True,
                   expect_sleeps=[5.0, 10.0])

# 3. persistent timeout — exhaust 3 attempts, fail-closed, transient flagged
all_ok &= run_case("persistent timeout", [TIMEOUT, TIMEOUT, TIMEOUT], False, 3, True,
                   expect_sleeps=[5.0, 10.0])

# 4. auth failure — never retried, fail-closed, transient NOT set
all_ok &= run_case("auth failure (no retry)", [AUTH, OKRESP], False, 1, False, expect_sleeps=[])

# 5. budget cap — persistent timeout with a tiny budget stops before all attempts
#    budget=4s < first backoff 5s -> no retry started (1 attempt), fail-closed
all_ok &= run_case("budget too small to retry", [TIMEOUT, OKRESP], False, 1, True,
                   expect_sleeps=[], budget=4.0)

# 6. shared endpoint independence: simulate two separate probe calls to same host.
#    Each _run_with_retry call maintains its own attempt/budget state.
def shared_endpoint():
    # probe A: transient then ok ; probe B: immediate ok
    seqA = [TIMEOUT, OKRESP]; seqB = [OKRESP]
    for label, seq, exp_att, exp_trans in (("A", seqA, 2, True), ("B", seqB, 1, False)):
        calls = {"n": 0}
        g._run = (lambda s: (lambda cmd, timeout=25: (s[min(calls["n"], len(s)-1)], calls.__setitem__("n", calls["n"]+1))[0]))(seq)
        _sleeps.clear(); _fake_now[0] = 0.0
        patch_time()
        try:
            ok, out, transient = g._run_with_retry(["x"], timeout=10)
        finally:
            unpatch_time()
        ok_case = (calls["n"] == exp_att and transient == exp_trans)
        print(f"[{'PASS' if ok_case else 'FAIL'}] shared endpoint probe {label}: attempts={calls['n']} transient={transient}")
        if not ok_case: return False
    return True
all_ok &= shared_endpoint()

print("\n=== OVERALL:", "ALL PASS" if all_ok else "FAILURES PRESENT", "===")
sys.exit(0 if all_ok else 1)
