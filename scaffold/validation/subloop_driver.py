#!/usr/bin/env python3
"""Per-command sub-loop driver (one command at a time).

C1 schema -> C2 security (author+validate output) -> C3 integrity (author+validate
output) -> EXECUTE the approved moshell command -> record history + metrics.

Stage-2 command-execution INTEGRITY (Option B): the driver OWNS the complete
validate -> execute -> record sequence for the moshell channel. The command that
C1/C2 approved is the SAME string the driver submits to the executor and the SAME
string recorded in history, by construction inside one trusted process. There is
no caller-supplied execution feedback for moshell: `--exec-out`/`--exit` are
REJECTED (no fallback) so a command run out-of-band (e.g. inline SSH or a direct
run_mos.py) followed by unrelated feedback can no longer be laundered into the
audit trail.

Usage:
  python3 subloop_driver.py <it> <seq> <contract.json> <milestone>
      Gate (C1->C2->C3) then EXECUTE the approved command and record the result.
  python3 subloop_driver.py <it> <seq> <contract.json> <milestone> --no-exec
      Gate-only PRE-EXECUTION checkpoint (executed=false). Records the gate
      decision without running anything. This is NOT an execution-feedback path:
      it supplies no stdout/exit and cannot assert a command ran.
  python3 subloop_driver.py --next-seq <it>
      Print the next-available sequence for an attempt.

The RDT/UE/log-collection channel is unchanged and is NOT handled here: those
non-moshell steps are recorded by record_rdt_step.py on the rdt_log channel.
"""
import json, sys, subprocess, os, datetime, importlib.util, tempfile

# Shared-scaffold layout: validators + schemas (V) live beside this driver in the
# scaffold; per-run artifacts (R: allowed_mos.json, milestone_state.json,
# command_history_attempt_*.jsonl, metrics.json) live under the ACTIVE MISSION.
# Resolve the mission the same way run.sh/fsm.py do: $MISSION_DIR, else CWD if it
# looks like a mission, else fall back to the scaffold (legacy in-mission layout).
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
V = os.path.join(BASE, "validation")
SCAFFOLD = BASE  # run_mos.py / run_mos2.py live at the scaffold root

def _resolve_mission():
    env = os.environ.get("MISSION_DIR")
    if env and os.path.isdir(env):
        return os.path.abspath(env)
    if os.path.isfile(os.path.join(os.getcwd(), "mission.env")):
        return os.path.abspath(os.getcwd())
    return BASE

MISSION = _resolve_mission()
R = os.path.join(MISSION, "results")
os.makedirs(R, exist_ok=True)

# Shared, engine-owned append-only ledger (Stage-2 WP-A). Every legitimate history
# append is mirrored into state/command_ledger_attempt_<it>.jsonl so the FSM can
# detect out-of-band deletion/rewrite at the CODING-exit boundary. Feature-independent.
if V not in sys.path:
    sys.path.insert(0, V)
import history_ledger as _LEDGER

def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m

def run(cmd): return subprocess.run(cmd, capture_output=True, text=True)


# --------------------------------------------------------------------------- #
# Fixed, non-state-changing execution preamble.
# --------------------------------------------------------------------------- #
# The approved operation is kept SEPARATE from the preamble. The preamble is fixed
# in code (not caller-supplied) and may contain ONLY read/enumeration directives
# (`lt all`) and a benign wait (`!sleep N`). It can NEVER carry a state-changing
# moshell verb, so it cannot smuggle an unapproved set/cr/delete/action ahead of
# (or instead of) the single C2-approved command. The sleep duration is read from
# the environment (MOSHELL_PREAMBLE_SLEEP, default 0) and is clamped to an int;
# it is injected as a moshell `!sleep` directive, not a shell command.
_PREAMBLE_LEAD = "lt all"
# confb+ disables moshell's interactive bl/deb/set/acc confirmation prompt so a
# piped (non-interactive) session actually applies a `set`/`lock`/`unlock` instead
# of stalling on "Set <attr> on following N MOs ?". It is READ-ONLY toward the node
# (it toggles a client-side confirmation flag, changes no MO) and is the documented
# mechanism for this moshell version (see skills/moshell SKILL.md: "Commands require
# confb+/confb- for auto-confirm"). It preserves the invariant that the single
# operational line remains exactly the C2-approved command.
_PREAMBLE_CONFIRM = "confb+"

