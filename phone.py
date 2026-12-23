"""macOS 27 전화 앱 조작 — phonectl(접근성 기반 Swift 도구)을 부르는 얇은 래퍼.
화면 좌표·마우스 이벤트 없이 전화 앱 키패드로 발신하고, 통화 중 배너 버튼으로 키패드·종료를 누른다."""
import os, subprocess, threading, time

HERE = os.path.dirname(os.path.abspath(__file__))
CTL = os.path.join(HERE, "phonectl")


MIC_FLAG = os.path.join(os.environ.get("AICALL_DATA") or HERE, "mic_borrowed")   # 전화 앱 마이크를 가상 장치로 바꿔 둔 동안만 있다. 엔진이 비정상 종료하면 남아서 recover()가 되돌린다
DEFAULT_MIC = "시스템 설정값 사용"
TIMEOUT = 124


def _run(*args, timeout=30):
    try:
        r = subprocess.run([CTL, *args], capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError) as e:   # 예외가 새면 마이크·전화를 되돌리는 정리 단계까지 건너뛴다
        return TIMEOUT, "", f"phonectl {args[0]} 응답 없음 ({type(e).__name__})"
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


def dial(number):
    """전화 앱 키패드에 번호를 넣고 통화를 누른다. 입력값이 다르면 걸지 않는다. (성공, 메시지)"""
    rc, out, err = _run("dial", number, timeout=40)
    if rc == TIMEOUT:                          # 통화를 이미 눌렀는지 알 수 없다 → 다시 걸지 않고, 걸렸으면 끊는다
        hangup()
        return False, err
    if rc != 0 and "통화 누르기" not in err:   # 직전 통화 화면이 남아 있으면 키패드가 늦게 뜬다. 통화 버튼을 누르기 전 실패만 다시 시도한다
        time.sleep(2.5)
        rc, out, err = _run("dial", number, timeout=40)
    return rc == 0, out if rc == 0 else err


def dtmf(keys):
    """통화 중 키패드 숫자 입력. (성공, 메시지). 중간에 막히면 메시지에 "입력됨=N"(이미 눌린 개수)이 들어 있다."""
    rc, out, err = _run("dtmf", keys)
    return rc == 0, out if rc == 0 else err


def hangup():
    """끊고, 정말 끊겼는지 통화 상태로 확인한다. 안 끊겼으면 세 번까지 다시 누른다. (성공, 메시지)"""
    msg = ""
    for _ in range(3):
        rc, out, err = _run("hangup")
        msg = out if rc == 0 else err
        for _ in range(8):
            time.sleep(0.15)
            if state() == "idle":
                return True, msg
    return False, msg


def set_mic(device):
    """전화 앱 오디오 메뉴의 마이크 장치 선택. (성공, 메시지)"""
    if device != DEFAULT_MIC:
        open(MIC_FLAG, "w").close()
    rc, out, err = _run("mic", device)
    if device == DEFAULT_MIC and rc == 0 and os.path.exists(MIC_FLAG):
        os.remove(MIC_FLAG)
    return rc == 0, out if rc == 0 else err


def state():
    """'incall' 또는 'idle'"""
    rc, out, _ = _run("state")
    return out.split(" ", 1)[0] if rc == 0 else "unknown"


def recover(hang=False):
    """엔진이 정리하지 못하고 죽은 뒤: 가상 장치로 남은 전화 앱 마이크를 되돌린다. hang이면 그 엔진이 걸어 둔 전화도 끊는다."""
    if not os.path.exists(MIC_FLAG):
        return False
    if hang and state() == "incall":
        hangup()
    return set_mic(DEFAULT_MIC)[0]


class watch_connect:
    """상대가 전화를 받는 순간을 잡는다. 맥 통화 데몬이 연결될 때 한 번 남기는 시스템 로그를 실시간으로 본다.
    발신 전에 만들어 둔다. 로그를 못 읽는 계정(관리자 아님)이면 거짓(False)으로 평가된다."""
    PRED = 'process == "callservicesd" AND eventMessage BEGINSWITH "connectedChangedForCall"'

    def __init__(self):
        self.connected = threading.Event()
        try:
            self.p = subprocess.Popen(["/usr/bin/log", "stream", "--style", "compact", "--predicate", self.PRED],
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, text=True)
        except OSError:
            self.p = None
            return
        threading.Thread(target=self._read, daemon=True).start()
        time.sleep(0.3)                        # 권한이 없으면 바로 끝난다

    def __bool__(self):
        return self.p is not None and self.p.poll() is None

    def _read(self):
        for line in self.p.stdout:
            if "] connectedChangedForCall" in line:     # 첫 줄은 조건식을 되풀이하는 머리말이라 걸러낸다
                self.connected.set()
                return

    def stop(self):
        if self.p is not None:
            self.p.terminate()
            self.p.wait(timeout=2)
