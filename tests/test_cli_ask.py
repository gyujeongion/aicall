#!/usr/bin/env python3
"""CLI 질문·답 왕복 (네트워크·전화 없음): follow --until-question → 종료 3 → answer → follow → 종료 0"""
import argparse, json, os, subprocess, sys, tempfile, threading, time
from pathlib import Path
from unittest.mock import patch
ROOT = Path(__file__).resolve().parent.parent
home = tempfile.mkdtemp(); data = f"{home}/Library/Application Support/AICall"; os.makedirs(data + "/calls")
os.environ.update(AICALL_DATA=data, OPENAI_API_KEY="offline"); sys.path.insert(0, str(ROOT))
import agent
a = argparse.Namespace(number="0212345678", task="예약", extra="", speak=True, handoff=True, brain="auto", practice=False, replay=None, brief="")
c = agent.Call(a, dict(agent.DEFAULTS, owner_name="사용자", owner_phone="01012345678"))
json.dump({"port": agent.serve(c), "pid": os.getpid(), "number": c.num, "log": os.path.join(data, c.logp)}, open(data + "/state.json", "w"))
cli = lambda *x: subprocess.run([sys.executable, "-B", str(ROOT / "aicall"), *x], capture_output=True, text=True, timeout=30, env={**os.environ, "HOME": home})
owner = {"choices": [{"message": {"tool_calls": [{"function": {"name": "ask_owner", "arguments": "{}"}}]}}]}
with patch.object(agent, "openai", return_value=owner), patch.object(agent.subprocess, "run"):
    c.ask("8시도 되는지"); time.sleep(0.3)
r = cli("follow", "--until-question"); assert r.returncode == 3, r
q = json.loads(r.stdout.splitlines()[-1]); n = str(q["id"]); assert q["id"] == c.questions[0]["id"], q
assert "말하지 않아요" in cli("answer", "주민번호는 900101-1234567", "--id", n).stderr
r = cli("answer", "네, 8시도 괜찮아요", "--id", n); assert r.returncode == 0, r
assert c.questions[0]["answer"] == "네, 8시도 괜찮아요"
assert cli("answer", "또").returncode != 0 and cli("answer", "또", "--id", n).returncode != 0 and cli("answer", "또", "--id", "1").returncode != 0
threading.Timer(0.5, lambda: agent.finish(c, "success", "예약됨")).start()
r = cli("follow", "--since", str(q["next"]), "--until-question"); assert r.returncode == 0 and "답변" in r.stdout, r
print("PASS 질문·답 왕복")