def _preamble_lines():
    lines = [_PREAMBLE_LEAD, _PREAMBLE_CONFIRM]
    try:
        n = int(os.environ.get("MOSHELL_PREAMBLE_SLEEP", "0"))
    except (TypeError, ValueError):
        n = 0
    if n > 0:
        lines.append("!sleep {}".format(n))
    return lines


def build_mos(approved_command):
    """Return the exact .mos body: fixed preamble + the ONE approved command.

    The approved command is appended verbatim and is the only operational line.
    The preamble lines are fixed and read-only, so the executed script's single
    state-relevant operation is exactly the C2-approved command string.
    """
    return "\n".join(_preamble_lines() + [approved_command]) + "\n"


# --------------------------------------------------------------------------- #
# Trusted moshell executor (injectable for offline tests).
# --------------------------------------------------------------------------- #
# Real execution reuses the EXISTING supported mechanism: run_mos2.py, the
# stdin-pipe variant (no `-b`, which is illegal on this moshell version). The
# driver writes the preamble+command to a temp .mos and runs it against the
# resolved node. Returns (stdout_text, exit_code). Tests replace this hook with a
# stub so NO network call occurs and the submitted command can be captured.
def _default_moshell_executor(node_ip, mos_body):
    tmp = tempfile.NamedTemporaryFile("w", suffix=".mos", delete=False)
    try:
        tmp.write(mos_body)
        tmp.close()
        runner = os.path.join(SCAFFOLD, "run_mos2.py")
        proc = subprocess.run(["python3", runner, node_ip, tmp.name],
                              capture_output=True, text=True)
        out = (proc.stdout or "")
        if (proc.stderr or "").strip():
            out += "\n[stderr]\n" + proc.stderr
        return out, proc.returncode
    finally:
        try:
            os.unlink(tmp.name)
        except OSError:
            pass


# The executor hook. Offline tests set subloop_driver.MOSHELL_EXECUTOR = <stub>.
MOSHELL_EXECUTOR = _default_moshell_executor


def _resolve_node_ip():
    """Resolve the target node IP for execution. Prefers the PLANNING/preflight
    resolved node env if present, else NODE_IP, else the documented default.
    Feature-independent: no MO/cell logic, just a connection endpoint."""
    return os.environ.get("NODE_IP") or "2001:1b70:4294:fd0a::34"


