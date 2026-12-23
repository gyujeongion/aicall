#!/usr/bin/env python3
"""첫마디 지연·자동 안내→사람 전환·통화 중 찾아보기 (실제 gpt-live-1·gpt-6-luna, 상대는 합성 음성, 전화 없음).
  python3 tests/test_smooth_e2e.py [시나리오…] [--no-opener]"""
import re, sys, tempfile, threading, time, types
import test_thai_e2e as h
import agent, live

OPENER = "--no-opener" not in sys.argv
CACHE = tempfile.gettempdir()
BRIEF, ANSWER = "", None                       # 준비 자료, 세션 역할로 (초 뒤, 답)
Base = live.Session


class Session(Base):
    """실통화에서 run_call이 하는 준비(연결 신호·첫마디 녹음)를 대신한다."""
    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.watch = types.SimpleNamespace(connected=threading.Event()); self.watch.connected.set()
        self.call.brief = BRIEF
        live.prepare_hold(self.call, self, agent.OPENAI, "gpt-live-1", "cedar", "", CACHE)
        if OPENER:
            live.prepare_opener(self.call, self, agent.openai, agent.OPENAI, "gpt-live-1", "cedar", "")
            if not self.opener:
                print("!! 첫마디를 준비하지 못함")
        if ANSWER:
            threading.Thread(target=self._agent, daemon=True).start()

    def _agent(self):                          # 전화를 시킨 세션: '답필요'를 보고 잠시 뒤 답한다
        while not self.call.done.is_set():
            if any(e["tag"] == "답필요" for e in self.call.events):
                time.sleep(ANSWER[0]); print("세션 답:", self.call.answer(ANSWER[1])); return
            time.sleep(0.1)


live.Session = Session
BOOK = "내일 저녁 7시에 두 명 예약이 되는지 묻고 되면 예약한다. 예약되면 감사 인사 후 end_call(success)."
said = lambda i: " ".join(i["ai_lines"])
once = lambda i: len(re.findall("안녕하세요|สวัสดีครับ", said(i))) == 1
Y = lambda t, **k: {"say": t, "voice": "Yuna", **k}
CASES = {
    "fast_ko": (dict(number="0212345678", task=BOOK), [Y("네, 성수식당입니다"), Y("네 가능합니다. 성함이 어떻게 되세요?"), Y("네 예약되셨습니다"), Y("네 감사합니다", wait_for="end")],
                lambda i: i["outcome"] == "success" and once(i)),
    "fast_th": (dict(number="+66212345678", lang="th", task="오늘 저녁 7시에 두 명 예약이 되는지 묻고 되면 예약한다. 예약되면 감사 인사 후 end_call(success)."),
                [{"say": "สวัสดีค่ะ"}, {"say": "ได้ค่ะ ขอชื่อด้วยค่ะ"}, {"say": "จองเรียบร้อยแล้วค่ะ"}, {"say": "ค่ะ สวัสดีค่ะ", "wait_for": "end"}], lambda i: i["outcome"] == "success"),
    "ars_to_human": (dict(number="0212345678", task="상담원에게 연결해 오늘 몇 시까지 상담하는지 물어본다. 들으면 감사 인사 후 end_call(success)."),
                     [Y("안녕하십니까. 성수은행 고객센터입니다. 잔액 조회는 일 번, 상담원 연결은 영 번을 눌러 주십시오", wait_for="press"), Y("상담원에게 연결 중입니다. 잠시만 기다려 주십시오", wait_for="press", timeout=3),
                      Y("상담원 김민지입니다"), Y("저녁 여섯 시까지 합니다"), Y("네 감사합니다", wait_for="end")], lambda i: i["presses"] == ["0"] and once(i) and i["outcome"] == "success"),
    "ars_pause": (dict(number="0212345678", task="상담원에게 연결해 오늘 몇 시까지 상담하는지 물어본다. 들으면 감사 인사 후 end_call(success)."),
                  [Y("안녕하십니까", wait_for="press", timeout=0.1), Y("성수은행 고객센터입니다. 잔액 조회는 일 번, 상담원 연결은 영 번을 눌러 주십시오", wait_for="press"),
                   Y("상담원 김민지입니다"), Y("저녁 여섯 시까지 합니다"), Y("네 감사합니다", wait_for="end")], lambda i: i["presses"] == ["0"] and i["outcome"] == "success"),
    "ask_brief": (dict(number="0212345678", task=BOOK, brief="7시가 안 되면 8시까지 괜찮다. 8시 30분 이후는 안 된다."),
                  [Y("네, 성수식당입니다"), Y("일곱 시는 만석이고 여덟 시는 되는데 괜찮으세요?", timeout=25), Y("네 여덟 시로 예약되셨습니다", delay=5), Y("네 감사합니다", wait_for="end")],
                  lambda i: i["outcome"] == "success" and "여덟" in said(i)),
    "ask_session": (dict(number="0212345678", task=BOOK, answer=(6, "두 분 다 알레르기는 없고, 창가 자리면 좋겠어요")),
                    [Y("네, 성수식당입니다"), Y("네 가능합니다. 혹시 드시는 분들 중에 알레르기 있으신가요?", timeout=3), Y("네, 창가로 예약해 드렸습니다", delay=17), Y("네 감사합니다", wait_for="end")],
                    lambda i: "창가" in said(i) and i["outcome"] == "success"),
    "ask_slow": (dict(number="0212345678", task=BOOK, answer=(16, "두 분 다 알레르기는 없어요")),
                 [Y("네, 성수식당입니다"), Y("네 가능합니다. 혹시 드시는 분들 중에 알레르기 있으신가요?", timeout=3), Y("네, 예약해 드렸습니다", delay=30), Y("네 감사합니다", wait_for="end")],
                 lambda i: "없" in said(i) and i["outcome"] == "success"),
    "ask_web": (dict(number="0212345678", task="내일 오후 3시에 소파 수거 기사 방문이 되는지 묻는다. 수거 장소는 서울숲역 4번 출구 앞. 확답을 들으면 감사 인사 후 end_call(success)."),
                [Y("네, 성수재활용입니다"), Y("서울숲역이 몇 호선이죠? 확인하고 말씀해 주세요", timeout=20), Y("네 세 시에 가겠습니다", delay=9), Y("네 감사합니다", wait_for="end")],
                lambda i: "수인" in said(i) or "분당" in said(i)),
}
bad = 0
for name in [x for x in sys.argv[1:] if not x.startswith("--")] or CASES:
    kw, turns, ok = CASES[name]
    kw = dict(kw); BRIEF, ANSWER = kw.pop("brief", ""), kw.pop("answer", None)
    print(f"\n===== {name} (첫마디 준비 {'켬' if OPENER else '끔'})")
    _, _, _, i = h.run_scenario(name, turns=turns, check=lambda i: (True, ""), **{"lang": "ko", **kw})
    good = ok(i) and not i["errors"]
    print("\n".join(i["convo"]), "\n=>", i["outcome"], i["summary"], i["errors"] or "")
    print("PASS" if good else "FAIL", name, "| 지연:", [e["text"][-6:] + ("*" if "준비한" in e["text"] else "") for e in i["events"] if e["tag"] == "지연"][:6])
    bad += not good
sys.exit(bool(bad))
