"""통화 수명·취소·CLI 회귀 시험. 네트워크·실제 전화 없음."""
import argparse
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
TEST_DATA = tempfile.TemporaryDirectory(prefix='aicall-runtime-')
os.environ['AICALL_DATA'] = TEST_DATA.name
os.environ['OPENAI_API_KEY'] = 'offline-test-only'
os.environ['DEEPGRAM_API_KEY'] = 'offline-test-only'
import agent
import live
import mcp_server
loader = importlib.machinery.SourceFileLoader('aicall_cli', str(ROOT / 'aicall'))
spec = importlib.util.spec_from_loader(loader.name, loader)
cli = importlib.util.module_from_spec(spec)
loader.exec_module(cli)

class RuntimeTests(unittest.TestCase):
    def setUp(self):                               # 발신 중 음성 준비는 네트워크를 쓰므로 run_call 시험에서는 뺀다
        for n in ('prepare_opener', 'prepare_hold'):
            p = patch.object(live, n); p.start(); self.addCleanup(p.stop)

    def call(self, **kw):
        args = dict(number='000', task='시험', extra='', speak=True, handoff=True,
                    brain='auto', practice=False, replay=None, request_id='test-request')
        args.update(kw)
        c = agent.Call(argparse.Namespace(**args), dict(agent.DEFAULTS, owner_name="사용자", owner_phone="01012345678"))
        self.addCleanup(c.logf.close)
        return c

    def test_cancel_blocks_late_actions(self):
        c = self.call()
        c.end('failed', '직접 끊었어요')
        with patch.object(agent.phone, 'dtmf', return_value=(True, 'OK')) as dtmf, \
             patch.object(agent.subprocess, 'run') as run:
            c.press('1')
            c.say('늦은 말')
            c.handoff('늦은 요청')
        dtmf.assert_not_called()
        run.assert_not_called()

    def test_first_terminal_result_wins(self):
        c = self.call()
        c.end('failed', '직접 끊었어요')
        c.end('success', '늦게 도착한 판정')
        self.assertEqual((c.outcome, c.summary), ('failed', '직접 끊었어요'))

    def test_cleanup_failure_does_not_replace_user_cancel(self):
        c = self.call()
        c.cancel()
        with patch.object(agent.time, 'sleep'):
            agent.finish(c, 'failed', '늦게 도착한 준비 오류')
        self.assertEqual(c.summary, '직접 끊었어요')

    def test_user_cancel_silences_live_session(self):
        c = self.call()
        s = live.Session(c, '', 'm', 'v', 'b', [], {}, [], False, None)
        c.live_session = s
        s._play(b'\x00\x40' * 2400)
        c.cancel()
        self.assertTrue(s.cut)
        self.assertTrue(s.out_q.empty())
        self.assertTrue(c.cancelled)

    def test_introduces_as_ai_unless_turned_off(self):
        me = dict(agent.DEFAULTS, owner_name='사용자', owner_phone='01012345678')
        for text in (agent.SYSTEM, live.INSTRUCTIONS):
            on = agent.personalize(text, agent.owner_fields(me))
            off = agent.personalize(text, agent.owner_fields(dict(me, introduce=False)))
            self.assertIn('안녕하세요, 사용자님 부탁으로 대신 전화한 AI예요. ', on)
            self.assertNotIn('안녕하세요, 사용자님 부탁으로', off)
            self.assertIn('대신 전화한 AI예요"라고', off)         # 꺼도 물으면 사실대로 답한다
            self.assertNotIn('{intro', on + off)

    def test_handoff_off_ends_needs_user(self):
        c = self.call(handoff=False)
        with patch.object(agent.subprocess, 'run') as run:
            c.handoff('민감정보 입력 필요')
        run.assert_not_called()
        self.assertTrue(c.done.is_set())
        self.assertEqual(c.outcome, 'needs_user')

    def test_cancel_before_voice_setup_never_dials(self):
        c = self.call()
        c.end('failed', '직접 끊었어요')
        with patch.object(live.phone, 'dial') as dial, \
             patch.object(live, 'ensure_voice', return_value='voice_mock'), \
             patch.object(live.phone, 'set_mic', return_value=(True, 'OK')), \
             patch.object(live.asyncio, 'run') as run:
            def finish(call, outcome, summary): return outcome
            self.assertEqual(live.run_call(c, c.a, c.cfg, '', None, 'unused', finish, 'unused'), 'failed')
        dial.assert_not_called()
        run.assert_not_called()

    def test_cli_pid_zero_is_not_live_engine(self):
        self.assertFalse(cli.alive(0))
        self.assertFalse(cli.alive(-1))

    def test_stale_judge_rejected_after_user_was_flushed(self):
        c = self.call()
        s = live.Session(c, '', 'm', 'v', 'b', [], {}, [], False, None)
        def judge(*a, **kw):
            s.heard = '아직 이야기 중입니다'
            s.heard_at = time.time() + .01
            s.flush('user')
            return {'outcome': 'success', 'summary': '이전 발화 기준 판정'}
        s._ask_judge = judge
        s._judge()
        self.assertFalse(c.done.is_set())

    def test_cli_waits_for_its_own_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'state.json'
            path.write_text(json.dumps({'pid': os.getpid(), 'request_id': 'other'}))
            with patch.object(cli, 'STATE', str(path)):
                self.assertIsNone(cli.state(request_id='mine'))
                self.assertEqual(cli.state(request_id='other')['request_id'], 'other')

    def test_mcp_bad_tool_does_not_kill_server(self):
        bad = mcp_server.handle({'id': 1, 'method': 'tools/call', 'params': {'name': 'call_start', 'arguments': {}}})
        self.assertTrue(bad['result']['isError'])
        good = mcp_server.handle({'id': 2, 'method': 'tools/list'})
        self.assertEqual(len(good['result']['tools']), 8)

    def test_mcp_cli_timeout_becomes_tool_error(self):
        import subprocess
        with patch.object(mcp_server, 'run', side_effect=subprocess.TimeoutExpired('test', 120)):
            result = mcp_server.handle({'id': 1, 'method': 'tools/call', 'params': {'name': 'call_status'}})
        self.assertTrue(result['result']['isError'])

    def test_stale_audio_dropped_even_after_caller_quiet(self):
        c = self.call()
        s = live.Session(c, '', 'm', 'v', 'b', [], {}, [], False, None)
        s.gate = True
        c.human = True
        s.held = bytearray(b'\x00\x40' * 2400)
        s.held_at = time.time() - live.MAX_HOLD - 1
        s.last_voice = 0
        s._release()
        self.assertTrue(s.out_q.empty())
        self.assertFalse(s.held)

    def test_cleanup_after_partial_start(self):
        c = self.call()
        s = live.Session(c, '', 'm', 'v', 'b', [], {}, [], False, None)
        s.cleanup()

    def test_events_waits_for_final_result_not_stop_request(self):
        import urllib.request
        c = self.call()
        port = agent.serve(c)
        c.end('failed', '직접 끊었어요')
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/events?since=0&wait=0') as response:
            result = json.load(response)
        self.assertFalse(result['ended'])
        with patch.object(agent.time, 'sleep'):
            agent.finish(c, c.outcome, c.summary)
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/events?since=0&wait=0') as response:
            result = json.load(response)
        self.assertTrue(result['ended'])
        self.assertEqual(result['events'][-1]['tag'], '결과')

    def test_english_mode_owner_fields_and_instructions(self):
        me = dict(agent.DEFAULTS, owner_name='김민준', owner_phone='01012345678',
                  owner_name_en='Minjun Kim', owner_phone_en='081-234-5678')
        on = live.personalize(live.INSTRUCTIONS_EN, agent.owner_fields(me, 'en'))
        off = live.personalize(live.INSTRUCTIONS_EN, agent.owner_fields(dict(me, introduce=False), 'en'))
        self.assertIn("Hello, I'm an AI assistant calling on behalf of Minjun Kim. ", on)
        self.assertNotIn("Hello, I'm an AI assistant", off)
        self.assertIn('081-234-5678', on)
        self.assertNotIn('{intro', on + off)
        self.assertNotIn('{owner_', on + off)
        ov = agent.owner_fields(me, 'en', name_override='Alex', phone_override='099-111-2222')
        self.assertEqual((ov['owner_name'], ov['owner_phone']), ('Alex', '099-111-2222'))
        c = self.call(lang='en', number='021234567', task='Book a table for 2 at 7 PM')
        self.assertIn('[영어 통화 모드]', c.system)
        self.assertIs(c.cue, agent.CUE_EN)

    def test_english_live_uses_en_voice_and_skips_korean_hello(self):
        c = self.call(lang='en', number='01012345678', task='Book a table for 2 at 7 PM')
        captured = {}
        def fake_run(coro):
            captured['voice'] = c.live_session.voice
            captured['voice_prompt'] = c.live_session.voice_prompt
            captured['hello'] = c.live_session.hello
            coro.close()
            c.end('success', '예약했어요.')
        with patch.object(live, 'ensure_hello') as hello, \
             patch.object(live, 'ensure_voice') as ensure_v, \
             patch.object(live.phone, 'dial', return_value=(True, 'OK dial')), \
             patch.object(live.phone, 'set_mic', return_value=(True, 'OK')), \
             patch.object(live.phone, 'hangup', return_value=(True, 'OK')), \
             patch.object(live.asyncio, 'run', side_effect=fake_run):
            def finish(call, outcome, summary): return outcome
            self.assertEqual(live.run_call(c, c.a, c.cfg, '', None, 'unused', finish, 'unused'), 'success')
        hello.assert_not_called()
        ensure_v.assert_not_called()
        self.assertEqual(captured['voice'], 'cedar')
        self.assertEqual(captured['voice_prompt'], '')
        self.assertEqual(captured['hello'], [])

    def test_english_say_skips_koread_and_uses_en_tts(self):
        c = self.call(lang='en', number='021234567', task='Reservation')
        with patch.object(agent.subprocess, 'run') as run, \
             patch.object(agent.subprocess, 'Popen') as popen:
            run.return_value = type('R', (), {'stdout': '1.0'})()
            c.say('Table for 2 at 7 PM')
        say_cmd = run.call_args_list[0].args[0]
        self.assertEqual(say_cmd[:3], ['say', '-v', 'Samantha'])
        self.assertEqual(say_cmd[-1], 'Table for 2 at 7 PM')
        popen.assert_called()

    def test_thai_mode_owner_fields_instructions_and_tts(self):
        me = dict(agent.DEFAULTS, owner_name='김민준', owner_phone='01012345678',
                  owner_name_en='Minjun Kim', owner_phone_en='081-234-5678')
        on = live.personalize(live.INSTRUCTIONS_TH, agent.owner_fields(me, 'th'))
        off = live.personalize(live.INSTRUCTIONS_TH, agent.owner_fields(dict(me, introduce=False), 'th'))
        self.assertIn('สวัสดีครับ ผมเป็นผู้ช่วย AI โทรแทนคุณMinjun Kimครับ ', on)
        self.assertNotIn('ผมเป็นผู้ช่วย AI โทรแทนคุณMinjun Kimครับ ', off)
        self.assertIn('081-234-5678', on)
        self.assertNotIn('{intro', on + off)
        self.assertNotIn('{owner_', on + off)
        th_cfg = dict(me, owner_name_th='มินจุน', owner_phone_th='089-000-1111')
        ov = agent.owner_fields(th_cfg, 'th')
        self.assertEqual((ov['owner_name'], ov['owner_phone']), ('มินจุน', '089-000-1111'))
        c = self.call(lang='th', number='021234567', task='오늘 저녁 7시 2명 예약')
        self.assertIn('[태국어 통화 모드]', c.system)
        self.assertIs(c.cue, agent.CUE_TH)
        with patch.object(agent.subprocess, 'run') as run, \
             patch.object(agent.subprocess, 'Popen') as popen:
            run.return_value = type('R', (), {'stdout': '1.0'})()
            c.say('สวัสดีครับ')
        say_cmd = run.call_args_list[0].args[0]
        self.assertEqual(say_cmd[:3], ['say', '-v', 'Kanya'])
        self.assertEqual(say_cmd[-1], 'สวัสดีครับ')
        popen.assert_called()

    def test_thai_live_uses_th_voice_and_skips_korean_hello(self):
        c = self.call(lang='th', number='0812345678', task='오늘 저녁 7시 2명 예약')
        captured = {}
        def fake_run(coro):
            captured['voice'] = c.live_session.voice
            captured['voice_prompt'] = c.live_session.voice_prompt
            captured['hello'] = c.live_session.hello
            coro.close()
            c.end('success', '예약했어요.')
        with patch.object(live, 'ensure_hello') as hello, \
             patch.object(live, 'ensure_voice') as ensure_v, \
             patch.object(live.phone, 'dial', return_value=(True, 'OK dial')), \
             patch.object(live.phone, 'set_mic', return_value=(True, 'OK')), \
             patch.object(live.phone, 'hangup', return_value=(True, 'OK')), \
             patch.object(live.asyncio, 'run', side_effect=fake_run):
            def finish(call, outcome, summary): return outcome
            self.assertEqual(live.run_call(c, c.a, c.cfg, '', None, 'unused', finish, 'unused'), 'success')
        hello.assert_not_called()
        ensure_v.assert_not_called()
        self.assertEqual(captured['voice'], 'cedar')
        self.assertEqual(captured['voice_prompt'], '')
        self.assertEqual(captured['hello'], [])

    def test_international_phone_normalization(self):
        self.assertEqual(agent.norm_phone('+82 10-1234-5678'), '01012345678')
        self.assertEqual(agent.norm_phone('82-10-1234-5678'), '01012345678')
        self.assertEqual(agent.norm_phone('+66 2 123 4567'), '+6621234567')
        self.assertEqual(agent.norm_phone('+66 81-234-5678'), '+66812345678')
        self.assertEqual(agent.norm_phone('02-123-4567'), '021234567')
        self.assertEqual(agent.norm_phone('+1 (212) 555-0123'), '+12125550123')
        self.assertEqual(cli.norm_phone('+66 2 123 4567'), '+6621234567')
        self.assertEqual(cli.norm_phone('+82 10-1234-5678'), '01012345678')

    # ---- 2026-12-23
    def test_language_follows_country_code_unless_chosen(self):
        self.assertEqual([agent.lang_for(n) for n in ('+66212345678', '+12125550123', '01012345678', '0212345678')], ['th', 'en', 'ko', 'ko'])
        self.assertEqual(self.call(number='+66 2 123 45678').lang, 'th')
        self.assertEqual(self.call(number='+66 2 123 45678', lang='auto').lang, 'th')
        self.assertEqual(self.call(number='+66 2 123 45678', lang='ko').lang, 'ko')
        self.assertEqual(self.call(number='010-1234-5678').lang, 'ko')

    def test_signal_cancel_does_not_deadlock_on_held_queue_lock(self):
        """메인 스레드가 재생 줄 잠금을 쥔 순간 신호가 와도 스스로 막히지 않는다."""
        import subprocess
        code = """
import argparse,os,signal,sys,threading,time
sys.path.insert(0, %r)
import agent, live
a = argparse.Namespace(number='000', task='t', extra='', speak=True, handoff=True, brain='auto', practice=False, replay=None)
c = agent.Call(a, dict(agent.DEFAULTS, owner_name='x', owner_phone='01012345678'))
s = c.live_session = live.Session(c, '', 'm', 'v', 'b', [], {}, [], False, None)
src = open(agent.__file__).read()
line = next(l for l in src.splitlines() if 'signal.signal(signal.SIGTERM' in l).strip()
exec(line, {'signal': signal, 'threading': threading, 'call': c})
with s.out_q.mutex:
    os.kill(os.getpid(), signal.SIGTERM); time.sleep(.3)
assert c.done.wait(2); time.sleep(.2); assert s.cut; print('OK')
""" % str(ROOT)
        r = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=15)
        self.assertIn('OK', r.stdout, r.stderr[-400:])

    def test_hangup_retries_until_really_idle(self):
        states = iter(['incall'] * 8 + ['idle'])
        with patch.object(agent.phone, '_run', return_value=(0, 'OK hangup', '')) as run, \
             patch.object(agent.phone, 'state', side_effect=lambda: next(states)), patch.object(agent.phone.time, 'sleep'):
            self.assertTrue(agent.phone.hangup()[0])
        self.assertEqual(run.call_count, 2)
        with patch.object(agent.phone, '_run', return_value=(4, '', '없음')), \
             patch.object(agent.phone, 'state', return_value='incall'), patch.object(agent.phone.time, 'sleep'):
            self.assertFalse(agent.phone.hangup()[0])

    def test_dial_timeout_never_redials(self):
        with patch.object(agent.phone, '_run', return_value=(agent.phone.TIMEOUT, '', '응답 없음')) as run, \
             patch.object(agent.phone, 'hangup', return_value=(True, '')) as hangup:
            self.assertFalse(agent.phone.dial('0212345678')[0])
        run.assert_called_once(); hangup.assert_called_once()

    def test_mic_flag_recovers_after_crash(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(agent.phone, 'MIC_FLAG', os.path.join(tmp, 'f')), \
             patch.object(agent.phone, '_run', return_value=(0, 'OK', '')) as run:
            self.assertFalse(agent.phone.recover())            # 평소에는 사용자의 마이크를 건드리지 않는다
            run.assert_not_called()
            agent.phone.set_mic('AICall Mic')
            self.assertTrue(agent.phone.recover())
            self.assertEqual(run.call_args.args, ('mic', agent.phone.DEFAULT_MIC))
            self.assertFalse(agent.phone.recover())

    def test_partial_keypad_is_told_to_brain(self):
        c = self.call()
        with patch.object(agent.phone, 'dtmf', return_value=(False, '통화 중 키 3 버튼 못 찾음 입력됨=2')):
            self.assertTrue(c.press('1234#'))
        self.assertIn('AI누름: 12 (전체 1234# 중 여기까지만 눌림)', c.convo)

    def test_same_key_allowed_only_for_new_prompt(self):
        c = self.call()
        with patch.object(agent.phone, 'dtmf', return_value=(True, 'OK')) as dtmf:
            c.on_final('수신거부는 1번을 눌러 주세요'); self.assertIsNone(c.press('1'))
            c.last_press_t -= 4
            self.assertTrue(c.press('1'))                      # 같은 안내
            c.on_final('번호가 맞으면 1번을 눌러 주세요'); self.assertIsNone(c.press('1'))
        self.assertEqual(dtmf.call_count, 2)

    def test_late_decision_dropped_when_human_answers(self):
        c = self.call()
        def decide(_):
            c.human = True
            return {'action': 'press', 'keys': '1'}
        c.decide = decide; c.cue_hit = True
        with patch.object(agent.phone, 'dtmf') as dtmf:
            c.decider()
        dtmf.assert_not_called()

    def test_handoff_stops_listening_until_resume(self):
        c = self.call()
        s = c.live_session = live.Session(c, '', 'm', 'v', 'b', [], {}, [], False, None)
        s.gate = True; c.ars = True
        with patch.object(agent.subprocess, 'run'), patch.object(agent.phone, 'dtmf') as dtmf:
            c.handoff('생년월일')
            self.assertTrue(c.private)
            self.assertTrue(c.press('1')); c.say('말')
            dtmf.assert_not_called()
        self.assertEqual(s._verdict_after_hangup()[0], 'needs_user')
        s.heard = '구공공일공일'
        self.assertTrue(c.resume()[0])
        self.assertEqual(s.heard, ''); self.assertFalse(c.private)
        self.assertFalse(c.resume()[0])

    def test_judge_hands_off_when_voice_model_forgets(self):
        for on in (True, False):
            c = self.call(handoff=on); c.convo.append('상대: 생년월일을 말씀해 주세요')
            seen = {}
            def llm(path, body):
                seen['tools'] = [t['function']['name'] for t in body['tools']]
                return {'choices': [{'message': {'tool_calls': [{'function': {'name': 'handoff', 'arguments': '{"reason": "생년월일이 필요해요"}'}}]}}]}
            s = c.live_session = live.Session(c, '', 'm', 'v', 'b', [], {}, [], False, llm)
            s.gate = True
            with patch.object(agent.subprocess, 'run') as run:
                s._judge()
                self.assertEqual('handoff' in seen['tools'], on)
                if on:
                    self.assertFalse(c.done.is_set()); self.assertTrue(s.pause_at); self.assertIn('기다려', s.say_next)
                    n = run.call_count; s._handoff('또'); self.assertEqual(run.call_count, n)

    # ---- 첫마디·찾아보기 (12-23)
    def live_call(self, **kw):
        c = self.call(number=kw.pop('number', '0212345678'), **kw)
        s = c.live_session = live.Session(c, '', 'm', 'v', 'b', [], {}, [], False, None)
        s.gate = True; s.opener, s.opener_text = b'\x00\x40' * live.RATE, '안녕하세요, 예약되나요?'
        now = time.time()
        s.picked_at, s.burst_at, s.burst_n, s.last_voice = now - 3, now - 1.4, 1.0, now - 0.4
        return c, s

    def test_opener_plays_before_transcript(self):
        c, s = self.live_call()
        self.assertIsNone(s._open()); self.assertTrue(s.opening); self.assertIn('이미', s.note)
        s._open(); self.assertGreater(s.out_q.qsize(), 0)
        s._route(b'\x00\x40' * 2400); self.assertFalse(s.held)            # 음성 모델의 같은 인사는 버린다
        s.heard = '네 성수식당입니다'; s.flush('user')
        self.assertEqual([x[:2] for x in c.convo], ['상대', 'AI'])

    def test_opener_waits_for_long_or_toll_free(self):
        for number, n in (('0212345678', 2.5), ('0801234567', 1.0), ('15881234', 1.0)):
            c, s = self.live_call(number=number); s.burst_n = n
            s._open(); self.assertFalse(s.opened, number)

    def test_opener_stops_on_ars_and_replays_for_human(self):
        c, s = self.live_call(); s._open(); s._open()
        s.heard = '고객센터입니다 상담원은 0번을 눌러'
        s._open(); self.assertFalse(s.opened); self.assertEqual(s.open_buf, b'')
        c.ars = True; s.flush('user'); c.act({'action': 'human'}); s.speech_until = 0
        s._open(); self.assertTrue(s.opened)

    def test_reply_started_before_human_switch_is_whole(self):
        word = b'\x00\x40' * 2400
        for opener, late in ((b'\x00\x40' * live.RATE, False), (b'', False), (b'', True)):
            c, s = self.live_call(); s.opener = opener; c.ars = True
            s._route(word); s.audio_at = time.time()              # 자동 안내로 알고 붙잡은 "안녕하세요"
            if late:
                s.last_voice = time.time() + 0.01                 # 그 뒤에 상대가 또 말했다 → 자동 안내에 한 말
            c.act({'action': 'human'})
            s._route(word)                                        # 나머지 "오늘 몇 시까지…"
            if opener:
                self.assertFalse(s.held); s._open(); self.assertTrue(s.opened)      # 준비한 첫마디가 대신 나간다
            else:
                self.assertEqual(len(s.held), len(word) * (1 if late else 2))

    def test_ars_tail_is_not_a_person(self):
        c, s = self.live_call(); c.ars = True
        self.assertFalse(s._greets('주십시오')); self.assertTrue(s._greets('상담원 김민지입니다')); self.assertFalse(s._greets('AI 상담사 하나입니다'))

    def test_answer_reaches_session_and_sensitive_is_refused(self):
        c, s = self.live_call()
        with patch.object(c, '_helper'):
            s._ask('8시도 되는지'); self.assertIs(s.asking, c.questions[0])
        self.assertIn('AI가 말하지', c.answer('카드는 1234-5678-1234-5678이에요'))
        self.assertIsNone(c.answer('네, 8시 괜찮아요', c.questions[0]['id']))
        s.last_voice = 0
        self.assertIn('8시 괜찮아요', s._answer()); self.assertIsNone(s.asking)
        self.assertTrue(c.answer('늦은 답', c.questions[0]['id']))

    def test_helper_echoing_question_asks_owner(self):
        c, s = self.live_call()
        reply = lambda t: {'choices': [{'message': {'tool_calls': [{'function': {'name': 'answer', 'arguments': json.dumps({'text': t})}}]}}]}
        for text, tag in (('알레르기가 있는 분이 있나요?', '답필요'), ('8시도 괜찮아요', '답변')):
            q = {'id': len(c.questions) + 1, 'q': '질문', 'answer': None}; c.questions.append(q)
            with patch.object(agent, 'openai', return_value=reply(text)), patch.object(agent.subprocess, 'run'):
                c._helper(q)
            self.assertEqual(c.events[-1]['tag'], tag)

    def test_private_question_goes_to_owner_not_helper(self):
        c, s = self.live_call()
        with patch.object(c, 'ask') as ask, patch.object(c, 'handoff') as handoff:
            s._ask('상대가 생년월일을 물었다')
        ask.assert_not_called(); handoff.assert_called_once()

    def test_promise_to_check_starts_lookup(self):
        for said, n in (('잠시만요, 확인해 볼게요.', 1), ('확인해서 다시 연락드리겠습니다.', 0), ('네, 두 명입니다.', 0), ('One moment, let me check.', 1)):
            c, s = self.live_call()
            c.convo += ['상대: 알레르기 있으신가요', 'AI말함: ' + said]
            with patch.object(s, '_ask_judge', return_value=None), patch.object(c, '_helper'):
                s._judge()
            self.assertEqual(len(c.questions), n, said)
            if n:
                self.assertEqual(c.questions[0]['q'], '알레르기 있으신가요')

    def test_found_answer_is_spoken_not_handed_off(self):
        for reason, n in (('서울숲역은 수인분당선이라고 답해 주세요', 0), ('상대가 생년월일을 물음', 1)):
            c, s = self.live_call(); c.human = True; s.answered_at = time.time()
            async def send(obj): pass
            with patch.object(s, 'send', send), patch.object(s, '_handoff') as handoff:
                live.asyncio.run(s.tool({'name': 'handoff', 'call_id': 'x', 'arguments': json.dumps({'reason': reason})}))
            self.assertEqual(handoff.call_count, n, reason)

    def test_unanswered_question_moves_on(self):
        c, s = self.live_call()
        with patch.object(c, '_helper'):
            s._ask('주차 되는지')
        s.ask_at -= live.ASK_WAIT + 1; s.last_voice = 0
        self.assertIn('다시 연락', s._answer()); self.assertIsNone(s.asking)
        self.assertTrue(c.answer('늦었지만 됩니다', c.questions[0]['id'])); self.assertFalse(s.answers)

    def test_input_is_muted_before_owner_is_notified(self):
        c, s = self.live_call(); seen = []
        with patch.object(agent.subprocess, 'run', side_effect=lambda *a, **k: seen.append((bool(s.pause_at), c.private))):
            s._handoff('생년월일')
            s.pause_at = 0.0; c.handoff('생년월일')
        self.assertEqual(seen, [(True, False), (False, True)])

    def test_opener_finished_then_ars_is_reused(self):
        c, s = self.live_call(); s._open(); s.open_buf = b''; s.speech_until = 0
        c.ars = True; s._open(); self.assertFalse(s.opened); self.assertFalse(s.nudged); self.assertEqual(s.said_at, 0)

    def test_reply_during_opener_is_answered(self):
        c, s = self.live_call(); s._open(); s.open_buf = b''; s.open_voice = 0.5; s.speech_until = time.time() - 0.6
        self.assertIn('이어 간다', s._open()); self.assertFalse(s.opening)

    def test_early_decision_dropped_when_menu_continues(self):
        c = self.call(); acts = []
        c.hybrid = True; c.silence = 0.3
        def decide(_):
            time.sleep(0.05); c.on_interim('이번은 해지'); return {'action': 'press', 'keys': '1'}
        c.decide, c.act = decide, acts.append
        c.on_final('일번은 조회')
        t = threading.Thread(target=c.decider, daemon=True); t.start(); time.sleep(0.25); c.done.set(); t.join(1)
        self.assertEqual(acts, [])

    def test_private_rule_matches_handoff_setting(self):
        for t in (live.INSTRUCTIONS, live.INSTRUCTIONS_EN, live.INSTRUCTIONS_TH):
            self.assertEqual(t.count('{private_rule}'), 1)

    def test_foreign_callback_number_in_korean_call(self):
        self.assertIn('육육', agent.owner_fields(dict(agent.DEFAULTS, owner_name='x', owner_phone='+66812345678'))['owner_phone_ko'].replace(' ', ''))

    def test_say_during_human_call_goes_through_voice_model(self):
        c = self.call(); c.human = True
        s = c.live_session = live.Session(c, '', 'm', 'v', 'b', [], {}, [], False, None); s.gate = True
        port = agent.serve(c)
        with patch.object(agent.subprocess, 'Popen') as popen:
            urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{port}/say', data='{"text":"창가 자리"}'.encode(), method='POST')).read()
        popen.assert_not_called(); self.assertEqual(s.say_next, '창가 자리')

    def test_emergency_number_never_dialed(self):
        with patch.object(sys, 'argv', ['agent.py', '119', '시험', '--speak']), patch.object(agent.phone, 'dial') as dial:
            self.assertEqual(agent.main(), 1)
        dial.assert_not_called()

    def test_cli_rejects_unknown_flag_and_extension(self):
        for argv in (['call', '0212345678', '용건', '--langth'], ['call', '0212345678', '용건', '--lang'], ['call', '02-123-4567,123', '용건']):
            with patch.object(sys, 'argv', ['aicall'] + argv), patch.object(cli, 'state', return_value=None), \
                 patch.object(cli.subprocess, 'run') as run, self.assertRaises(SystemExit):
                cli.main()
            run.assert_not_called()

    def test_status_after_call_returns_last_result(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cli, 'DATA', tmp):
            self.assertIsNone(cli.last_call())
            os.makedirs(tmp + '/calls')
            Path(tmp, 'calls', '261223_100000_0212345678.md').write_text('# 통화\n\n결과: success — 예약됐어요.\n')
            r = cli.last_call()
        self.assertEqual((r['number'], r['outcome'], r['summary']), ('0212345678', 'success', '예약됐어요.'))

if __name__ == '__main__':
    unittest.main(verbosity=2)