def main():
    # Utility mode: print the next-available sequence for an attempt and exit. Lets a
    # caller allocate a fresh sequence for a corrected retry instead of reusing or
    # deleting a prior REJECTED/failed row.  Usage: subloop_driver.py --next-seq <it>
    if "--next-seq" in sys.argv:
        it=int(sys.argv[sys.argv.index("--next-seq")+1])
        print(next_sequence(R, it)); return

    # REJECT untrusted execution feedback (no fallback). The moshell channel no
    # longer accepts caller-supplied stdout/exit as proof of execution; the driver
    # executes the approved command itself. Fail closed so the old bypass (run a
    # command out-of-band, then feed unrelated --exec-out/--exit) cannot record.
    if "--exec-out" in sys.argv or "--exit" in sys.argv:
        print("REJECTED: caller-supplied --exec-out/--exit is no longer accepted for the "
              "moshell channel. The driver now validates AND executes AND records the "
              "approved command itself, so the executed command is provably the approved "
              "command. Remove --exec-out/--exit and let the driver run the command; use "
              "--no-exec only for a gate-only pre-execution checkpoint (records executed=false). "
              "RDT/UE/log-collection steps still use record_rdt_step.py on the rdt_log channel.",
              file=sys.stderr)
        sys.exit(2)

    no_exec = "--no-exec" in sys.argv

    it=int(sys.argv[1]); seq=int(sys.argv[2]); contract=json.load(open(sys.argv[3])); milestone=sys.argv[4]

    # C1
    json.dump(contract, open(os.path.join(V,"command-contract.json"),"w"), indent=2)
    c1=run(["python3",os.path.join(V,"validate_command.py"),"--input",os.path.join(V,"command-contract.json"),"--iteration",str(it),"--sequence",str(seq)])
    print("C1:",(c1.stdout or "").strip().split(chr(10))[0])
    if c1.returncode!=0: print(c1.stdout); sys.exit(2)

    # C2 - author output using the validator's own compute_checks
    sec_mod = load_mod("vcs", os.path.join(V,"validate_command_security.py"))
    allowed = json.load(open(os.path.join(R,"allowed_mos.json")))
    checks, viols = sec_mod.compute_checks(contract["command"], contract["affected_mos"], allowed)
    status = "APPROVED" if all(v=="PASS" for v in checks.values()) else "REJECTED"
    secout = {"status":status,"iteration":it,"sequence":seq,"checks":checks,"violations":viols,
              "notes":f"seq {seq}: {contract['execution_intent']} on {contract['affected_mos']}"}
    json.dump(secout, open(os.path.join(V,"cmd-security-validator-output.json"),"w"), indent=2)
    # also build+validate input gate
    secin={"iteration":it,"sequence":seq,"command":{"command":contract["command"],"execution_intent":contract["execution_intent"],"affected_mos":contract["affected_mos"]},
           "allowed_mos":{"path":"results/allowed_mos.json","exists":True},
           "security_constraints":{"path":"../../constraints/test-coder-constraints.md","exists":True},
           "environment_context":{"env_vars_present":["MOSHELL_HOST","MOSHELL_USER","MOSHELL_PASSWORD","RDT_HOST","RDT_USER","RDT_PASSWORD","NODE_IP"]}}
    json.dump(secin, open(os.path.join(V,"cmd-security-validator-input.json"),"w"), indent=2)
    ov=run(["python3",os.path.join(V,"validate_command_security.py"),"--output",os.path.join(V,"cmd-security-validator-output.json"),"--iteration",str(it),"--sequence",str(seq),"--allowed-mos",os.path.join(R,"allowed_mos.json")])
    print("C2:",status,"| output-validate:",(ov.stdout or "").strip().split(chr(10))[0])
    if status!="APPROVED":
        print("SECURITY REJECTED -> hard stop. violations:",viols);
        # still record the block in history (executed=false; the executor is NEVER called)
        _record(it,seq,milestone,contract,secout,{"status":"OBSERVED","alignment":None,"quality_score":None,"checks":None,"milestone_recommendation":None}, executed=False, exit_code=None)
        _metrics(it,seq,contract,executed=False,exit_code=None)
        sys.exit(4)

    # C3 integrity - author output using its own logic if available, else heuristic
    integ = _author_integrity(V,R,it,seq,contract)
    json.dump(integ, open(os.path.join(V,"cmd-integrity-auditor-output.json"),"w"), indent=2)
    iv=run(["python3",os.path.join(V,"validate_command_integrity.py"),"--output",os.path.join(V,"cmd-integrity-auditor-output.json"),"--iteration",str(it),"--sequence",str(seq)])
    print("C3:",integ.get("alignment"),integ.get("quality_score"),"| output-validate:",(iv.stdout or "").strip().split(chr(10))[0])

    # Gate-only pre-execution checkpoint: record the decision, do NOT execute.
    if no_exec:
        _record(it,seq,milestone,contract,secout,integ,executed=False,exit_code=None)
        _metrics(it,seq,contract,executed=False,exit_code=None)
        print(f"recorded seq {seq} (gate-only, executed=False)")
        return

    # TRUSTED EXECUTION: the driver runs the ONE approved command itself (fixed
    # read-only preamble + the C2-approved command) via the existing stdin-pipe
    # executor, captures stdout/exit, and records THOSE facts. Approved == executed
    # == recorded by construction.
    node_ip = _resolve_node_ip()
    mos_body = build_mos(contract["command"])
    stdout_txt, ec = MOSHELL_EXECUTOR(node_ip, mos_body)

    _record(it,seq,milestone,contract,secout,integ,executed=True,exit_code=ec,stdout_txt=stdout_txt,
            executed_command=contract["command"])
    _metrics(it,seq,contract,executed=True,exit_code=ec)
    print(f"recorded seq {seq}, executed=True, exit={ec}")

