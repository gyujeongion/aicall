"""숫자·단위를 한국 사람이 말하는 대로 한글로 바꾼다. 음성 모델에 숫자를 그대로 주면 19시를 '열아홉 시', 14일을 '열네 일'로 읽는다.
큰 갈래는 둘이다: 세는 말(명·개·시·살…)은 하나둘셋, 나머지(날짜·분·원·층·호…)는 일이삼."""
import re

SINO = "영일이삼사오육칠팔구"
DIGIT = "공일이삼사오육칠팔구"                     # 전화번호·예약번호는 0을 '공'으로 읽는다
ONES = ["", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉"]
TENS = ["", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔"]
ABOUT = {1: "한두", 2: "두세", 3: "서너", 4: "네다섯", 5: "대여섯", 6: "예닐곱", 7: "일고여덟", 8: "여덟아홉"}    # 2~3명 → 두세 명

# 하나둘셋으로 세는 말. 뒤에 붙으면 다른 낱말이 되는 것은 뺀다(개월·장소·병원…)
COUNT = (r"명|사람|개(?!월|국|년|소|사)|장(?!소|기|조)|잔|병(?!원|동)|살|마리|권|그릇|군데|곳|가지|켤레|벌|송이|자리|테이블|줄|판|봉지|박스|상자|통(?!화|신)|"
         r"팀|쌍|조각|캔|컵|접시|건(?!물|강)|곡|배(?!송|달)|채|그루|끼|알|묶음|세트|시간|달(?!러)|대(?!\s*\d)|번째|번(?!지|호|길)")
# 어림수로 붙여 읽는 일이삼 단위(2~3일 → 이삼일). 층·월·호는 '일 층에서 이 층'처럼 따로 읽는다
ABOUT_SINO = r"일(?!요일)|주(?!문|소)|개월|년|분|초|인분|만|천|백|박(?!스)|퍼센트"
UNITS = {"%": "퍼센트", "％": "퍼센트", "km": "킬로미터", "kg": "킬로", "cm": "센티", "mm": "밀리", "ml": "밀리리터", "㎡": "제곱미터", "m²": "제곱미터", "m2": "제곱미터",
         "gb": "기가", "mb": "메가", "tb": "테라", "℃": "도", "°c": "도", "m": "미터", "g": "그램", "l": "리터"}
WHEN = "오전|오후|새벽|아침|점심|낮|저녁|밤"
TIL = r"\s*[~∼〜–—-]\s*"
WEEK = r"\s*\((월|화|수|목|금|토|일)(?:요일)?\)"
N0 = r"(?<![\dA-Za-z.,:/-])"                        # 숫자가 새로 시작하는 자리 (A4·MP3 같은 이름 속 숫자는 건드리지 않는다)


def digits(s):
    return "".join(DIGIT[int(c)] for c in s if c.isdigit())


def sino(n):
    """35000 → 삼만 오천, 15000 → 만 오천"""
    if n == 0:
        return "영"
    if n >= 10 ** 16:                                # 읽을 단위가 없는 긴 숫자는 하나씩
        return digits(str(n))
    parts = []
    for size, name in ((10 ** 12, "조"), (10 ** 8, "억"), (10 ** 4, "만"), (1, "")):
        q, n = divmod(n, size)
        if not q:
            continue
        s = ""
        for unit, u in ((1000, "천"), (100, "백"), (10, "십"), (1, "")):
            d, q = divmod(q, unit)
            if d:
                s += ("" if d == 1 and u else SINO[d]) + u
        parts.append("만" if name == "만" and s == "일" and not parts else s + name)
    return " ".join(parts)


def native(n):
    """세는 말 앞의 꼴: 2 → 두, 20 → 스무, 21 → 스물한"""
    return "스무" if n == 20 else TENS[n // 10] + ONES[n % 10] if 0 < n < 100 else sino(n)


def decimal(s):
    """'1.5' → 일 점 오, '3' → 삼"""
    a, _, b = s.partition(".")
    return sino(int(a)) + (" 점 " + "".join(SINO[int(c)] for c in b) if b else "")


def count(n, unit):
    """세는 말. 큰 수는 사람들도 일이삼으로 말한다(45명 → 사십오 명, 24시간 → 이십사 시간)."""
    if unit == "번째" and n == 1:
        return "첫 번째"
    if unit == "달" and n in (3, 4):
        return ("석" if n == 3 else "넉") + " 달"
    if unit == "대" and n >= 10 and n % 10 == 0:     # 20대 손님
        return sino(n) + " 대"
    top = {"살": 100, "시간": 24}.get(unit, 40)
    return (native(n) if n < top else sino(n)) + " " + unit


def clock(h, m, said, day=False, full=False):
    """시각. said=앞에 오전·저녁 같은 말이 이미 있음, day=앞에 날짜가 있음, full=24시간 표기라 오전도 밝혀야 함"""
    if h in (0, 24) and not m and day and h == 0:
        return "영 시"                               # '20일 밤 열두 시'는 20일이 끝나는 밤으로 들린다
    label = ("새벽" if m else "밤") if h in (0, 24) else "오후" if 13 <= h <= 17 else "저녁" if 18 <= h <= 21 else "밤" if h >= 22 else \
        ("낮" if h == 12 else "새벽" if h < 6 else "오전") if full else ""
    out = ("" if said or not label else label + " ") + native(h % 12 or 12) + " 시"
    return out + (" 반" if m == 30 else f" {sino(m)} 분" if m else "")


def _times(t):
    t = re.sub(r"(?i)(?<![a-z])(am|pm)\s*(?=\d)", lambda m: ("오전 " if m[1].lower() == "am" else "오후 "), t)
    t = re.sub(r"(오전|오후)\s+(\d{1,2})(?=\s*(?:에|$|[,.]))", r"\1 \2시", t)                                  # PM 7 → 오후 7시
    t = re.sub(r"(?i)" + N0 + r"(\d{1,2}(?::\d{2}|시)?)\s*(am|pm)(?![a-z])",
               lambda m: ("오전 " if m[2].lower() == "am" else "오후 ") + (m[1] if not m[1].isdigit() else m[1] + "시"), t)
    one = r"(\d{1,2})(?::([0-5]\d)(?!\d)(?:\s*시)?|\s*시(?!간|리즈|즌|설|험)(?:\s*(\d{1,2})\s*분|\s*(반)(?![가-힣]))?)"
    when = rf"(?:({WHEN})\s*)?"

    def parse(g):
        return int(g[0]), 30 if g[3] else int(g[1] or g[2] or 0)

    def before(m):
        return bool(re.search(r"(일|요일|날|\d\))\s*$", m.string[:m.start()]))

    def pair(m):
        g = m.groups()
        (h1, m1), (h2, m2) = parse(g[1:5]), parse(g[6:10])
        if h1 > 24 or h2 > 24:
            return m[0]
        full = not g[0] and (h2 >= 13 or m[0].startswith("0"))
        a, b = clock(h1, m1, g[0], before(m), full), clock(h2, m2, g[5], False, full)
        if not g[0] and not g[5] and a.split()[0] == b.split()[0] and re.match(WHEN, a):
            b = b.split(" ", 1)[1]                   # 저녁 일곱 시에서 아홉 시
        return (g[0] + " " if g[0] else "") + a + "에서 " + (g[5] + " " if g[5] else "") + b

    def single(m):
        h, mi = parse(m.groups()[1:])
        if h > 24:
            return m[0]
        return (m[1] + " " if m[1] else "") + clock(h, mi, m[1], before(m), m[2][0] == "0" and bool(m[3]))

    t = re.sub(N0 + when + r"(\d{1,2})" + TIL + r"(\d{1,2})(?=\s*시(?!간|리즈|즌|설|험))", lambda m: f"{(m[1] + ' ') if m[1] else ''}{m[2]}시~{m[3]}", t)   # 7~8시 → 7시~8시
    t = re.sub(N0 + when + one + TIL + when + one, pair, t)
    return re.sub(N0 + when + one, single, t)


def _dates(t):
    md = lambda mo, d: f"{_month(int(mo))} {sino(int(d))}일"
    wk = lambda w: f" {w}요일" if w else ""
    ok = lambda mo, d: 1 <= int(mo) <= 12 and 1 <= int(d) <= 31
    t = re.sub(N0 + rf"(20\d\d)\s*[-./]\s*(\d{{1,2}})\s*[-./]\s*(\d{{1,2}})(?!\d)\.?(?:{WEEK})?",
               lambda m: f"{sino(int(m[1]))} 년 {md(m[2], m[3])}{wk(m[4])}" if ok(m[2], m[3]) else m[0], t)
    t = re.sub(N0 + rf"(\d{{1,2}})[/.](\d{{1,2}}){WEEK}", lambda m: md(m[1], m[2]) + wk(m[3]) if ok(m[1], m[2]) else m[0], t)
    # 1/2·1/5는 분수일 수도 있다: 뒤에 날짜다운 말(에·부터·시각)이 있을 때만 날짜로 읽고, 아니면 그대로 둔다
    dated = rf"\s*(?:에(?!서)|부터|까지|{WHEN}|\d{{1,2}}\s*(?:시|:))"
    frac = lambda m: int(m[1]) < int(m[2]) <= 10 and not re.match(dated, m.string[m.end():])
    t = re.sub(N0 + r"(\d{1,2})/(\d{1,2})(?![\d/])", lambda m: md(m[1], m[2]) if ok(m[1], m[2]) and not frac(m) else m[0], t)
    t = re.sub(rf"(?<=일){WEEK}", lambda m: wk(m[1]), t)
    t = re.sub(N0 + rf"(\d{{1,2}}){TIL}(\d{{1,2}})\s*월", lambda m: f"{_month(int(m[1]))}에서 {_month(int(m[2]))}", t)
    t = re.sub(rf"(월\s*)(\d{{1,2}})(?:일)?{TIL}(\d{{1,2}})\s*일", lambda m: f"{m[1]}{sino(int(m[2]))}일에서 {sino(int(m[3]))}일", t)       # 12월 19~20일
    return re.sub(N0 + r"(\d{1,2})\s*월(?=\s*(\d)?)", lambda m: _month(int(m[1])) + (" " if m[2] and m.string[m.end():m.end() + 1].isdigit() else ""), t)


def _month(n):
    return {6: "유월", 10: "시월"}.get(n, sino(n) + "월")


def _codes(t, keep):
    def note(raw):
        """원래 숫자는 자리표로 빼 둔다. 글에 두면 뒤의 변환이 또 한글로 바꾼다."""
        if keep is None:
            return ""
        keep.append(f"(키패드로 누를 때는 {re.sub(r'[^0-9]', '', raw)})")
        return f"\x00{chr(0xE000 + len(keep) - 1)}"
    group = lambda raw: " ".join(digits(g) for g in re.split(r"\D+", raw) if g)
    t = re.sub(N0 + r"(01\d)(\d{3,4})(\d{4})(?!\d)", r"\1-\2-\3", t)
    t = re.sub(N0 + r"(?:0\d{1,2}[-. )]\s?\d{3,4}[-. ]\d{4}|1[568]\d\d-\d{4})(?![\d-])", lambda m: group(m[0]) + note(m[0]), t)
    t = re.sub(r"(번호|코드|[끝뒷앞]\s?자리)((?:는|은|가|이)?\s*:?\s*)(\d[\d-]{2,}\d)(?!\s*(?:자리|원|명|개))", lambda m: m[1] + m[2] + group(m[3]) + note(m[3]), t)
    t = re.sub(r"(차[^\d\n]{0,10})(\d{2,3})\s?([가-힣])\s?(\d{4})(?!\d|\s*(?:원|년|명|개))", lambda m: f"{m[1]}{sino(int(m[2]))} {m[3]} {digits(m[4])}", t)   # 차량 12가 3456
    return re.sub(N0 + r"(?:0\d{2,}|\d{9,})(?![\d.,:])(?!\s*원)", lambda m: digits(m[0]) + note(m[0]), t)


def _ban(m):
    """번: '1번을 누르다·2번 출구'는 이름(일 번), '3번 전화했다'는 횟수(세 번)"""
    n, before, after = int(m[1]), m.string[:m.start()], m.string[m.end():]
    name = n >= 10 or re.match(r"\s*(을|으로|이\s*맞|은|키|버튼|출구|방|룸|홀|창구|테이블|게이트|트랙|메뉴|버스|누르|눌러|선택)", after) or re.search(r"(메뉴|보기|버스|출구|테이블|안내)\s*$", before)
    return (sino(n) if name else native(n)) + " 번"


def read(text, keypad=False):
    """keypad=True면 전화번호·예약번호 뒤에 원래 숫자를 괄호로 남긴다(모델이 키패드로 누를 때 쓴다). 소리로 바로 읽힐 글에는 쓰지 않는다."""
    keep = [] if keypad else None
    t = _codes(text, keep)
    t = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", t)
    t = re.sub(r"((?:비율|점수|스코어)\D{0,3})(\d{1,3}):(\d{1,3})(?!\d)", lambda m: f"{m[1]}{sino(int(m[2]))} 대 {sino(int(m[3]))}", t)   # 시각 1:10과 구분
    t = _times(_dates(t))
    t = re.sub(N0 + r"([123])\s?\+\s?([123])(?!\d)", lambda m: " 플러스 ".join({"1": "원", "2": "투", "3": "쓰리"}[x] for x in m.groups()), t)
    t = re.sub(N0 + r"(\d{1,2})(?::|대)(\d)(?!\d)", lambda m: f"{sino(int(m[1]))} 대 {sino(int(m[2]))}" if m[0] != "1:1" and m[0] != "1대1" else "일대일", t)
    t = re.sub(r"(?<![A-Za-z])B(\d)\s*층", r"지하 \1층", t)
    t = re.sub(r"(?<![\d가-힣A-Za-z)])-(\d+(?:\.\d+)?)\s*(?=도|℃|°)", r"영하 \1", t)
    t = re.sub(r"₩\s?(\d+)(?!\d|\s*원)", r"\1원", t)
    t = re.sub(r"\$\s?(\d+(?:\.\d+)?)(?!\d)", r"\1달러", t)
    t = re.sub(r"(인원\s*:?\s*)(\d{1,2})(?=\s*(?:[,.)/]|$))", r"\1\2명", t)
    unit = "|".join(sorted(map(re.escape, UNITS), key=len, reverse=True))
    t = re.sub(rf"(?i)(?<=\d)\s*({unit})(?![A-Za-z0-9²])", lambda m: m[0] if m[1] in ("G", "M") else UNITS[m[1].lower()], t)   # 5G는 그램이 아니다
    t = re.sub(r"(?<=\d킬로)(을|은|으로|이(?=\s))", lambda m: {"을": "를", "은": "는", "으로": "로", "이": "가"}[m[1]], t)
    # 어림·범위
    people = r"분(?=이서|께서|이\s|\s*(?:예약|자리|식사|방문))"

    def span(m):
        a, b, u = int(m[1]), int(m[2]), m[3]
        near = b == a + 1 and b < 10
        tens = a % 10 == b % 10 == 0 and b == a + 10 and b < 100
        if re.fullmatch(COUNT, u) or re.match(people, m.string[m.start(3):]) and b < 10:
            return f"{ABOUT[a]} {u}" if near else f"{SINO[a // 10]}{SINO[b // 10]}십 {u}" if tens and a >= 20 else f"{count(a, u)}에서 {count(b, u)}"
        gap = "" if u in ("일", "박", "만", "천", "백") else " "
        if re.fullmatch(ABOUT_SINO, u) and (near or tens):
            return (SINO[a] + SINO[b] if near else f"{SINO[a // 10] if a > 10 else '일'}{SINO[b // 10]}십") + gap + u
        return f"{sino(a)}{gap}{u}에서 {sino(b)}{gap}{u}"
    t = re.sub(N0 + rf"([1-9]\d*){TIL}([1-9]\d*)\s*({COUNT}|{ABOUT_SINO}|층|세|원|도|평|인|회|킬로미터|킬로|미터|센티|리터)",
               lambda m: span(m) if int(m[1]) < int(m[2]) else m[0], t)
    t = re.sub(N0 + r"(\d+)-(\d+)(?![\d-])", lambda m: f"{sino(int(m[1]))} 다시 {sino(int(m[2]))}", t)                       # 주소 12-3번지
    # 낱개
    t = re.sub(N0 + r"(\d+)\s*시간(?:\s*30\s*분|\s*반(?![가-힣]))", lambda m: count(int(m[1]), "시간") + " 반", t)
    t = re.sub(N0 + r"([1-9])\s*" + people, lambda m: native(int(m[1])) + " 분", t)
    t = re.sub(N0 + r"(\d+)\s*번(?!째|지|호|길)", _ban, t)
    t = re.sub(N0 + rf"(\d+)\s*({COUNT})", lambda m: count(int(m[1]), m[2]), t)
    t = re.sub(N0 + r"(\d+)\.(\d+)\s*만", lambda m: str(int(m[1] + m[2].ljust(4, "0")[:4])) if len(m[2]) <= 4 else m[0], t)        # 1.5만 원
    t = re.sub(N0 + r"(\d+)\s*억\s*(?=(\d)?)", lambda m: sino(int(m[1])) + "억" + (" " if m[2] or m[0][-1] == " " else ""), t)
    t = re.sub(r"(?<![\dA-Za-z.,:/-])(\d+)\s*만\s*(?=(\d)?)", lambda m: ("만" if m[1] == "1" else sino(int(m[1])) + "만") + (" " if m[2] or m[0][-1] == " " else ""), t)
    t = re.sub(N0 + r"(\d)\s*천\s*(?=\d\s*백)", lambda m: ("" if m[1] == "1" else SINO[int(m[1])]) + "천", t)
    t = re.sub(r"(?<![\dA-Za-z.,:/-])(\d)\s*([천백])(?=\s|원|$|[가-힣])", lambda m: ("" if m[1] == "1" else SINO[int(m[1])]) + m[2], t)
    glue = ("일", "박", "인", "학년", "주일", "번지", *"여은는이가을를의에로와과")      # 띄우지 않는 말과 조사: 십구일, 이박, 삼학년, 십여

    def rest(m):
        return decimal(m[1]) + (m[2] or ("" if not m[3] or m[3] in glue else " ")) + m[3]
    t = re.sub(N0 + r"(\d+(?:\.\d+)?)(?![\dA-Za-z:/])(\s*)(박스|인분|학년|주일|번지|[가-힣]|)", rest, t)
    t = re.sub(r"([일박])(?=(?:영|일|이|삼|사|오|육|칠|팔|구|십)+일(?![가-힣]))", r"\1 ", t)                         # 이박삼일 → 이박 삼일
    t = re.sub(r"(?<=[만천백십일이삼사오육칠팔구])원(?![가-힣]{2})", " 원", t)
    return re.sub("\x00(.)", lambda m: keep[ord(m[1]) - 0xE000], t)
