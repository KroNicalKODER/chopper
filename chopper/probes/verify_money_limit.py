"""The money limit of the agent CLI: a stand-in program, no model. It must get the limit, be cut, ask at once, and go on in a new process.
Run: .\\.venv\\Scripts\\python.exe probes\\verify_money_limit.py   (cwd = chopper/)
"""
import json
import os
import subprocess
import sys
import tempfile
import time

d=tempfile.mkdtemp(); fake=os.path.join(d,'fake.py')
open(fake,'w').write('''import sys,json,time
open(sys.argv[1],"a").write(json.dumps(sys.argv[2:])+"\\n")
cap=float(sys.argv[sys.argv.index("--max-budget-usd")+1])
print(json.dumps({"type":"system","subtype":"init","session_id":"s1"}),flush=True)
for line in sys.stdin:
    if cap<1 or "small" in line: print(json.dumps({"type":"result","total_cost_usd":0.2,"result":"ok"}),flush=True)
    else: print(json.dumps({"type":"result","subtype":"error_max_budget_usd","is_error":True,"total_cost_usd":cap}),flush=True)
''')
os.environ.update(CHOPPER_LOGS_DIR=d,CHOPPER_DATA_DIR=d,CHOPPER_TASKS_OPEN_VIEWER="false",CHOPPER_VIEWER_LOCK="false",CHOPPER_AGENT_BUDGET_PAUSES="[100]")

from chopper.agent import cli_agent  # noqa: E402
from chopper.core import usertasks  # noqa: E402

log=os.path.join(d,'argv.txt'); real=subprocess.Popen
cli_agent.find_cli=lambda:'CLI'
cli_agent.subprocess.Popen=lambda a,**k: real([sys.executable,fake,log,*a[1:]],**k)
ad=cli_agent.CliAgentAdapter(budget=2.0)
def until(f):
    t=time.time()
    while not f() and time.time()-t<15: time.sleep(.05)
    return f()
ad.send("small"); until(lambda: not ad.busy); ad.charge(0.5,"helper")
print('after small + helper', ad.usage.view())
ad.send("big"); assert until(lambda: ad.asking), "not asked"
t=usertasks.open_tasks(); print('asks:',[x.reason for x in t], ad.usage.view())
usertasks.decide(t[0].id,"approve"); until(lambda: len(open(log).read().splitlines())==2); time.sleep(.5)
runs=[json.loads(x) for x in open(log)]; caps=[r[r.index("--max-budget-usd")+1] for r in runs]
print('limits given:',caps,'resumed:', "--resume" in runs[1]); print([e.text[:70] for e in ad.events(0) if e.kind=='user'])
ad.stop(); assert caps==['2.0000','2.0000'] and "--resume" in runs[1]; print('4/4 checks passed'); sys.stdout.flush(); os._exit(0)