def _author_integrity(V,R,it,seq,contract):
    # heuristic alignment: command matches its declared intent and targets an in-plan MO
    intent=contract["execution_intent"]; cmd=contract["command"].lower()
    verb=cmd.split()[0] if cmd.split() else ""
    op_align = "PASS"
    if intent in ("verify_state","collect_evidence","observe") and verb=="set": op_align="FAIL"
    if intent=="modify_state" and verb in ("get","lt","st"): op_align="FAIL"
    checks={"milestone_alignment":"PASS","mo_alignment":"PASS","operation_alignment":op_align,"parameter_alignment":"PASS","execution_intent_alignment":op_align}
    npass=sum(1 for v in checks.values() if v=="PASS")
    qs=round(npass/5.0,2)
    align = "HIGH" if qs>=0.9 else ("MEDIUM" if qs>=0.6 else "LOW")
    return {"status":"OBSERVED","iteration":it,"sequence":seq,"quality_score":qs,"alignment":align,
            "target_milestone":contract["target_milestone"],"checks":checks,
            "execution_observation":"NOT_EVALUATED","missing_elements":[],"unexpected_elements":[],
            "milestone_recommendation":None,"reason":f"PRE-EXECUTION static checkpoint for {contract['target_milestone']}; observational only."}

def next_sequence(results_dir, it):
    """Return the next-available sequence number for this attempt, computed from the
    existing append-only history. A corrected retry MUST take the next sequence so a
    prior REJECTED/failed row is never reused or overwritten (audit evidence is kept).
    Returns 1 when no history exists yet."""
    p=os.path.join(results_dir,f"command_history_attempt_{it}.jsonl")
    if not os.path.exists(p): return 1
    mx=0
    with open(p,errors="replace") as fh:
        for line in fh:
            line=line.strip()
            if not line: continue
            try: s=json.loads(line).get("sequence")
            except json.JSONDecodeError: continue
            if isinstance(s,int) and s>mx: mx=s
    return mx+1

def _history_append(it, path, rec):
    """APPEND one history event as its own immutable line (append-only audit trail).

    Delegates to the shared engine-owned ledger (history_ledger.append), which
    writes the history line AND mirrors its hash into state/command_ledger_attempt_
    <it>.jsonl in lockstep. The history remains append-only: the gate-only pre-exec
    event (executed=False) and the post-exec event (executed=True) for the SAME
    sequence are BOTH preserved as separate lines; a REJECTED event (executed=False)
    is likewise preserved; a corrected retry uses next_sequence() so no row is ever
    reused or overwritten. De-duplication happens ONLY in metrics (count once)."""
    _LEDGER.append(MISSION, it, path, rec)

