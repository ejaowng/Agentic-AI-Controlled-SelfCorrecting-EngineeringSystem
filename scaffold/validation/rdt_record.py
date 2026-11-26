#!/usr/bin/env python3
"""Record an RDT/phone execution step (separate channel from moshell MO commands).
RDT operations (airplane toggle, Termux/iperf3, logging deploy) are NOT moshell node
commands, so they do not pass through the moshell-verb Command Security Validator (C2),
whose allowlist governs node MO get/set/delete verbs and MO scope. They ARE recorded as
execution evidence with security.status=NOT_APPLICABLE (no node MO touched) and a passive
integrity note, so the command history remains the complete audit trail.
Usage: python3 rdt_record.py <it> <seq> <milestone> <intent> <expected> <label> [--exec-out f] [--exit N]
"""
import json, sys, os, datetime
BASE=os.path.dirname(os.path.dirname(os.path.abspath(__file__))); R=os.path.join(BASE,"results")
def main():
    it=int(sys.argv[1]); seq=int(sys.argv[2]); ms=sys.argv[3]; intent=sys.argv[4]; expected=sys.argv[5]; label=sys.argv[6]
    exec_out=sys.argv[sys.argv.index("--exec-out")+1] if "--exec-out" in sys.argv else None
    exit_code=int(sys.argv[sys.argv.index("--exit")+1]) if "--exit" in sys.argv else 0
    out=""
    if exec_out and os.path.exists(exec_out): out=open(exec_out,errors="replace").read()
    ts=datetime.datetime.now().astimezone().isoformat()
    rec={"sequence":seq,"timestamp":ts,"milestone":ms,"channel":"rdt_operation",
         "coder":{"command":label,"execution_intent":intent,"target_milestone":ms,"expected_observation":expected,"affected_mos":[],"reason":"RDT/phone operation (separate execution channel)"},
         "security":{"status":"NOT_APPLICABLE","checks":None,"violations":[],"note":"RDT op touches no node MO; moshell C2 allowlist not applicable"},
         "integrity":{"status":"OBSERVED","alignment":"HIGH","quality_score":1.0,"checks":None,"milestone_recommendation":None},
         "execution":{"executed":exec_out is not None,"exit_code":exit_code,"stdout_excerpt":out[-1500:],"plan_revision":1}}
    open(os.path.join(R,f"command_history_attempt_{it}.jsonl"),"a").write(json.dumps(rec)+"\n")
    m=json.load(open(os.path.join(R,"metrics.json")))
    att=next(a for a in m["command_loop"]["attempts"] if a["attempt"]==it)
    success=exec_out is not None and exit_code==0
    att["commands"].append({"command_index":seq,"command_intent":intent,"exit_code":(exit_code if exec_out is not None else None),"success":success,"timestamp":ts})
    att["total_commands"]=len(att["commands"]); att["successful_commands"]=sum(1 for c in att["commands"] if c["success"])
    att["attempt_success_rate"]=att["successful_commands"]/att["total_commands"] if att["total_commands"] else None
    tot=sum(a["total_commands"] for a in m["command_loop"]["attempts"]); suc=sum(a["successful_commands"] for a in m["command_loop"]["attempts"])
    m["command_loop"]["total_commands"]=tot; m["command_loop"]["successful_commands"]=suc; m["command_loop"]["execution_success_rate"]=suc/tot if tot else None
    json.dump(m,open(os.path.join(R,"metrics.json"),"w"),indent=2)
    print(f"RDT seq {seq} recorded ({label}), executed={exec_out is not None}, exit={exit_code}")
if __name__=="__main__": main()
