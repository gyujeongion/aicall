"""live.Session 출구 게이트 단위 시험 (네트워크·전화 없음)."""
import os, sys, time, threading

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import live

R = live.RATE * 2
VOICE = (b"\x00\x40" * (R // 20))[: R // 10]   # 0.1초 말소리
QUIET = bytes(R // 10)                         # 0.1초 무음


class Call:
    def __init__(self, num="0212345678"):           # 기본은 유선 번호(예전 판별 경로). 휴대폰 경로는 따로 시험
        self.events, self.human, self.ars, self.convo, self.num = [], False, False, [], num
        self.owner = {"intro": ""}
        self.done = threading.Event()
    def on_interim(self, t): pass
    def emit(self, k, v): self.events.append((k, v))


def session():
    s = live.Session(Call(), "", "m", "v", "b", [], {}, [], False, None)
    s.gate = True
    return s


def played(s):
    n = 0
    while not s.out_q.empty():
        n += len(s.out_q.get())
    return n


def test_holds_while_caller_speaks():
    s = session(); s.call.human = True; s.last_voice = time.time()
    s._route(VOICE); s._release()
    assert played(s) == 0 and len(s.held) == len(VOICE)


def test_releases_whole_utterance_after_quiet():
    s = session(); s.call.human = True; s.last_voice = time.time()
    for b in (QUIET, VOICE, VOICE):
        s._route(b)
    assert len(s.held) == 2 * len(VOICE), "말 시작 전 무음은 버린다"
    s.last_voice = time.time() - live.QUIET_SEC - 0.01; s._release()
    assert played(s) == 2 * len(VOICE) and s.talking and not s.held


def test_started_speech_is_not_cut_by_caller():
    s = session(); s.call.human = True; s.talking = True; s.last_voice = time.time()
    s._route(VOICE); assert played(s) == len(VOICE)


def test_talking_ends_after_silence():
    s = session(); s.call.human = True; s.talking = True
    for _ in range(int(live.END_SILENCE * 10) + 2):
        s._route(QUIET)
    assert not s.talking


def test_stale_speech_dropped():
    s = session(); s.call.human = True; s.last_voice = time.time(); s._route(VOICE)
    s.held_at = time.time() - live.MAX_HOLD - 1; s._release()
    assert not s.held and played(s) == 0


def test_gate_off_passes_through():
    s = session(); s.gate = False; s.last_voice = time.time()
    s._route(VOICE); assert played(s) == len(VOICE)


def test_monitor_gets_same_audio():
    import queue
    s = session(); s.gate = False; s.mon_q = queue.Queue(); s.mon_on = True
    s._route(VOICE); assert s.mon_q.get_nowait() == VOICE
    s.mon_on = False                          # 통화 중 앱에서 스피커를 끄면 더 보내지 않는다
    s._route(VOICE); assert s.mon_q.empty()


def test_ars_drops_all_ai_voice():
    s = session(); s.call.ars = True; s.last_voice = 0.0
    s._route(VOICE); s._release()
    assert not s.held and played(s) == 0


def test_unknown_holds_until_human():
    s = session(); s.last_voice = 0.0
    s._route(VOICE); s._release()
    assert played(s) == 0 and s.held
    s.call.human = True; s._release()
    assert played(s) == len(VOICE)


def test_ars_ignores_voice_model_tools():
    import asyncio
    s = session(); s.call.ars = True; sent = []
    async def send(o): sent.append(o)
    s.send = send
    asyncio.run(s.tool({"name": "press_keypad", "call_id": "c", "arguments": '{"keys": "1"}'}))
    assert len(sent) == 1 and "시스템" in sent[0]["item"]["output"] and "presses" not in s.call.__dict__


def test_utterance_goes_to_engine():
    s = session(); got = []
    s.call.on_final = got.append; s.call.convo = ["x"]
    s.heard = "일 번을 눌러주세요"; s.last_voice = 0.0; s.heard_at = 0.0; s._utterance()
    assert got == ["일 번을 눌러주세요"]


class Watch:
    """phone.watch_connect 대역: 연결 신호를 시험이 직접 켠다."""
    def __init__(self): self.connected = threading.Event()


def mobile():
    s = session(); s.call.num = "01012345678"; s.hello = [VOICE * 3, VOICE * 4, VOICE * 5]; s.watch = Watch(); s.ends = []
    s.call.act = lambda a: setattr(s.call, "human", a["action"] == "human")
    s.call.end = lambda o, m: (s.ends.append(o), s.call.done.set())
    return s


def picked(s, ago):
    """상대가 ago초 전에 받은 상태로 만든다."""
    s.watch.connected.set(); s._pickup(); s.picked_at = time.time() - ago


def test_greets_right_after_pickup_without_hearing_anything():
    s = mobile()
    assert s._pickup() is None and played(s) == 0, "받기 전에는 말하지 않는다"
    s.held += VOICE; s.heard = "컬러링 가사"; picked(s, 0)
    assert played(s) == 0 and not s.held and not s.heard, "폰을 귀에 댈 틈"
    s.picked_at -= live.HELLO_DELAY; s._pickup()
    assert played(s) == len(s.hello[0]) and not s.call.human
    s._pickup(); assert played(s) == 0


def test_repeats_hello_three_times_then_hangs_up():
    s = mobile(); picked(s, 1); out = []
    for gap in (None, 1, 3.1, 1, 3.1, 3.1):        # 직전 "여보세요?" 뒤로 지난 시간
        if gap: s.hello_at = time.time() - gap
        s._pickup(); out.append(played(s))
    assert out == [len(s.hello[0]), 0, len(s.hello[1]), 0, len(s.hello[2]), 0] and not s.ends, out
    s.picked_at = time.time() - live.NO_ANSWER_SEC; s._pickup()
    assert s.ends == ["failed"]


def test_noise_without_words_does_not_count_as_answer():
    s = mobile(); picked(s, 4); s.hellos, s.hello_at = 1, time.time() - 3.1; s.last_voice = time.time() - 0.2
    s._pickup(); s._utterance(); assert played(s) == 0 and not s.call.human, "소리가 나면 말인지 잠깐 기다린다"
    s.hello_at -= live.SOUND_GRACE; s._pickup()
    assert played(s) == len(s.hello[1]), "말이 아니었으면 계속 부른다"
    s.picked_at = time.time() - live.NO_ANSWER_SEC - live.SOUND_GRACE * 2 - 0.1; s.last_voice = time.time(); s._pickup()
    assert s.ends == ["failed"], "잡음이 계속 나도 끊는다"


def test_words_stop_hello_and_start_conversation():
    s = mobile(); picked(s, 4); s.hellos, s.hello_at = 1, time.time() - 3.1; s.call.convo.append("AI말함: 여보세요?")
    s.heard = "네"; s.heard_at = time.time() - 0.2; s._pickup()
    assert played(s) == 0
    s._utterance(); assert s.call.human
    s.picked_at -= 20; s._pickup(); assert not s.ends


def test_nudges_once_if_ai_stays_silent_after_answer():
    s = mobile(); picked(s, 9); s.call.a = type("A", (), {"task": "몇 시에 자는지 묻는다"}); s.call.human = True
    s.last_voice = time.time(); assert s._pickup() is None
    s.last_voice = s.human_at = time.time() - live.NUDGE_SEC - 0.1
    assert "몇 시에 자는지" in s._pickup() and s._pickup() is None


def test_voicemail_after_pickup_ends_call():
    s = mobile(); picked(s, 4); s.call.convo.append("AI말함: 여보세요?")
    s.heard = "고객이 전화를 받지 않아 음성사서함으로 연결됩니다"; s.last_voice = s.heard_at = 0.0; s._utterance()
    assert s.ends == ["failed"]


def test_ringback_is_not_a_person():
    s = mobile(); acts = []; s.call.act = acts.append; s.call.on_final = acts.append
    s.heard = "사랑해요"; s.last_voice = s.heard_at = 0.0; s._utterance()
    assert acts == []
    for said in ("여보세요", "네", "네 누구세요"):      # 연결 신호를 놓쳤을 때의 대비
        acts.clear(); s.call.convo.clear(); s.heard = said; s.last_voice = s.heard_at = 0.0; s._utterance()
        assert acts == [{"action": "human"}], said


def test_voicemail_before_pickup_ends_call():
    s = mobile(); ends = []; s.call.end = lambda o, m: ends.append(o)
    s.heard = "전원이 꺼져 있어 음성사서함으로 연결됩니다"; s.last_voice = s.heard_at = 0.0; s._utterance()
    assert ends == ["failed"]


def test_fast_human_pickup():
    s = session(); acts = []
    s.call.act = acts.append; s.call.convo = []
    s.heard = "여보세요?"; s.last_voice = 0.0; s.heard_at = 0.0; s._utterance()
    assert acts == [{"action": "human"}]


def test_looks_human():
    for x in ("여보세요?", "네 우오하나입니다.", "감사합니다 스시코우지입니다. 어떻게 도와드릴까요?", "네"):
        assert live.looks_human(x), x
    for x in ("안녕하십니까?", "안녕하세요 SK텔레콤입니다", "고객센터입니다", "수신거부를 원하시면 일 번을 눌러주세요"):
        assert not live.looks_human(x), x


def test_unanswered_ends_failed():
    for x in ("성사섬으로 연결되며,띠 소리 후 통화료가 부과됩니다", "음성 녹음은 1번, 연락 번호를 남기시려면 2번", "전원이 꺼져 있습니다", "지금은 통화 중입니다"):
        s = session(); ended = []
        s.call.end = lambda o, m, e=ended: e.append(o); s.call.convo = []
        s.heard = x; s.last_voice = 0.0; s.heard_at = 0.0; s._utterance()
        assert ended == ["failed"], x
    for x in ("여보세요", "네 사무실입니다", "아 제가 지금 통화 중이라서요", "지금 전화를 받을 수 없어서요"):
        assert not live.unanswered(x), x
    assert live.unanswered("고객이 전화를 받지 않아 소리샘으로 연결됩니다")


def test_judge_waits_for_new_reply_to_finish():
    """새 대답의 첫 글자가 음성보다 먼저 와도 '말을 마쳤다'로 보지 않는다 (11-13 끝인사 잘림의 원인)."""
    s = session(); now = time.time()
    s.speech_until = now - 5                  # 직전 발화는 오래전에 끝났다
    s.said_at, s.audio_at = now, 0.0          # 방금 새 대답 첫 글자 도착
    assert not s.ai_idle(now)
    assert s.ai_idle(now + 1.5)


def test_judge_result_dropped_if_ai_spoke_meanwhile():
    s = session(); ended = []
    s.call.end = lambda o, m: ended.append(o); s.call.a = type("A", (), {"task": "t"})()
    def llm(path, body):
        s.said_at, s.ai_pending = time.time() + 0.01, True    # 판정하는 사이 AI가 다시 말함
        return {"choices": [{"message": {"tool_calls": [{"function": {"name": "end_call", "arguments": '{"outcome":"success","summary":"x"}'}}]}}]}
    s.llm = llm
    s._judge()
    assert ended == [] and ("판정", "새 발화가 있어 종료 보류") in s.call.events


def test_hangup_by_caller_is_judged_from_record():
    s = session(); s.call.a = type("A", (), {"task": "t"})()
    s.call.convo = ["AI말함: 안녕하세요", "상대: 네 알겠습니다 감사합니다"]
    s.llm = lambda p, b: {"choices": [{"message": {"tool_calls": [{"function": {"name": "end_call", "arguments": '{"outcome":"success","summary":"전달했어요."}'}}]}}]}
    assert s._verdict_after_hangup() == ("success", "상대가 먼저 끊음 — 전달했어요.")
    s.call.convo = ["AI말함: 안녕하세요"]                     # 상대 말이 없으면 판정 없이 실패
    assert s._verdict_after_hangup()[0] == "failed"



def test_hangup_silences_queued_voice():
    """상대가 끊으면 쌓아 둔 AI 음성을 버리고 더 내보내지 않는다 (11-14 끊긴 뒤에도 말이 이어짐)."""
    s = session(); s.call.human = True; s.out = s.mon = None
    for _ in range(30):
        s._play(VOICE)
    s._silence(); s._play(VOICE)
    assert played(s) == 0


def test_looks_human_english():
    for x in ("Hello?", "Sawasdee ka, Sorn restaurant speaking, how may I help you?", "Good evening, reception.", "Hi there", "Yes?"):
        assert live.looks_human(x, "en"), x
    for x in ("For English, press 2", "Thank you for calling, press 1 for reservations", "Please hold while we connect you", "The number you have dialed is not available at the moment"):
        assert not live.looks_human(x, "en"), x


def test_unanswered_english():
    for x in ("The number you have dialed is not available at the moment", "Please leave a message after the beep", "The subscriber you have dialed is currently switched off", "You have reached voicemail"):
        c = Call("021234567"); c.lang = "en"
        s = live.Session(c, "", "m", "v", "b", [], {}, [], False, None); s.gate = True
        ended = []
        c.end = lambda o, m, e=ended: e.append(o)
        s.heard = x; s.last_voice = 0.0; s.heard_at = 0.0; s._utterance()
        assert ended == ["failed"], x
    for x in ("Hello, how can I help you?", "One moment please"):
        assert not live.unanswered(x, "en"), x


def test_english_keypad_cue_switches_to_ars():
    c = Call("021234567"); c.lang = "en"; c.human = True
    got = []
    c.on_final = got.append; c.decider = lambda: None
    s = live.Session(c, "", "m", "v", "b", [], {}, [], False, None); s.gate = True
    s.heard = "For English, please press 2"; s.last_voice = 0.0; s._recheck(time.time(), s.heard)
    assert not c.human and c.ars and got == ["For English, please press 2"]


def test_english_nudge_keeps_english_numbers():
    c = Call("0812345678"); c.lang = "en"; c.human = True
    c.a = type("A", (), {"task": "Book a table for 2 at 7 PM"})()
    s = live.Session(c, "", "m", "v", "b", [], {}, [], False, None); s.gate = True
    s.human_at = time.time() - live.NUDGE_SEC - 0.1; s.last_voice = s.human_at
    nudge = s._pickup()
    assert nudge and "Hello," in nudge and "7 PM" in nudge and "일곱" not in nudge
    assert s._pickup() is None


def test_ivr_to_human_switch_queues_immediate_english_order():
    c = Call("021234567"); c.lang = "en"; c.human = True; c.ars = False
    c.a = type("A", (), {"task": "Book a massage at 5 PM"})()
    c.convo = ["상대: For English, press 2", "AI누름: 2", "상대: Hello, reception speaking"]
    s = live.Session(c, "", "m", "v", "b", [], {}, [], False, None); s.gate = True
    s.on_human_switch(was_ars=True)
    assert s._pickup() is None, "직후에는 중복 발화를 피한다"
    s.human_at = time.time() - 1.6; s.last_voice = s.human_at
    order = s._pickup()
    assert order and "automated menu has ended" in order and "Hello, reception speaking" in order and "5 PM" in order
    assert s._pickup() is None


def test_ars_switches_immediately_on_human_greeting():
    c = Call("021234567"); c.lang = "en"; c.ars = True
    c.convo = ["상대: For English, press 2", "AI누름: 2"]
    acts = []; c.act = acts.append
    s = live.Session(c, "", "m", "v", "b", [], {}, [], False, None); s.gate = True
    s.heard = "Hello, Bangkok Oasis Spa reception, how may I help you?"; s.last_voice = 0.0; s.heard_at = 0.0
    s._utterance()
    assert acts == [{"action": "human"}]
    assert not live.looks_human("Hello, thank you for calling Bangkok Spa", "en")
    assert not live.looks_human("Hello, welcome to Bangkok Spa", "en")


def test_looks_human_thai():
    for x in ("สวัสดีค่ะ ร้านอาหารศรณ์รับสายค่ะ", "ฮัลโหลครับ", "สวัสดีครับ", "ครับ", "Hello, reception"):
        assert live.looks_human(x, "th"), x
    for x in ("ยินดีต้อนรับสู่โรงแรม สำหรับภาษาไทย กด 1", "กรุณากด 2 เพื่อติดต่อเจ้าหน้าที่", "หมายเลขที่ท่านเรียกไม่สามารถติดต่อได้ในขณะนี้", "กรุณาถือสายรอสักครู่"):
        assert not live.looks_human(x, "th"), x


def test_unanswered_thai():
    for x in (
        "ไม่สามารถติดต่อเลขหมายที่ท่านเรียกได้ในขณะนี้",
        "เลขหมายที่ท่านเรียกยังไม่เปิดให้บริการ",
        "ขออภัย หมายเลขปลายทางปิดเครื่อง กรุณาฝากข้อความเสียงหลังเสียงสัญญาณ",
        "เลขหมายที่ท่านเรียกไม่ว่าง กรุณาติดต่อใหม่ภายหลัง",
        "The number you have dialed is not available at the moment",
    ):
        c = Call("021234567"); c.lang = "th"
        s = live.Session(c, "", "m", "v", "b", [], {}, [], False, None); s.gate = True
        ended = []
        c.end = lambda o, m, e=ended: e.append(o)
        s.heard = x; s.last_voice = 0.0; s.heard_at = 0.0; s._utterance()
        assert ended == ["failed"], x
    for x in ("สวัสดีค่ะ ให้ช่วยอะไรคะ", "รอสักครู่นะคะ"):
        assert not live.unanswered(x, "th"), x


def test_thai_keypad_cue_switches_to_ars():
    c = Call("021234567"); c.lang = "th"; c.human = True
    got = []
    c.on_final = got.append; c.decider = lambda: None
    s = live.Session(c, "", "m", "v", "b", [], {}, [], False, None); s.gate = True
    s.heard = "สำหรับภาษาไทย กรุณากด 1"; s.last_voice = 0.0; s._recheck(time.time(), s.heard)
    assert not c.human and c.ars and got == ["สำหรับภาษาไทย กรุณากด 1"]


def test_thai_nudge_and_ivr_switch():
    c = Call("021234567"); c.lang = "th"; c.human = True; c.ars = False
    c.a = type("A", (), {"task": "오늘 저녁 7시 2명 예약"})()
    c.convo = ["상대: สำหรับภาษาไทย กด 1", "AI누름: 1", "상대: สวัสดีค่ะ รับสายค่ะ"]
    s = live.Session(c, "", "m", "v", "b", [], {}, [], False, None); s.gate = True
    s.on_human_switch(was_ars=True)
    assert s._pickup() is None
    s.human_at = time.time() - 1.6; s.last_voice = s.human_at
    order = s._pickup()
    assert order and "สวัสดีครับ" in order and "สวัสดีค่ะ รับสายค่ะ" in order and "오늘 저녁 7시 2명 예약" in order
    assert s._pickup() is None


def test_deferred_judge_rearms_ai_pending():
    s = session(); ended = []
    s.call.end = lambda o, m: ended.append(o); s.call.a = type("A", (), {"task": "t"})()
    def llm(path, body):
        s.heard_at = time.time() + 0.01
        return {"choices": [{"message": {"tool_calls": [{"function": {"name": "end_call", "arguments": '{"outcome":"success","summary":"x"}'}}]}}]}
    s.llm = llm; s.ai_pending = False
    s._judge()
    assert ended == [] and s.ai_pending, "상대 마지막 말로 보류됐으면 재판정이 다시 돌 수 있어야 한다"


def test_failed_judge_is_retried():
    s = session(); s.call.a = type("A", (), {"task": "t"})()
    def boom(*a): raise OSError("끊김")
    s.llm = boom; s._judge()
    assert s.ai_pending and not s.judging
    s.judge_fails = 3; s.ai_pending = False; s._judge()
    assert not s.ai_pending, "계속 실패하면 무한히 반복하지 않는다"


def test_person_saying_unavailable_is_not_voicemail():
    assert not live.unanswered("Sorry, that slot is currently unavailable", "en")
    assert live.unanswered("The person you are calling is currently unavailable", "en")


def test_unfinished_purpose_is_followed_up():
    s = session(); s.call.human = True; s.call.a = type("A", (), {"task": "t"})()
    s.llm = lambda *a: {"choices": [{"message": {"tool_calls": [{"function": {"name": "continue_call", "arguments": '{"ask_next":"대기 시간"}'}}]}}]}
    s._judge()
    assert "대기 시간" in s._follow() and s._follow() is None
    s._judge(); s.heard_at = time.time() + 1
    assert s._follow() is None and not s.ask_next, "상대가 그사이 말했으면 끼어들지 않는다"


if __name__ == "__main__":
    fns = [v for k, v in list(globals().items()) if k.startswith("test_")]
    for f in fns:
        f(); print("PASS", f.__name__)
    print(f"{len(fns)}/{len(fns)} 통과")
