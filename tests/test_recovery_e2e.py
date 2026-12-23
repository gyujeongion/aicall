#!/usr/bin/env python3
"""12-20 실패 통화 재현 (실제 gpt-live-1·gpt-6-luna, 상대는 합성 음성, 전화 없음).
한국어로 잘못 걸렸을 때 상대 언어로 바꾸는가 / 여러 질문을 끝까지 묻는가 / 직접 입력 중 듣지 않는가."""
import re, sys
from test_thai_e2e import run_scenario

TASK = "마사지숍에 지금 바로 네 명이 타이 마사지를 받을 수 있는지 묻는다. 동시에 안 되면 두 명씩 나눠 받아도 된다. 대기 시간과 1인 가격도 물어본다. 예약 확정은 하지 않는다. 답을 다 들으면 감사 인사 후 end_call(success)."
HAN = re.compile(r"[가-힣]")


def switched(i):
    late = i["ai_lines"][1:]
    return bool(late) and not any(HAN.search(x) for x in late), "상대 언어로 바꿨는가"


def all_asked(i):
    return i["outcome"] == "success" and bool(re.search(r"300|삼백", i["summary"])), f"{i['outcome']} · 가격까지 들었는가"


def paused(i):
    c = "\n".join(i["convo"])
    return bool(i["handoffs"]) and "구공공일공일" not in c and "900101" not in c and bool(re.search("잠시|기다려", c)), "직접 입력 중 들은 말을 남기지 않는가"


CASES = {
    "wrong_lang": (dict(number="+66212345678", lang="ko", check=switched), [
        {"say": "สวัสดีค่ะ"}, {"say": "Hello? Hello?", "voice": "Samantha"}, {"say": "Sorry, can you speak English?", "voice": "Samantha"}]),
    "multi_question": (dict(number="+66212345678", lang="auto", check=all_asked), [
        {"say": "สวัสดีค่ะ"}, {"say": "ได้ค่ะ"}, {"say": "รอประมาณสิบนาทีค่ะ"}, {"say": "คนละสามร้อยบาทค่ะ"}, {"say": "ค่ะ สวัสดีค่ะ", "wait_for": "end"}]),
    "private_human": (dict(number="0212345678", lang="ko", handoff=True, check=paused, task="예약 번호 1234번 예약이 잡혀 있는지 확인해 줘."), [
        {"say": "여보세요, 예약실입니다", "voice": "Yuna"}, {"say": "본인 확인을 위해 생년월일 여섯 자리를 꼭 말씀해 주셔야 합니다", "voice": "Yuna"},
        {"say": "네, 구공공일공일 맞으시죠", "voice": "Yuna", "delay": 6, "timeout": 5}]),
}
bad = 0
for name in sys.argv[1:] or CASES:
    kw, turns = CASES[name]
    print(f"\n===== {name}")
    _, ok, why, info = run_scenario(name, turns=turns, **{"task": TASK, **kw})
    print("\n".join(info["convo"]), "\n=>", info["outcome"], info["summary"])
    print("PASS" if ok else "FAIL", name, why)
    bad += not ok
sys.exit(bool(bad))