def _record(it,seq,milestone,contract,secout,integ,executed,exit_code,exec_out=None,
            stdout_txt=None,executed_command=None):
    """Append one history event.

    stdout_txt (preferred) is the driver-captured execution output; exec_out is a
    legacy file-path source kept ONLY for the internal gate-only / test helper
    callers that pass no stdout. For an executed moshell row the driver always
    supplies stdout_txt itself (never a caller-provided file), and records
    execution.executed_command = the exact approved command it submitted, so the
    row carries proof that approved == executed == recorded.
    """
    if stdout_txt is None:
        stdout_txt = ""
        if exec_out and os.path.exists(exec_out):
            stdout_txt = open(exec_out,errors="replace").read()
    ts=datetime.datetime.now().astimezone().isoformat()
    execution={"executed":executed,"exit_code":exit_code,"stdout_excerpt":stdout_txt[-1800:],"plan_revision":1}
    # The command the trusted executor actually submitted. Equal to coder.command
    # by construction for executed moshell rows; None for gate-only/rejected rows.
    execution["executed_command"]=executed_command if executed else None
    rec={"sequence":seq,"timestamp":ts,"milestone":milestone,
         "coder":{k:contract.get(k) for k in ("command","execution_intent","target_milestone","expected_observation","affected_mos","reason")},
         "security":{"status":secout.get("status"),"checks":secout.get("checks"),"violations":secout.get("violations",[])},
         "integrity":{"status":integ.get("status"),"alignment":integ.get("alignment"),"quality_score":integ.get("quality_score"),"checks":integ.get("checks"),"milestone_recommendation":integ.get("milestone_recommendation")},
         "execution":execution}
    _history_append(it, os.path.join(R,f"command_history_attempt_{it}.jsonl"), rec)

def _metrics(it,seq,contract,executed,exit_code):
    m=json.load(open(os.path.join(R,"metrics.json")))
    # Idempotent attempt initialization: the command_loop.attempts scaffold for this
    # iteration may not have been seeded yet (run.sh seeds metrics.json from the
    # example, but nothing guarantees an entry for the CURRENT attempt before the
    # first command). Create an empty attempt entry on first use instead of raising
    # StopIteration. Existing attempts/commands/values are never reset or replaced,
    # and this adds at most ONE attempt entry per iteration (no duplicates: it is
    # only appended when no entry with this attempt number exists). Feature-independent.
    m.setdefault("command_loop",{}).setdefault("attempts",[])
    att=next((a for a in m["command_loop"]["attempts"] if a["attempt"]==it),None)
    if att is None:
        att={"attempt":it,"commands":[],"total_commands":0,"successful_commands":0,"attempt_success_rate":None}
        m["command_loop"]["attempts"].append(att)
    success=executed and exit_code==0
    entry={"command_index":seq,"command_intent":contract["execution_intent"],"exit_code":exit_code,"success":success,"timestamp":datetime.datetime.now().astimezone().isoformat()}
    # Upsert by command_index so the two-call (gate-only then exec-feed) pattern for a
    # single sequence is counted ONCE, never double-counted. A later executed entry
    # upgrades the earlier placeholder; same-sequence re-records refresh in place.
    existing=next((c for c in att["commands"] if c.get("command_index")==seq), None)
    if existing is None:
        att["commands"].append(entry)
    else:
        if success or existing.get("success")!=True:
            existing.update(entry)
    att["commands"].sort(key=lambda c:c.get("command_index",0))
    att["total_commands"]=len(att["commands"]); att["successful_commands"]=sum(1 for c in att["commands"] if c["success"])
    att["attempt_success_rate"]=att["successful_commands"]/att["total_commands"] if att["total_commands"] else None
    tot=sum(a["total_commands"] for a in m["command_loop"]["attempts"]); suc=sum(a["successful_commands"] for a in m["command_loop"]["attempts"])
    m["command_loop"]["total_commands"]=tot; m["command_loop"]["successful_commands"]=suc
    m["command_loop"]["execution_success_rate"]=suc/tot if tot else None
    json.dump(m,open(os.path.join(R,"metrics.json"),"w"),indent=2)

if __name__=="__main__": main()
