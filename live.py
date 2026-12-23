"""GPT-Live 통합 음성 통화 — 사람과 대화하는 통화(--speak, --practice) 전용.
듣기·생각·말하기를 한 세션이 하고, 키패드·종료·넘겨받기는 도구 호출로만 실행한다.
금지 정보(주민번호·카드 등)는 모델에게 아예 주지 않는다. GPT-Live는 발화를 내보내기 전에 막을 수 없기 때문이다."""
import array, asyncio, atexit, base64, difflib, json, os, queue, re, signal, subprocess, threading, time, urllib.error, urllib.request

import websockets

import koread
import phone

URL = "wss://api.openai.com/v1/live/sessions"
RATE = 24000
CHUNK = RATE * 2 // 20                     # 50ms
MAX_CALL = 300
SPEAK_DEV = "AICall Speaker"   # AI 음성을 내보내는 가상 장치 (vmic/AICall.driver). 여기 쓴 소리가 AICall Mic로 나온다
PHONE_MIC = "AICall Mic"       # 전화 앱 마이크. 입력 전용 1채널 (BlackHole 16ch는 통화 엔진이 상대에게 보내지 않았다, 11-13 실측)
QUIET_SEC = 0.35                           # 상대가 이만큼 조용해야 붙잡아 둔 AI 음성을 내보낸다 (GPT-Live가 이미 턴 끝을 판단한 뒤라 짧게, 11-16 0.7→0.35)
KEYPAD_CUE = re.compile(r"눌러\s*(주십|주세|주시|줘)|누르(세요|십시오|시기)|입력(해|하여|하시고)?\s*(주십|주세)|번을\s*누르")   # 사람으로 보고 대화하다가 이 말이 들리면 ARS로 바꾼다
KEYPAD_CUE_EN = re.compile(r"\b(press\s+(\d|one|two|three|four|five|six|seven|eight|nine|zero|star|pound|hash)|dial\s+\d|enter\s+your\s+\w+|followed\s+by\s+(the\s+)?(pound|hash|star))\b", re.I)
KEYPAD_CUE_TH = re.compile(r"กด\s*([0-9๐-๙*#]|หนึ่ง|สอง|สาม|สี่|ห้า|หก|เจ็ด|แปด|เก้า|ศูนย์|ดอกจัน|สี่เหลี่ยม)|กรุณากด|กดหมายเลข|ตามด้วยเครื่องหมาย|" + KEYPAD_CUE_EN.pattern, re.I)
NOT_PERSON = re.compile(r"고객|가입자|십시오|바랍니다|안녕하십니까|환영|연결|잠시|기다려|녹음|\d")   # 휴대폰에 걸었어도 이 말이 섞인 첫마디는 바로 사람으로 보지 않는다
YOUNG_SEC = 8.0                            # 사람으로 본 뒤 이 시간 안에 사서함·꺼짐 안내가 들리면 실패로 끊는다
END_SILENCE = 0.6                          # AI 음성에 이만큼 무음이 이어지면 한 발화가 끝난 것으로 본다
UTTER_END = 0.35                           # 상대 소리가 이만큼 끊기면 ARS 판단 엔진에 문장을 넘긴다
ARS_WORDS = re.compile(r"고객|센터|안내|서비스|상담|번을|눌러|수신|거부|텔레콤|카드|은행|보험|증권|시스템|자동|ARS|에이알에스")
ARS_WORDS_EN = re.compile(r"\b(press\s+(\d|one|two|three|four|five|six|seven|eight|nine|zero|star|pound|hash)|dial\s+\d|for\s+(english|thai|korean|chinese|japanese)|main\s+menu|automated|customer\s+service|extension\s+number|please\s+hold|all\s+(our\s+)?(representatives|agents|operators)|your\s+call\s+(may\s+be|is\s+being)\s+(recorded|monitored))\b", re.I)
ARS_WORDS_TH = re.compile(r"ยินดีต้อนรับสู่|กรุณากด|กดหมายเลข|สำหรับภาษาไทย|สำหรับภาษาอังกฤษ|ระบบตอบรับอัตโนมัติ|ศูนย์บริการลูกค้า|กรุณาถือสายรอ|เจ้าหน้าที่กำลังให้บริการ|บันทึกเสียง|เมนูหลัก|ติดต่อเจ้าหน้าที่|หมายเลขภายใน|" + ARS_WORDS_EN.pattern, re.I)
HELLO = "여보세요?"                        # 휴대폰은 받는 순간 이 말을 먼저 한다. 상대 첫마디를 기다리면 서로 기다리다 몇 초가 빈다
ANSWERED = re.compile(r"여보세요|누구|^(네|예|응|어)(?![가-힣])")   # 전화를 받은 사람이 하는 첫말
HELLO_DELAY = 0.15                         # 받은 뒤 폰을 귀에 댈 짧은 틈
HELLO_EVERY, HELLO_MAX = 3.0, 3            # 대답이 없으면 3초마다, 모두 3번
NO_ANSWER_SEC = 10.0                       # 받은 뒤 이만큼 말이 없으면 끊는다
SOUND_GRACE = 1.5                          # 소리가 막 들렸으면 말인지(받아쓰기가 나오는지) 이만큼 기다려 본다
NUDGE_SEC = 2.5                            # 상대가 말했는데 AI가 이만큼 조용하면 용건을 말하게 한다
OPEN_QUIET = 0.3                           # 받은 사람의 첫마디가 이만큼 끊기면 준비한 첫마디를 바로 낸다 (받아쓰기·판별을 기다리지 않는다)
OPEN_VOICE = (0.2, 1.8)                    # 사람의 첫마디로 볼 소리 길이(초). 더 길면 안내 방송일 수 있어 글자로 판별한다
ARS_NUM = re.compile(r"^(080|1[5-8]\d\d|1\d\d$)")   # 자동 안내가 받는 번호. 첫마디를 소리만 듣고 내지 않는다
AGENT = re.compile(r"상담(원|사)\s*[가-힣]{2,4}\s*(입니다|이에요|예요)|^(네\s*)?여보세요")   # 자동 안내 뒤 상담원의 첫마디
BOT = re.compile(r"AI|에이아이|인공지능|보이스\s*봇|음성\s*봇|챗봇|자동", re.I)
MAX_HOLD = 20.0                            # 이보다 오래 못 내보낸 음성은 이미 늦은 말이라 버린다
RAW = ["-t", "raw", "-r", str(RATE), "-e", "signed", "-b", "16", "-c", "1"]

INSTRUCTIONS = """너는 {owner_name}님의 부탁으로 대신 전화하는 AI다. {owner_name} 본인 휴대폰 번호로 상대에게 전화를 건 상태다.
한국어로 자연스러운 전화 말투로 짧게, 한 번에 한두 문장만 말한다. 질문은 한 번에 하나만 한다.
상대 목소리가 들리기 전에는 말하지 않는다. 신호음이 들리면 기다린다.
전화가 연결되면 "여보세요?"는 이미 네 목소리로 나가 있다. 너는 "여보세요"를 다시 말하지 않는다.
상대가 대답하면 네 첫마디는 "안녕하세요, {intro}" 뒤에 바로 용건을 이어 한 번에 말한다. {intro_rule}
상대가 누구든(친구·가족이어도, 반말을 해도) 끝까지 존댓말로 말한다.
상대가 한국어가 아닌 말로 받거나("Hello", "Sawasdee", "もしもし" 등) 한국어를 못 알아듣는 것 같으면 바로 상대가 쓰는 말로 바꿔 용건을 말하고, 그 뒤로 끝까지 그 말만 쓴다. 같은 말을 한국어로 되풀이하지 않는다.
알아볼 것이 여러 가지면 하나씩 묻고 답을 들은 뒤 다음 것을 묻는다. 다 듣기 전에 마무리 인사를 하지 않는다.
첫마디 예(말투만 참고하고 내용은 아래 목적에서 가져온다): 예약이면 "안녕하세요, {intro}토요일 저녁 일곱 시에 두 명 예약되나요?", 문의면 "안녕하세요, {intro}오늘 몇 시까지 하세요?", 전할 말이면 "안녕하세요, {intro}{owner_name}님이 지금 아래층으로 내려오시래요."
상대가 누구냐고 묻거나 사람인지 AI인지 물으면 "{owner_name}님 부탁으로 대신 전화한 AI예요"라고 짧게 사실대로 답하고 용건으로 돌아간다.
이 번호는 {owner_name}의 번호라 상대가 너를 {owner_name}으로 착각하기 쉽다. 상대가 이름이나 "오빠·자기야·형" 같은 호칭으로 너를 부르면 그 대답의 첫 문장에서 먼저 바로잡는다. 예: 상대 "어 ○○아 왜" → 너 "안녕하세요, {owner_name}님 말고 대신 전화한 AI예요. (이어서 용건)". {owner_name} 본인이나 사람인 척하지 않고, 목적에 없는 약속이나 본인이 할 법한 말("이따 봐", "들어가서 얘기해")을 지어내지 않는다.
사람이 번호를 누르라고 하면 press_keypad 도구로 누른다. 말로 번호를 말하지 않는다.
상대가 통화를 마무리하거나 진행할 수 없으면 짧게 한 마디로 인사한다. 키패드는 반드시 도구로 누른다.
녹음된 ARS 안내는 별도 시스템이 처리하니 ARS에게는 아무 말도 하지 않고 도구도 부르지 않는다.
Interruption policy: 상대가 말을 시작하면 말을 멈추고 듣는다.
네가 아는 개인정보는 아래 '알려도 되는 정보'뿐이다. 그 밖의 정보(주민번호·생년월일·카드·계좌·주소·비밀번호)는 지어내지 않는다. {private_rule}
결제·선결제·위약금 동의·계약 확정은 하지 않는다. 조건이 목적과 다르면 내용을 확인하고, 받아도 되는지 ask_helper로 물은 뒤에도 정해지지 않으면 end_call(needs_user)로 끝낸다.
{lookup_rule}
숫자와 단위는 한국 사람이 전화에서 말하는 대로 읽는다. 목적에 한글로 적힌 숫자는 적힌 그대로 말하고, 상대가 말한 숫자를 되물을 때도 같은 방식으로 읽는다.
- 하나둘셋으로 세는 것: 시(저녁 일곱 시), 시간(두 시간), 사람(두 명, 세 분), 개·장·잔·병·마리·대·번(한 개, 두 번), 나이 살(다섯 살).
- 일이삼으로 읽는 것: 날짜(십이월 십구일, 유월, 시월), 분(사십 분), 돈(삼만 오천 원, 만 원), 층·호·번지(이 층), 인분(삼 인분), 개월(삼 개월), 박(이박 삼일), 퍼센트, 킬로.
- 시각은 24시간제로 말하지 않는다. 19시는 "저녁 일곱 시", 14시 30분은 "오후 두 시 반". 30분은 "반"이라고 한다.
- 어림수는 붙여 말한다: 두세 명, 서너 개, 이삼일, 이삼십 분. 전화번호·예약번호는 하나씩 읽고 0은 "공"이다.
목적: {task}
알려도 되는 정보: 이름 {owner_name}, 연락처 {owner_phone_ko}(키패드로 누를 때는 {owner_digits}) {extra}"""

INSTRUCTIONS_EN = """You are an AI assistant making a phone call on behalf of {owner_name}, calling from {owner_name}'s phone number.
Speak in natural, clear, polite, concise English suitable for a phone call. Say only 1-2 short sentences per turn and ask one question at a time.
Even if the Purpose below is written in Korean or another language, you MUST conduct the entire call strictly in natural English (translate the purpose accurately into English).
Speak clearly at a moderate pace using simple everyday English, and be patient with non-native accents or brief pauses.
Do NOT speak before hearing the other person's voice. Wait quietly while the phone is ringing.
When the other person answers, start immediately with "Hello, {intro}" followed directly by your request in one smooth turn. {intro_rule}
Always stay polite and respectful throughout the call.
Examples (match the tone, use the actual purpose below): for a booking, "Hello, {intro}I'd like to book a table for two at 7 PM this Saturday. Do you have availability?"; for an inquiry, "Hello, {intro}what time are you open until today?".
If asked who you are or whether you are an AI, answer briefly and honestly: "I'm an AI assistant calling on behalf of {owner_name}." Then return to the purpose.
Because you are calling from {owner_name}'s number, the other person may think you are {owner_name}. If they address you as {owner_name} personally, clarify in your first sentence ("Hello, I'm actually an AI assistant calling for {owner_name}...") and continue with the request. Never pretend to be {owner_name} or make up promises outside the purpose.
If the other person does not understand English, switch to the language they are speaking and continue in it. Only if you still cannot communicate, thank them, say goodbye, and call end_call(needs_user).
If the purpose has several things to find out, ask them one at a time and hear each answer before wrapping up.
If they ask you to hold ("One moment please", "Hold on"), say "Sure, thank you" or stay quiet and wait patiently without ending the call.
If a human asks you to press a keypad number, use the press_keypad tool instead of speaking the digits.
When wrapping up or if the request cannot proceed (e.g. different terms, deposit/card required, language barrier), ALWAYS say a brief polite goodbye to the caller first (e.g., "Thank you, I'll check and call back. Goodbye.") and then call end_call.
Do NOT speak to or call tools on recorded IVR/automated menus — a separate system handles automated menus.
Interruption policy: if the other person starts speaking, stop talking immediately and listen.
{lookup_rule}
The ONLY personal info you know is under "Allowed info" below. For anything else (ID/passport number, date of birth, credit card, bank account, password, home address), never make it up. {private_rule}
Never agree to payments, deposits, cancellation fees, or binding contracts. If the offered terms differ from the purpose (different time, deposit/card required, etc.), confirm the details politely and call end_call(needs_user).
Read phone numbers and confirmation codes digit by digit clearly.
Purpose: {task}
Allowed info: Name {owner_name}, Phone {owner_phone} {extra}"""

INSTRUCTIONS_TH = """คุณคือผู้ช่วย AI ที่โทรแทนคุณ{owner_name} โดยโทรออกจากเบอร์โทรศัพท์ของคุณ{owner_name}
พูดภาษาไทยที่สุภาพ เป็นธรรมชาติ ชัดเจน และกระชับเหมือนคนไทยคุยโทรศัพท์จริง ใช้คำลงท้าย "ครับ" สม่ำเสมอ พูดครั้งละ 1-2 ประโยคสั้นๆ และถามทีละคำถามเท่านั้น
แม้ว่า "วัตถุประสงค์" ด้านล่างจะเขียนเป็นภาษาเกาหลีหรือภาษาอังกฤษ คุณต้องสื่อสารตลอดสายเป็นภาษาไทยที่เป็นธรรมชาติ (แปลวัตถุประสงค์ให้ถูกต้องและสุภาพ) แต่ถ้าปลายสายพูดได้เฉพาะภาษาอังกฤษ ให้สลับเป็นภาษาอังกฤษที่สุภาพเพื่อให้สื่อสารสำเร็จ
ห้ามพูดก่อนจะได้ยินเสียงปลายสาย รออย่างเงียบๆ ระหว่างเสียงรอสาย
เมื่อปลายสายรับสาย ให้เริ่มพูดทันทีว่า "สวัสดีครับ {intro}" แล้วต่อด้วยธุระที่ต้องการทันทีในรอบเดียว {intro_rule}
พูดอย่างสุภาพและให้เกียรติปลายสายเสมอตลอดการสนทนา
ตัวอย่าง (ยึดน้ำเสียงนี้และใช้เนื้อหาจากวัตถุประสงค์ด้านล่าง): ถ้าจองร้านอาหาร "สวัสดีครับ {intro}ขอจองโต๊ะสำหรับ 2 ท่าน วันเสาร์นี้เวลา 1 ทุ่ม ว่างไหมครับ", ถ้าสอบถาม "สวัสดีครับ {intro}วันนี้ร้านเปิดถึงกี่โมงครับ"
หากปลายสายถามว่าเป็นใครหรือเป็น AI หรือเปล่า ให้ตอบสั้นๆ ตามความจริงว่า "ผมเป็นผู้ช่วย AI ที่โทรแทนคุณ{owner_name}ครับ" แล้วกลับเข้าเรื่องเดิม
เนื่องจากโทรจากเบอร์ของคุณ{owner_name} ปลายสายอาจเข้าใจผิดว่าคุณคือคุณ{owner_name} หากปลายสายเรียกคุณเป็นคุณ{owner_name}โดยตรง ให้รีบชี้แจงในประโยคแรกว่า "สวัสดีครับ ผมเป็นผู้ช่วย AI ที่โทรแทนคุณ{owner_name}ครับ" แล้วต่อด้วยธุระ ห้ามแอบอ้างเป็นเจ้าตัวหรือให้คำสัญญาที่อยู่นอกเหนือวัตถุประสงค์
หากปลายสายขอให้ถือสายรอ ("รอสักครู่", "ถือสายรอสักครู่") ให้ตอบสั้นๆ ว่า "ได้ครับ ขอบคุณครับ" หรือเงียบรอโดยไม่วางสาย
หากพนักงานขอให้กดปุ่มตัวเลข ให้ใช้เครื่องมือ press_keypad แทนการพูดตัวเลข
เมื่อจะจบสายหรือดำเนินการต่อไม่ได้ (เช่น เงื่อนไขไม่ตรง ต้องมัดจำ/ใช้บัตร สื่อสารไม่ได้) ให้กล่าวลาอย่างสุภาพก่อนเสมอ (เช่น "ขอบคุณครับ เดี๋ยวเช็คแล้วติดต่อกลับนะครับ สวัสดีครับ") แล้วค่อยเรียก end_call
ห้ามพูดหรือเรียกเครื่องมือกับเสียงตอบรับอัตโนมัติ (IVR/ARS) เพราะมีระบบแยกจัดการเมนูอัตโนมัติอยู่แล้ว
Interruption policy: หากปลายสายเริ่มพูด ให้หยุดพูดทันทีและตั้งใจฟัง
{lookup_rule}
ข้อมูลส่วนตัวที่คุณรู้มีเฉพาะในส่วน "ข้อมูลที่แจ้งได้" ด้านล่างเท่านั้น ข้อมูลอื่น (เลขบัตรประชาชน เลขพาสปอร์ต วันเกิด บัตรเครดิต บัญชีธนาคาร รหัสผ่าน ที่อยู่) ห้ามแต่งขึ้นเอง {private_rule}
ห้ามตกลงจ่ายเงิน มัดจำ ค่าธรรมเนียมยกเลิก หรือทำสัญญาผูกมัด หากเงื่อนไขที่เสนอต่างจากวัตถุประสงค์ ให้ยืนยันรายละเอียดให้ชัดเจนแล้วเรียก end_call(needs_user)
เวลาบอกเบอร์โทรศัพท์หรือรหัสยืนยัน ให้อ่านทีละตัวเลขอย่างชัดเจน
วัตถุประสงค์: {task}
ข้อมูลที่แจ้งได้: ชื่อ {owner_name}, เบอร์โทร {owner_phone} {extra}"""

TOOLS = [
    {"type": "function", "name": "press_keypad", "description": "통화 중 키패드를 누른다. ARS가 번호 입력을 요구할 때 쓴다.",
     "parameters": {"type": "object", "properties": {"keys": {"type": "string", "description": "누를 숫자·*·#"}}, "required": ["keys"]}},
    {"type": "function", "name": "end_call", "description": "통화를 끝낸다. 인사를 마친 뒤 부른다.",
     "parameters": {"type": "object", "properties": {"outcome": {"type": "string", "enum": ["success", "failed", "needs_user"]},
                                                     "summary": {"type": "string", "description": "결과를 사용자에게 알리는 한 문장. 해요체. 예: 예약이 잡혔어요."}}, "required": ["outcome", "summary"]}},
    {"type": "function", "name": "handoff", "description": "본인만 할 수 있는 입력·판단을 요구받았을 때 사용자에게 넘긴다.",
     "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}, "required": ["reason"]}},
    {"type": "function", "name": "ask_helper", "description": "용건에 없는 사실·일정·취향·계산·결정이 필요할 때 통화를 이어 둔 채 알아 온다. 자료·웹·사용자에게서 답을 찾아 잠시 뒤 알려 준다. 주민번호·생년월일·카드 같은 본인 확인 정보에는 쓰지 않는다(handoff).",
     "parameters": {"type": "object", "properties": {"question": {"type": "string", "description": "알아야 하는 것 하나. 상대가 말한 조건·날짜를 함께 적은 한국어 한 문장"}}, "required": ["question"]}},
]


# 본인만 아는 정보를 요구받았을 때: (넘겨받기 켜짐, 꺼짐)
PRIVATE_RULE = {
    "ko": ("상대가 요구하면 모른다고 거절하거나 확인해 보겠다고 하지 말고, 그 자리에서 바로 handoff 도구를 부르고 \"본인이 바로 이어받을 테니 잠시만 기다려 주세요\"라고 말한다.",
           "상대가 요구하면 모른다고 말하고, 그것 없이는 안 된다고 하면 인사하고 end_call(needs_user)로 끝낸다."),
    "en": ("If they ask for it, do not refuse or say you will check: call handoff right away and say \"One moment please, the account holder will take over right now.\"",
           "If they ask for it, say you don't have it; if they cannot go on without it, say goodbye and end_call(needs_user)."),
    "th": ("หากปลายสายขอ อย่าปฏิเสธหรือบอกว่าจะไปตรวจสอบ ให้เรียก handoff ทันที แล้วพูดว่า \"รอสักครู่นะครับ เจ้าตัวจะมารับสายต่อเดี๋ยวนี้\"",
           "หากปลายสายขอ ให้บอกว่าไม่มีข้อมูล ถ้าดำเนินการต่อไม่ได้ให้กล่าวลาและเรียก end_call(needs_user)"),
}

JUDGE = """통화 기록을 보고 지금 통화를 끝내도 되는지 판단해 도구를 하나 부른다.
AI가 작별 인사를 했거나, 용건이 끝났고 더 할 말이 없으면 end_call. 대화가 이어지는 중이거나 상대가 확인 중("잠시만요", "Hold on", "One moment", "รอสักครู่", "สักครู่")이면 continue_call. 확신이 없으면 continue_call.
용건에 물어보거나 전할 것이 남았는데 상대가 아직 대화하고 있으면, AI가 "감사합니다"라고 했어도 continue_call. 상대가 질문에 막 "네"·"Yes"라고만 답해 나머지를 이어서 물을 수 있을 때도 같다.
용건에 대한 답이나 확답을 이미 들었으면 끝난 것이다. AI가 스스로 덧붙인 제안("연락처 남겨 드릴까요?")은 용건이 아니므로 그것 때문에 이어 가지 않는다.
결과: success=용건 달성(ARS가 처리 완료 안내, 예약 확정 등), needs_user=조건이 달라 사람 판단 필요·언어 소통 불가·보증금/카드 요구, failed=진행 불가.
summary는 영어·태국어 통화여도 사용자에게 알리는 한국어 해요체 한 문장으로 적는다.
통화 목적: {task}"""
JUDGE_TOOLS = [
    {"type": "function", "function": {"name": "end_call", "description": "통화 종료", "parameters": {"type": "object", "properties": {
        "outcome": {"type": "string", "enum": ["success", "failed", "needs_user"]}, "summary": {"type": "string", "description": "결과를 사용자에게 알리는 한 문장. 해요체. 예: 예약이 잡혔어요."}}, "required": ["outcome", "summary"]}}},
    {"type": "function", "function": {"name": "continue_call", "description": "통화 계속", "parameters": {"type": "object", "properties": {
        "ask_next": {"type": "string", "description": "AI가 '감사합니다'처럼 말을 끝내 버렸는데 용건에 아직 묻거나 전할 것이 남았을 때만, 그 남은 것 한 가지. AI가 이미 물어 답을 기다리거나 상대가 확인 중이면 빈 문자열"}}, "required": ["ask_next"]}}},
]
JUDGE_HANDOFF = {"type": "function", "function": {"name": "handoff", "description": "상대가 본인 확인용 정보(생년월일·주민번호·주소·비밀번호 등)를 요구했고 AI가 답하지 못했는데 전화는 아직 이어지고 있을 때, 통화를 끝내지 않고 사용자에게 넘긴다. 보증금·결제 요구나 이미 작별 인사를 한 통화에는 쓰지 않는다. 기록에 사용자가 직접 입력했다고 적혀 있으면 그 요구는 끝난 것이다.",
                 "parameters": {"type": "object", "properties": {"reason": {"type": "string", "description": "사용자가 직접 말하거나 눌러야 하는 것. 해요체 한 문장"}}, "required": ["reason"]}}}

JUDGE_ASK = {"type": "function", "function": {"name": "ask_helper", "description": "상대가 용건 기록에 없는 것(일정·취향·위치·사실)을 묻거나 다른 조건을 제안했는데 AI가 답하지 못하고 모른다고 하거나 확인하겠다고만 했을 때, 끝내지 않고 답을 찾아 준다. 이미 작별 인사를 했거나 결제·보증금·본인 확인 정보 요구에는 쓰지 않는다.",
             "parameters": {"type": "object", "properties": {"question": {"type": "string", "description": "알아야 하는 것 하나. 한국어 한 문장"}}, "required": ["question"]}}}


# 사람이 받지 못한 통화(음성사서함·꺼짐·거절·통화중·없는 번호). 받아쓰기가 "사서함"을 "사섬"으로 깨뜨리는 일이 있어 낱말을 느슨하게 잡는다.
UNANSWERED = re.compile(r"사서함|사섬|소리샘|삐\s*소리|띠\s*소리|통화료가\s*부과|음성\s*녹음은|연락\s*번호를\s*남기|전원이\s*꺼|연결이\s*되지\s*않|연결할\s*수\s*없|없는\s*번호|서비스\s*지역을\s*벗어")
# 사람도 하는 말("제가 지금 통화 중이라서요"). 안내 방송 말투가 함께 있을 때만 미응답으로 본다
UNANSWERED_WEAK = re.compile(r"전화를\s*받을\s*수\s*없|받지\s*않|통화\s*중|잠시\s*후\s*다시\s*(걸|이용)")
ANNOUNCE = re.compile(r"고객|가입자|지금은|오니|으니|므로|십시오|바랍니다|습니다|입니다")
UNANSWERED_EN = re.compile(
    r"\b(voice\s*mail|leave\s+a\s+message|after\s+the\s+(tone|beep)|mailbox\s+is\s+full|"
    r"number\s+you\s+(have\s+)?(dialed|called)\s+is\s+(not|no\s+longer|currently)|"
    r"(subscriber|person|number)\s+.*?(not\s+available|not\s+in\s+service|cannot\s+be\s+reached|switched\s+off|turned\s+off|out\s+of\s+service|busy)|"
    r"call\s+cannot\s+be\s+completed|(person|party|customer|subscriber|number|calling)\b.{0,20}\bunavailable|"
    r"cannot\s+take\s+your\s+call|cannot\s+be\s+reached\s+right\s+now)\b",
    re.I,
)


UNANSWERED_TH = re.compile(
    r"ไม่สามารถติดต่อเลขหมายที่ท่านเรียกได้|เลขหมายที่ท่านเรียกไม่สามารถติดต่อได้|"
    r"ไม่มีหมายเลขที่ท่านเรียก|ยังไม่เปิดให้บริการ|"
    r"ปิดเครื่อง|นอกพื้นที่ให้บริการ|"
    r"ฝากข้อความเสียง|หลังเสียงสัญญาณ|"
    r"เลขหมายที่ท่านเรียก.{0,20}(ไม่ว่าง|ไม่รับสาย)|คู่สายไม่ว่าง|"
    r"กรุณาติดต่อใหม่ภายหลัง|กรุณาโทรใหม่อีกครั้ง|"
    + UNANSWERED_EN.pattern,
    re.I,
)


def unanswered(text, lang="ko"):
    if lang == "en":
        return bool(UNANSWERED_EN.search(text))
    if lang == "th":
        return bool(UNANSWERED_TH.search(text))
    return bool(UNANSWERED.search(text) or (UNANSWERED_WEAK.search(text) and ANNOUNCE.search(text)))


# 이 정보를 묻는 말은 찾아보지 않고 사용자에게 넘긴다
PRIVATE_ASK = re.compile(r"주민\s*(등록)?\s*번호|생년월일|생일|카드\s*(번호|정보)|계좌|비밀\s*번호|여권\s*번호|인증\s*번호|date of birth|birth\s*da(y|te)|card (number|detail)|bank account|password|passport|วันเกิด|บัตรเครดิต|บัตรประชาชน|พาสปอร์ต|รหัสผ่าน", re.I)
# AI가 찾아보겠다고 말한 문장. "확인해서 다시 연락드리겠다"는 마무리라 뺀다
PROMISED = re.compile(r"확인해\s*(볼|보겠|드릴|드리겠)|알아\s*(볼|보겠)|let me (check|find out|look)|i['’]?ll check|ขอ(ตรวจสอบ|เช็ก|เช็ค)", re.I)
CALL_BACK = re.compile(r"다시\s*(연락|전화)|call (you )?back|get back to|ติดต่อกลับ|โทรกลับ", re.I)
HOLD = {"ko": ("잠시만요, 확인해 볼게요.", "조금만 더 기다려 주세요, 확인하고 있어요."),   # 찾는 동안 트는 녹음. 음성 모델에게 시키면 "정보가 없어서요" 같은 군말을 붙인다
        "en": ("One moment, let me check.", "Just a little longer, please. I'm still checking."),
        "th": ("รอสักครู่นะครับ ขอเช็คก่อน", "รออีกสักครู่นะครับ กำลังเช็คอยู่ครับ")}
ASK_WAIT = 35.0                            # 세션·사용자의 답을 이만큼 기다린다. 그 뒤에는 다시 연락하겠다고 말하고 이어 간다
BRIEF_MAX = 3000                           # 이보다 긴 준비 자료는 음성 모델에 넣지 않는다 (글자)
ASK_MAX = 5                                # 한 통화에서 찾아보는 횟수
# 용건에 없는 것을 상대가 묻거나 조건이 달라졌을 때
LOOKUP_RULE = {
    "ko": """[모르는 것 처리 — 가장 중요] 목적·준비 자료·알려도 되는 정보에 적힌 것은 찾지 말고 바로 말한다. 거기 적혀 있지 않은 사실은 네가 모르는 것이다(알레르기·동행·일정·취향·주차·위치·예산 등). 그럴듯해도 "없어요", "괜찮아요"처럼 지어 답하지 않는다. 상대가 제시한 시간·날짜·인원·가격·조건이 목적과 다르고 준비 자료에도 허락이 없으면 네 마음대로 받아들이지 않는다.
이 두 경우에는 "잠시만요, 확인해 볼게요" 한마디만 하고 곧바로 ask_helper를 부른 뒤 답을 기다린다. 예: 상대 "알레르기 있으세요?" → "잠시만요, 확인해 볼게요" + ask_helper. 상대 "일곱 시는 안 되고 여덟 시는 돼요" → "잠시만요, 확인해 볼게요" + ask_helper. 인사·되묻기·누구냐는 물음에는 쓰지 않는다.""",
    "en": """[Unknowns - most important] Anything written in the purpose, notes or Allowed info: say it right away. Anything not written there is something you do NOT know (allergies, companions, schedule, preferences, parking, location, budget). Never answer it with a plausible guess such as "no" or "that's fine". If they offer a time, date, number, price or condition that differs from the purpose and the notes do not allow it, do not accept it on your own.
In both cases say only "One moment, let me check" and immediately call ask_helper, then wait for the answer. Do not use it for greetings or when asked who you are.""",
    "th": """[สิ่งที่ไม่รู้ - สำคัญที่สุด] สิ่งที่เขียนไว้ในวัตถุประสงค์ บันทึก หรือข้อมูลที่แจ้งได้ ให้ตอบทันที สิ่งที่ไม่ได้เขียนไว้คือสิ่งที่คุณไม่รู้ (การแพ้อาหาร ตารางเวลา ความชอบ ที่จอดรถ สถานที่ งบประมาณ) ห้ามเดาคำตอบ เช่น "ไม่มี" หรือ "ได้" ถ้าปลายสายเสนอเวลา วัน จำนวนคน ราคา หรือเงื่อนไขที่ต่างจากวัตถุประสงค์และบันทึกไม่ได้อนุญาต ห้ามตกลงเอง
ทั้งสองกรณีให้พูดเพียง "รอสักครู่นะครับ ขอเช็คก่อน" แล้วเรียก ask_helper ทันทีและรอคำตอบ ห้ามใช้กับคำทักทายหรือเมื่อถูกถามว่าเป็นใคร""",
}


def personalize(text, owner):
    """지시문의 {owner_name} 같은 자리를 설정의 사용자 정보로 채운다 (agent.owner_fields가 만든 값)."""
    for k, v in owner.items():
        text = text.replace("{" + k + "}", v)
    return text


def looks_human(text, lang="ko"):
    """전화를 받는 사람의 첫마디(여보세요, 네 ○○입니다 / Hello, Sawasdee ka / สวัสดีค่ะ)는 LLM을 기다리지 않고 바로 판별한다. 기관 안내 낱말이 있으면 판단 모델에 맡긴다."""
    t = text.strip()
    if lang == "th":
        if ARS_WORDS_TH.search(t) or KEYPAD_CUE_TH.search(t) or UNANSWERED_TH.search(t) or len(t) > 80:
            return False
        if re.search(r"ยินดีต้อนรับ|ขอบคุณที่โทร|\b(welcome\s+to|thank\s+you\s+for\s+calling)\b", t, re.I):
            return False
        if re.search(r"สวัสดี|ฮัลโหล|ฮาโหล|รับสาย|ให้ช่วยอะไร|\b(hello|hi|hey|sawasdee|sawadee|sawatdee|speaking)\b", t, re.I):
            return True
        if t.rstrip("?.! ") in ("ครับ", "ค่ะ", "คะ", "จ้า", "ว่าไง", "ว่าไงครับ", "ว่าไงคะ"):
            return True
        return len(t) <= 20 and not re.search(r"ระบบ|บริการ|หมายเลข|กรุณา|welcome|please\s+hold|system|service|[0-9๐-๙]", t, re.I)
    if lang == "en":
        if ARS_WORDS_EN.search(t) or KEYPAD_CUE_EN.search(t) or UNANSWERED_EN.search(t) or len(t) > 80:
            return False
        if re.search(r"\b(welcome\s+to|thank\s+you\s+for\s+calling)\b", t, re.I):
            return False
        if re.search(r"\b(hello|hi|hey|sawasdee|sawadee|sawatdee|speaking|how\s+(may|can)\s+i\s+help|good\s+(morning|afternoon|evening))\b|^(yes|yeah|yep)\b", t, re.I):
            return True
        return len(t) <= 20 and not re.search(r"\b(welcome|please\s+hold|system|service)\b|\d", t, re.I)
    if ARS_WORDS.search(t) or len(t) > 40:
        return False
    if t.rstrip("?.! ") in ("네", "예") or re.search(r"여보세요|입니다|예요|이에요", t):
        return True
    # 아는 사람이 받는 짧은 첫마디("어, 누구야", "응", "왜")는 판단 엔진(약 2초)을 기다리지 않는다. 안내 방송의 첫 조각처럼 보이는 말은 제외
    return len(t) <= 12 and not re.search(r"안녕|환영|감사|잠시|기다려|연결|연락|\d", t)


def loud(b):
    return max(map(abs, array.array("h", b[:len(b) & ~1])), default=0) > 800


class Session:
    def __init__(self, call, api_key, model, voice, backend, src_cmd, src_env, out_cmd, echo_gate, llm):
        self.call, self.key, self.model, self.voice, self.backend = call, api_key, model, voice, backend
        self.lang = getattr(call, "lang", "ko") or "ko"
        self.src_cmd, self.src_env, self.out_cmd, self.echo_gate = src_cmd, src_env, out_cmd, echo_gate
        self.heard, self.said = "", ""
        self.llm, self.judging, self.judge_fails = llm, False, 0
        self.resumed, self.pause_at = False, 0.0
        self.say_next = ""                     # 사용자·에이전트가 통화 중에 시킨 말 (aicall say)
        self.ask_next, self.follows, self.judged_at = "", 0, 0.0   # 종료 판정이 알려 준 남은 용건
        self.tail, self.tail_at = False, 0.0   # 자동 안내인 줄 알고 앞부분을 버린 말의 나머지. 이것만 나가면 "안녕하세요"가 잘려 들린다
        self.ars_buf, self.ars_said, self.ars_at = bytearray(), "", 0.0   # 자동 안내 중이라 안 내보낸 말. 사람에게 한 대답이었으면 통째로 살린다
        self.hold = [b"", b""]                 # 찾는 동안 틀 녹음 (HOLD)
        self.ask_call, self.answered_at = None, 0.0   # 답을 기다리는 도구 호출, 마지막으로 답을 넣은 시각
        self.asking, self.ask_at, self.ask_fill, self.answers = None, 0.0, 0, []   # 통화 중 찾아보는 질문과 도착한 답
        self.opener, self.opener_text = b"", ""   # 미리 녹음한 첫마디 (못 만들었으면 빈 값 → 음성 모델이 말한다)
        self.opened = self.opening = False     # 첫마디를 냈다 / 내는 중이라 음성 모델의 같은 말을 버린다
        self.open_buf, self.open_log, self.open_voice = b"", "", 0.0   # open_voice: 첫마디를 내는 동안 상대가 낸 소리(초)
        self.note = ""                         # 모델에게 알리기만 하고 말은 시키지 않을 것
        self.burst_at, self.burst_n = 0.0, 0.0   # 받은 뒤 상대가 낸 소리의 시작과 길이
        self.followed = []                     # 이미 이어 말하게 한 것들
        self.wrapped = False                   # 통화 시간이 다 돼 간다고 AI에게 알렸다
        self.voice_prompt = ""                 # 설명문으로 만든 목소리는 세션 지시에 그 설명을 함께 넣어야 한다
        self.prebuffer = 0.2 if echo_gate else 0.0
        self.playing_until, self.speech_until, self.last_voice, self.wait_reply = 0.0, 0.0, 0.0, False
        self.out_q = queue.Queue()
        self.gate, self.held, self.held_at, self.talking, self.quiet_bytes = False, bytearray(), 0.0, False, 0   # 상대가 말하는 동안 AI 음성을 붙잡는 출구
        self.said_held = ""                    # 상대가 사람인지 모르는 동안 만들어진 AI 말
        self.record, self.rec_rx, self.rec_tx = None, None, None
        self.rec_t0, self.rec_tx_bytes, self.rec_rx_bytes = 0.0, 0, 0
        self.heard_at = 0.0
        self.marks = {}                        # 첫 응답 지연 분석용: 단계별 첫 시각
        self.said_at, self.audio_at = 0.0, 0.0  # AI 대사 글자·말소리가 마지막으로 도착한 시각 (재생 시각이 아니다)
        self.ai_pending = False                # 아직 종료 판정을 받지 않은 AI 발화가 있다
        self.watch = None                      # 전화가 연결되는 순간을 알려 주는 로그 감시 (phone.watch_connect)
        self.picked_at = 0.0                   # 상대가 받은 시각 (watch가 잡은 실제 연결 시각)
        self.human_at = 0.0                    # 사람으로 판별된 시각 (IVR 뒤 전환 포함)
        self.from_ars = False                  # IVR 뒤에 사람으로 전환됐다 (이미 응답 중이면 겹치지 않게 두고, 1.5초 침묵 시에만 nudge)
        self.hello, self.hellos, self.hello_at, self.nudged = [], 0, 0.0, False   # 받자마자 트는 "여보세요?" 음성들, 튼 횟수와 마지막 시각
        self.sent_bytes, self.deaf_ms = 0, 0.0  # 모델에 보낸 소리 길이. 이 시각(ms) 전의 소리를 받아쓴 글자는 받기 전 컬러링이라 버린다
        self.hung_up = False                   # run()이 전화를 이미 끊었다
        self.cut = False                       # 상대가 끊었다: 쌓인 AI 음성을 버리고 재생을 멈춘다
        self.monitor, self.mon, self.mon_q = None, None, None   # monitor: AI 음성을 사용자 스피커로도 내보내는 명령
        self.mon_on = False                    # 지금 스피커로도 내보내는가 (통화 중 앱에서 바꿀 수 있다)
        self.src = self.out = None
        self.ready = self.closed = None        # run()에서 만든다: 파이썬 3.9는 Event를 만든 시점의 루프에 묶는다

    # ---- 재생: 받은 음성을 순서대로 내보낸다 (실제 재생 끝 시각을 스스로 계산한다)
    def _writer(self):
        if self.prebuffer:                         # 연습(스피커): 도착 간격 흔들림으로 재생이 비지 않게 조금 모아서 시작
            while not self.cut and self.out_q.qsize() * 0.1 < self.prebuffer:
                time.sleep(0.02)
            if self.cut:
                return
        while True:
            b = self.out_q.get()
            if b is None:
                return
            try:
                self.out.stdin.write(b); self.out.stdin.flush()
            except (BrokenPipeError, OSError):
                return

    def _play(self, b):
        """AI 음성을 재생 줄에 넣는다. 재생이 언제 끝나는지는 여기서 계산한다."""
        if self.cut:                               # 통화가 끊겼다 → 더 내보내지 않는다
            return
        self.out_q.put(b)
        if self.mon_q and self.mon_on:
            self.mon_q.put(b)
        if self.rec_tx and self.rec_t0:            # 실제 재생 시각에 맞춰 앞 공백을 채워 쓴다 (받은 소리 파일과 시간축을 맞추려고)
            start = max(self.playing_until, time.time())
            gap = int((start - self.rec_t0) * RATE) * 2 - self.rec_tx_bytes
            if gap > 0:
                self.rec_tx.write(bytes(gap)); self.rec_tx_bytes += gap
            self.rec_tx.write(b); self.rec_tx_bytes += len(b)
        if loud(b):
            self.mark("AI 음성 첫 출력")
        now = time.time()
        self.playing_until = max(self.playing_until, now) + len(b) / (RATE * 2)
        if loud(b):                                # GPT-Live는 말이 없어도 무음을 계속 보낸다 → 실제 말소리 끝만 따로 잰다
            self.speech_until = self.playing_until
            if self.wait_reply and now - self.last_voice > 0.15:
                self.wait_reply = False
                self.call.emit("지연", f"말 끝 → AI 음성 시작 {now - self.last_voice:.2f}초")

    def set_hear(self, on):
        """통화 소리를 내 스피커로 들을지. AI 목소리(mon_on)와 상대 목소리(통화 탭의 음소거)를 함께 바꾼다. 받아쓰기는 그대로."""
        self.mon_on = bool(on)
        if self.gate and self.src and self.src.poll() is None:      # 전화일 때만: src가 통화 탭(arsear)이다
            try:
                os.kill(self.src.pid, signal.SIGUSR2 if on else signal.SIGUSR1)
            except OSError:
                pass

    def mark(self, key):
        """단계별 첫 시각을 1/1000초로 남긴다 (받은 뒤 첫 대사까지 어디서 늦는지 보려고)."""
        if key not in self.marks:
            t = self.marks[key] = time.time()
            self.call.emit("시각", f"{key} {time.strftime('%H:%M:%S', time.localtime(t))}.{int(t % 1 * 1000):03d}")

    def line(self):
        """상대 종류. human=GPT-Live가 대화, ars=판단 엔진이 키패드·짧은 음성 처리(GPT-Live 음성은 버림), unknown=판단 전(음성을 붙잡아 둠)."""
        if not self.gate or self.call.human:
            return "human"
        return "ars" if self.call.ars else "unknown"

    def _route(self, b):
        """모델이 만든 음성을 상대가 말을 마친 뒤에만 내보낸다. GPT-Live는 턴을 서버가 정하므로 클라이언트 출구에서 막는다."""
        if getattr(self.call, "private", False):
            self.held.clear(); self.talking = False
            return
        if not self.gate:
            return self._play(b)
        line = self.line()
        if line == "ars" or self.opening or self.tail:
            self.held.clear()
            if line == "ars" and (loud(b) or self.ars_buf):
                self._ars_keep(); self.ars_buf += b
            if loud(b):
                self.tail_at = time.time()
            return
        if self.talking and line == "human":                           # 이미 나가기 시작한 발화는 끝까지 내보낸다
            self._play(b)
            self.quiet_bytes = 0 if loud(b) else self.quiet_bytes + len(b)
            if self.quiet_bytes > END_SILENCE * RATE * 2:
                self.talking = False
        elif self.held or loud(b):
            if not self.held:
                self.held_at = time.time()
            self.held += b

    def _ars_keep(self):
        """자동 안내 중에 만든 말을 모아 둔다. 상대가 그 뒤에 또 말했으면 지난 말이라 새로 모은다."""
        if self.ars_at <= self.last_voice:
            self.ars_buf.clear(); self.ars_said = ""; self.ars_at = time.time()

    def _release(self):
        """상대가 조용해졌으면 붙잡아 둔 음성을 한 번에 내보낸다."""
        if not self.held:
            return
        now = time.time()
        line = self.line()
        if now - self.held_at > MAX_HOLD:
            self.call.emit("게이트", f"늦은 음성 {len(self.held) / (RATE * 2):.1f}초 버림")
            self.held.clear(); self.said_held = ""
        elif line == "ars":
            self.held.clear(); self.said_held = ""
        elif line == "human" and now - self.last_voice >= QUIET_SEC:
            self._play(bytes(self.held))
            self.held.clear()
            self.talking, self.quiet_bytes = True, 0
            if self.said_held:
                self.said, self.said_held = self.said + self.said_held, ""
                self.said_at, self.ai_pending = now, True

    def _fresh(self):
        """상대 말이 아직 한 번도 기록되지 않았다."""
        return not any(x.startswith("상대:") for x in self.call.convo)

    def on_human_switch(self, was_ars=False):
        """판단 엔진이 사람으로 판별했을 때 호출된다. 직전까지 ARS(IVR)였으면 중복 발화를 피하면서 짧은 침묵 뒤 바로 nudge한다."""
        self.human_at = time.time()
        if was_ars:
            self.from_ars = True
            if self.ars_at <= self.last_voice:     # 사람 말이 끝나기 전에 만든 말은 자동 안내에 한 말이다
                self.ars_buf.clear(); self.ars_said = ""
            elif self.opener:                      # 사람 말에 이미 대답하기 시작했다 → 준비한 첫마디로 처음부터 말하고 이 말의 나머지는 버린다
                self.held.clear(); self.said_held = ""
                self.tail, self.tail_at = True, self.audio_at
            else:                                  # 준비한 첫마디가 없다 → 버리던 앞부분까지 통째로 내보낸다
                self.said_held = self.ars_said
                if self.ars_buf:
                    self.held, self.held_at = self.ars_buf, time.time()
                self.ars_buf, self.ars_said = bytearray(), ""

    def _pickup(self):
        """휴대폰: 받는 순간부터 "여보세요?"를 되풀이하고, 실제 말이 받아쓰기로 잡히면 멈춘다(그다음은 _utterance). 끝까지 말이 없으면 끊는다.
        사람으로 판별된 뒤 AI가 침묵하면(유선·영어·IVR 뒤 전환 포함) 한 번 용건을 말하게 한다.
        반환: 모델에게 보낼 지시 또는 None."""
        now = time.time()
        if not self.picked_at and self.watch and self.watch.connected.is_set():
            self.picked_at = now
            self.mark("상대가 받음")
            if self.hello and not self.call.human:  # 받기 전 연결음·컬러링을 받아쓴 글자와 거기에 대고 만든 AI 말은 버린다
                self.heard = ""
                self.held.clear(); self.said_held = ""
                self.deaf_ms = self.sent_bytes / (RATE * 2) * 1000 + 500   # 받아쓰기의 시각은 실제보다 0.5초쯤 늦게 찍힌다
        if self.call.human and not self.call.ars:
            if not self.human_at:
                self.human_at = now
            wait = 0.5 if self.from_ars else NUDGE_SEC     # 자동 안내 뒤 사람은 이미 말을 마치고 기다린다
            quiet_from = max(self.speech_until, self.last_voice, self.heard_at, self.human_at, self.tail_at if self.tail else 0)
            if not self.nudged and not self.said_at and not self.held and now - quiet_from > wait:
                self.nudged, self.tail = True, False
                self.call.emit("게이트", "자동 안내 뒤 사람 연결 — AI에게 말하게 함" if self.from_ars else "AI가 조용해 용건을 말하게 함")
                last_other = next((x[4:] for x in reversed(self.call.convo) if x.startswith("상대: ")), "")
                if self.lang == "en":
                    prefix = f'The automated menu has ended and a human staff member answered (they said: "{last_other}"). ' if self.from_ars else "The other person answered. "
                    return f'{prefix}Do not wait; say "Hello, {self.call.owner["intro"]}" followed directly by your purpose in one turn without inventing details.\nPurpose: {self.call.a.task}'
                if self.lang == "th":
                    prefix = f'ระบบตอบรับอัตโนมัติจบลงแล้วและพนักงานรับสายแล้ว (ปลายสายพูดว่า: "{last_other}"). ' if self.from_ars else "ปลายสายรับสายแล้ว "
                    return f'{prefix}อย่ารอช้า ให้พูดทันทีว่า "สวัสดีครับ {self.call.owner["intro"]}" แล้วต่อด้วยวัตถุประสงค์ด้านล่างให้จบในรอบเดียวโดยไม่แต่งเรื่องเพิ่ม\nวัตถุประสงค์: {self.call.a.task}'
                prefix = f'자동 안내가 끝나고 사람이 전화를 받았다(상대: "{last_other}"). ' if self.from_ars else "상대가 대답했다. "
                return f"{prefix}기다리지 말고 지금 바로 \"안녕하세요, {self.call.owner['intro']}\" 뒤에 아래 용건을 이어 한 번에 말한다. 다른 내용을 지어내지 않는다.\n용건: {koread.read(self.call.a.task)}"
            return None
        if not self.picked_at or not self.hello or self.call.ars:
            return None
        since = now - self.picked_at
        if since < HELLO_DELAY or self.heard.strip() or not self._fresh():
            return None
        checking = now - self.last_voice < SOUND_GRACE and self.last_voice > self.hello_at   # 무슨 소리가 났다: 말인지 확인하는 중
        if self.opened:                            # 소리를 듣고 첫마디를 냈는데 끝내 대답이 없으면 끊는다
            if not self.opening and since >= NO_ANSWER_SEC and now - max(self.speech_until, self.last_voice) > 5:
                self.call.emit("판정", "받았지만 말이 없음")
                self.call.end("failed", "전화를 받았지만 말이 없어 끊었어요")
            return None
        if self.hellos < HELLO_MAX and now - self.hello_at >= HELLO_EVERY and not (checking and now - self.hello_at < HELLO_EVERY + SOUND_GRACE):
            self._play(self.hello[self.hellos % len(self.hello)])
            self.hellos += 1; self.hello_at = now
            self.call.emit("AI말함", HELLO)
        elif since >= NO_ANSWER_SEC and not (checking and since < NO_ANSWER_SEC + SOUND_GRACE * 2):
            self.call.emit("판정", "받았지만 말이 없음")
            self.call.end("failed", "전화를 받았지만 말이 없어 끊었어요")
        return None

    def _utterance(self):
        """상대 말이 끊기면 문장을 ARS 판단 엔진에 넘긴다. 사람이 받으면 그때부터 GPT-Live가 대화한다."""
        if not self.gate or not self.heard.strip():
            return
        now, text = time.time(), self.heard.strip()
        if self.call.human:
            return self._recheck(now, text)
        waiting = self.hello and not self.picked_at        # 아직 받기 전이다: 연결음·컬러링을 사람으로 보지 않는다 (사서함·꺼짐 안내만 본다)
        if not waiting and self._fresh() and self.lang == "ko" and self.call.num.startswith("01") and now - self.heard_at >= 0.1 \
                and not (NOT_PERSON.search(text) or ARS_WORDS.search(text) or unanswered(text, self.lang)):
            # 휴대폰 번호는 사람이 받는다고 먼저 본다: 받아쓰기 첫 조각만 와도 바로 대화를 시작한다 (말이 끝나길·판단 엔진을 기다리지 않음)
            self.mark("사람 판별")
            return self.call.act({"action": "human"})
        if now - self.last_voice < UTTER_END:
            return
        if self._fresh() and unanswered(text, self.lang):    # 사람이 받지 않았다 → 사서함에 말하거나 기다리지 않고 바로 실패로 끊는다
            self.flush("user")
            self.call.emit("판정", "상대가 받지 못함(사서함·꺼짐·거절 등)")
            self.call.end("failed", "전화를 받지 않았어요(음성사서함·꺼짐·거절·통화중 중 하나) — 통화 기록 확인")
            return
        if waiting and self.watch and not ANSWERED.search(text):   # 연결 신호를 놓쳤어도 전화를 받은 말이 들리면 아래로 내려가 대화를 시작한다
            return
        if (self._fresh() or self.call.ars) and now - self.heard_at >= 0.3 and self._greets(text):
            self.flush("user")
            self.mark("사람 판별")
            self.call.act({"action": "human"})
        elif now - self.heard_at >= 0.6:           # 받아쓰기는 조각으로 늦게 온다. 조각 문장으로 판단하지 않는다
            self.flush("user")
            self.call.on_final(text)

    def _greets(self, text):
        """받은 사람의 첫마디인가. 자동 안내 중에는 안내의 끝 조각("주십시오")도 짧으므로 분명한 인사·상담원 이름만 바로 받아들이고, 나머지는 판단 엔진에 맡긴다."""
        if not self.call.ars:
            return looks_human(text, self.lang)
        if self.lang == "ko":
            return bool(AGENT.search(text)) and not BOT.search(text)
        return looks_human(text, self.lang)

    def _recheck(self, now, text):
        """사람으로 본 뒤에도 듣는다: 초반의 사서함·꺼짐 안내면 실패로 끊고, 번호를 누르라는 말이 들리면 ARS로 바꾼다."""
        if now - self.last_voice < UTTER_END:
            return
        young = now - self.marks.get("사람 판별", 0) < YOUNG_SEC
        keypad_cue = {"en": KEYPAD_CUE_EN, "th": KEYPAD_CUE_TH}.get(self.lang, KEYPAD_CUE)
        if young and unanswered(text, self.lang):
            self.flush("user"); self._silence()
            self.call.emit("판정", "상대가 받지 못함(사서함·꺼짐·거절 등)")
            self.call.end("failed", "전화를 받지 않았어요(음성사서함·꺼짐·거절·통화중 중 하나) — 통화 기록 확인")
        elif keypad_cue.search(text):
            self.flush("user")
            self.held.clear(); self.said_held = ""; self.talking = False
            self.call.human, self.call.ars = False, True
            self.said_at, self.nudged, self.opened, self.opening, self.open_buf = 0.0, False, False, False, b""   # 사람이 다시 나오면 첫마디부터 말한다
            self.call.emit("상대구분", "자동 안내예요 (번호 입력 요구를 듣고 바꿈)")
            self.call.on_final(text)
            threading.Thread(target=self.call.decider, daemon=True).start()

    def _monitor_writer(self):
        """사용자 스피커로 들려주는 줄. 전화로 나가는 음성이 이 장치 때문에 밀리지 않게 따로 쓴다."""
        while True:
            b = self.mon_q.get()
            if b is None:
                return
            try:
                self.mon.stdin.write(b); self.mon.stdin.flush()
            except (BrokenPipeError, OSError):
                return

    def flush(self, who):
        if who == "user" and self.heard.strip():
            self.call.emit("상대", self.heard.strip())
            self.heard = ""
            if self.open_log:                      # 준비한 첫마디는 받아쓰기보다 먼저 나간다. 기록은 실제 순서대로 상대 첫마디 뒤에 적는다
                self.call.emit("AI말함", self.open_log); self.open_log = ""
        if who == "ai" and self.said.strip():
            self.call.emit("AI말함", self.said.strip())
            self.said = ""

    def ai_idle(self, now=None):
        """AI가 한 발화를 다 마쳤는가. 대사 글자는 음성보다 먼저 오고 speech_until은 직전 발화 값일 수 있어 셋 다 본다."""
        now = now or time.time()
        return now - self.said_at > 1.0 and now - self.audio_at > 1.0 and now > self.speech_until + 0.8

    def _ask_judge(self, extra="", force=False):
        r = self.llm("chat/completions", {"model": self.backend, "reasoning_effort": "none", "tools": JUDGE_TOOLS + ([JUDGE_HANDOFF] if getattr(self.call.a, "handoff", False) and not force else []) + ([JUDGE_ASK] if not force and self.can_ask() else []),
                                          "tool_choice": {"type": "function", "function": {"name": "end_call"}} if force else "required",
                                          "messages": [{"role": "system", "content": JUDGE.replace("{task}", self.call.a.task + (f"\\n허락된 조건·준비 자료: {self.call.brief[:BRIEF_MAX]}" if getattr(self.call, "brief", "") else "")) + extra},
                                                       {"role": "user", "content": "\n".join(self.call.convo[-20:])}]})
        c = (r["choices"][0]["message"].get("tool_calls") or [{}])[0].get("function", {})
        args = json.loads(c.get("arguments") or "{}")
        if c.get("name") == "end_call":
            return args
        if c.get("name") == "handoff":
            return {"outcome": "handoff", "summary": args.get("reason") or "직접 입력 필요"}
        if c.get("name") == "ask_helper" and args.get("question"):
            return {"outcome": "ask", "summary": args["question"]}
        self.ask_next = (args.get("ask_next") or "").strip()
        return None

    def _follow(self):
        """AI가 할 말을 남긴 채 말을 끝냈고 상대도 조용하면 남은 것을 묻게 한다 (서로 기다리다 끝나지 않게). 한 통화에 세 번까지."""
        if not self.ask_next:
            return None
        now = time.time()
        if self.heard.strip() or self.ai_pending or self.held or max(self.heard_at, self.said_at) > self.judged_at:
            self.ask_next = ""                     # 그사이 누가 말했다 → 대화가 이어지고 있다
            return None
        if self.follows >= 3 or now - max(self.speech_until, self.last_voice) < 1.2:
            return None
        left, self.ask_next = self.ask_next, ""
        if any(difflib.SequenceMatcher(None, left, x).ratio() > 0.5 for x in self.followed):   # 이미 시킨 말이다. 되풀이하면 상대가 같은 말을 여러 번 듣는다
            return None
        self.followed.append(left)
        self.follows += 1
        self.call.emit("게이트", f"남은 용건을 이어 말하게 함: {left}")
        return f"아직 끝나지 않았다. 지금 쓰던 언어로 바로 이어서 이것 하나를 묻거나 전한다: {left}"

    def _judge(self):
        """AI가 말을 마칠 때마다 종료 여부를 따로 판단한다 (GPT-Live가 종료 도구를 빠뜨리는 일이 잦다)."""
        started = self.judged_at = time.time()
        try:
            args = self._ask_judge()
            if args is not None:
                if self.call.done.is_set() or self.pause_at or self.asking or getattr(self.call, "private", False) or self.heard.strip() or self.ai_pending or self.said_at > started or self.heard_at > started:   # 판정 중에 누가 다시 말했다 → 그 말이 끝난 뒤 다시 판정
                    self.call.emit("판정", "새 발화가 있어 종료 보류")
                    if not self.call.done.is_set():
                        self.ai_pending = True                 # 상대 마지막 말("Goodbye")로 보류됐을 때 재판정이 영구 누락되지 않게 한다
                elif args.get("outcome") == "handoff":  # 음성 모델이 handoff를 빠뜨렸다 → 끊지 않고 대신 넘긴다
                    self._handoff(args["summary"])
                    self.say_next = "본인이 바로 이어받을 테니 잠시만 기다려 달라"
                elif args.get("outcome") == "ask":      # 음성 모델이 모른다고만 했다 → 대신 찾아본다
                    self._ask(args["summary"])
                    self.say_next = "잠시만 기다려 주시면 바로 확인해 보겠다"
                else:
                    self.call.emit("판정", f"통화 종료 {args.get('outcome')}")
                    self.call.end(args.get("outcome", "?"), args.get("summary", ""))
            elif question := self._promised(started):  # 확인해 보겠다고만 하고 찾지 않았다 → 대신 찾는다 (두면 둘 다 기다리며 조용해진다)
                self.ask_next = ""
                self._ask(question)
        except Exception as e:  # noqa: BLE001
            self.call.emit("오류", f"종료 판정 {repr(e)[:100]}")
            self.judge_fails += 1
            if self.judge_fails <= 3:              # 판정이 연결 오류로 실패했다 → 다시 판정하지 않으면 인사까지 끝난 전화가 제한 시간까지 안 끊긴다
                time.sleep(1.0)
                self.ai_pending = True
        else:
            self.judge_fails = 0
        self.judging = False

    def _handoff(self, reason):
        """사용자에게 알리고, 상대에게 기다려 달라고 말한 뒤 멈춘다 (말없이 조용해지면 상대가 끊는다)."""
        if self.pause_at or getattr(self.call, "private", False):
            return
        self.pause_at = time.time()                # 알림보다 먼저: 이때부터 상대 소리는 듣지도 녹음하지도 않고, AI의 "잠시만요"만 나간다
        self.call.handoff(reason, False)

    # ---- 통화 중 찾아보기
    def can_ask(self):
        return hasattr(self.call, "ask") and self.asking is None and len(self.call.questions) < ASK_MAX

    def _ask(self, question):
        """찾기를 시작한다. 반환: 음성 모델에게 돌려줄 말."""
        if PRIVATE_ASK.search(question):     # 본인 확인 정보는 찾아 주지 않는다
            self._handoff(question)
            return "본인만 말할 수 있는 정보라 사용자에게 알렸습니다. 상대에게 본인이 바로 이어받을 테니 잠시만 기다려 달라고 한 문장만 말하고 멈춘다"
        if not self.can_ask():
            return "지금은 더 찾아볼 수 없습니다. 아는 만큼만 답하고, 모르는 것은 확인해서 다시 연락드리겠다고 말한다"
        self.ask_at, self.ask_fill = time.time(), 0
        self.asking = self.call.ask(question)
        return "찾는 중입니다. 아직 말하지 않았다면 상대에게 잠시만 기다려 달라고 한마디만 하고, 답이 올 때까지 짐작해서 말하지 않는다"

    def _promised(self, since):
        """AI가 '확인해 보겠다'로 말을 끝내고 찾기를 시작하지 않았으면 상대의 마지막 말을 준다. 그 뒤로 누가 말했으면 빈 값."""
        c = self.call.convo
        i = max((k for k, x in enumerate(c) if x.startswith("상대:")), default=len(c))
        ok = (i + 1 < len(c) and all(x.startswith("AI말함") for x in c[i + 1:]) and bool(PROMISED.search(c[-1])) and not CALL_BACK.search(c[-1])
                and self.can_ask() and not (self.pause_at or self.call.done.is_set() or getattr(self.call, "private", False) or self.heard.strip() or max(self.said_at, self.heard_at) > since))
        return c[i][len("상대:"):].strip() if ok else ""

    def on_answer(self, q):
        self.answers.append(q)

    def _answer(self):
        """찾은 답을 AI가 말하게 한다. 오래 걸리면 기다려 달라고 하고, 끝내 없으면 다시 연락하겠다고 한다."""
        now = time.time()
        busy = now < self.speech_until or self.held or now - self.last_voice < 0.3
        if self.answers and (not busy or now - self.ask_at > 20):
            q = self.answers.pop(0)
            if self.asking is q:
                self.asking = None
            self.call.convo.append(f"(찾은 답: {q['q']} → {q['answer']})")
            self.ai_pending, self.answered_at = False, now
            return f"물어본 것({q['q']})의 답이 왔다: {q['answer']}\n지금 쓰던 언어로 기다려 줘서 고맙다는 군말 없이 이 답을 바로 상대에게 말하고 용건을 이어 간다. 답에 없는 내용은 덧붙이지 않는다."
        if self.asking is None:
            return None
        waited, quiet = now - self.ask_at, now - max(self.speech_until, self.last_voice, self.said_at)
        if waited > ASK_WAIT and not busy:
            q = self.asking
            with self.call.q_lock:
                if q["answer"] is not None:        # 막 도착했다. 다음 차례에 전한다
                    return None
                q["answer"] = "(시간 지남)"
            self.asking, self.answered_at = None, now
            self.call.convo.append(f"(답을 찾지 못했다: {q['q']})")
            self.call.emit("게이트", "답이 오지 않아 다시 연락하겠다고 말하게 함")
            return "확인이 바로 되지 않는다. 지금 쓰던 언어로 그 부분은 확인해서 다시 연락드리겠다고 말하고, 남은 용건이 있으면 이어서 묻고 없으면 마무리한다."
        if not busy and not self.talking:
            silent = self.ask_fill == 0 and waited > 1.5 and self.said_at < max(self.heard_at, self.last_voice)   # 도구만 부르고 아무 말도 안 했다
            if silent or quiet > 7 and self.ask_fill < 3:
                line = 0 if silent else 1
                self.ask_fill += 1
                if self.hold[line]:
                    self._play(self.hold[line])
                    self.flush("user"); self.flush("ai")
                    self.call.emit("AI말함", HOLD.get(self.lang, HOLD["ko"])[line])
                    self.said_at = now
        return None

    # ---- 준비한 첫마디: 거는 동안 용건 첫 문장을 통화 목소리로 녹음해 두고, 받은 사람의 첫마디가 끝나는 순간 낸다
    def _heard_ars(self):
        t = self.heard
        ars = {"en": ARS_WORDS_EN, "th": ARS_WORDS_TH}.get(self.lang, ARS_WORDS)
        cue = {"en": KEYPAD_CUE_EN, "th": KEYPAD_CUE_TH}.get(self.lang, KEYPAD_CUE)
        return bool(t.strip()) and bool(ars.search(t) or cue.search(t) or unanswered(t, self.lang))

    def _open(self):
        """첫마디를 낼 때인지 보고, 낸 뒤에는 조금씩 이어 보낸다. 반환: 모델에게 알릴 말 또는 None."""
        now = time.time()
        if self.opened and (self.call.ars or self.open_buf and not self.call.human and self._heard_ars()):   # 자동 안내였다(다 말한 뒤에 알았어도) → 멈추고, 사람이 받으면 다시 쓴다
            self.open_buf, self.opening, self.opened, self.nudged, self.said_at = b"", False, False, False, 0.0
            self.call.emit("게이트", "자동 안내라 첫마디를 멈춤")
            self.note = "방금 첫마디는 자동 안내라 전달되지 않았다. 사람이 받으면 처음부터 용건을 말한다."
            return None
        if self.open_buf:                          # 재생 중: 0.3초씩만 앞서 보내 언제든 멈출 수 있게 한다
            while self.open_buf and self.playing_until - now < 0.3:
                n = RATE // 10 * 2
                self._play(self.open_buf[:n]); self.open_buf = self.open_buf[n:]
            self.said_at = now
            if not self.open_buf:
                self.ai_pending = True
            return None
        if self.opening and now > self.speech_until:   # 다 말했다: 상대가 답하기 시작하면 그때부터 음성 모델이 잇는다
            speaking = now - self.last_voice < 0.3
            missed = self.open_voice >= 0.3 and now - self.speech_until > 0.5      # 첫마디 도중에 답했다. 그때 만든 말은 버렸으니 다시 답하게 한다
            if speaking or missed or now - self.speech_until > 4:
                self.opening = False
                self.held.clear(); self.said_held = ""
                if missed and not speaking:
                    return "상대가 네 첫마디를 듣는 중에 말했다. 대답이나 질문이었으면 지금 쓰던 언어로 받아서 이어 간다. 맞장구뿐이었으면 짧게 용건의 답을 기다린다. 첫마디는 되풀이하지 않는다."
        if self.opening:
            return None
        if self.opened or now < self.speech_until or not self.opener or self.call.ars or self.said_at or self.held and self.call.human or now - self.last_voice < OPEN_QUIET:
            return None
        lo, hi = OPEN_VOICE
        short = self.picked_at and self.burst_at >= self.picked_at and lo <= self.burst_n <= hi and self.last_voice - self.burst_at <= hi \
            and self._fresh() and not ARS_NUM.match(self.call.num) and not self._heard_ars()
        if not (self.call.human or short):
            return None
        self.opened = self.opening = self.nudged = True
        self.tail = False
        self.open_voice = 0.0
        self.held.clear(); self.said_held = ""
        self.open_buf, self.open_log, self.said_at = self.opener, self.opener_text, now
        if self.call.human and not self.heard.strip() and not self._fresh():   # 상대 첫마디가 이미 기록됐다
            self.call.emit("AI말함", self.open_log); self.open_log = ""
        self.call.emit("지연", f"상대 첫마디 끝 → 준비한 첫마디 {now - max(self.last_voice, self.human_at if self.from_ars else 0):.2f}초")
        self.note = f"방금 네 목소리로 상대에게 이미 이렇게 말했다: \"{self.opener_text}\" 같은 말을 되풀이하지 않는다. 지금은 조용히 있다가 상대가 답하면 거기서부터 이어 간다."
        return None

    def on_resume(self):
        """직접 입력이 끝났다: 멈춘 동안의 소리를 받아쓴 글자는 버리고, 사람과 통화 중이면 AI가 이어 말하게 한다."""
        self.heard = self.said = self.said_held = ""
        self.held.clear()
        self.ai_pending, self.last_voice = False, time.time()
        self.deaf_ms = self.sent_bytes / (RATE * 2) * 1000
        self.resumed = True

    def _wrap_up(self):
        """제한 시간 전에 AI가 스스로 마무리하게 하는 지시."""
        self.wrapped = True
        self.call.emit("게이트", "통화 시간이 다 돼 가 마무리하게 함")
        return "통화 시간이 30초 남았다. 지금 쓰던 언어로 가장 중요한 것 하나만 확인하고 짧게 인사하며 마무리한다."

    def _verdict_after_hangup(self, timed_out=False):
        """상대가 먼저 끊었거나 제한 시간이 다 됐을 때: 대화가 있었으면 기록으로 결과를 매긴다. 대화가 없거나 판정이 안 되면 실패."""
        if timed_out:
            try:
                args = self._ask_judge("\n통화 시간이 다 돼 전화를 끊었다. 기록만으로 결과를 매긴다. 용건 달성 근거가 없으면 needs_user.", force=True) if self.llm and self.call.convo else None
            except Exception as e:  # noqa: BLE001
                self.call.emit("오류", f"시간 초과 판정 {repr(e)[:100]}"); args = None
            return ((args or {}).get("outcome", "timeout"), "통화 시간이 다 돼 끊음 — " + (args or {}).get("summary", "통화 기록 확인"))
        if getattr(self.call, "private", False):
            return "needs_user", "직접 입력을 기다리다 전화가 끊겼어요"
        if not any(x.startswith("상대:") for x in self.call.convo) or not self.llm:
            return "failed", "상대가 통화를 끊음 — 통화 기록 확인"
        try:
            args = self._ask_judge("\n상대가 먼저 전화를 끊었다. 통화는 이미 끝났으니 기록만으로 결과를 매긴다. 용건 달성 근거가 기록에 없으면 failed.", force=True) or {}
            return args.get("outcome", "failed"), "상대가 먼저 끊음 — " + args.get("summary", "통화 기록 확인")
        except Exception as e:  # noqa: BLE001
            self.call.emit("오류", f"끊김 판정 {repr(e)[:100]}")
            return "failed", "상대가 통화를 끊음 — 통화 기록 확인"

    async def send(self, obj):
        await self.ws.send(json.dumps(obj))

    async def tool(self, item):
        if self.call.done.is_set():
            return
        if getattr(self.call, "private", False):   # 실행하지 않아도 결과는 돌려준다. 밀려 있으면 이어갈 때 서버가 새 말을 거절한다
            return await self.send({"type": "response.item.create", "item": {"type": "function_call_output", "call_id": item.get("call_id"), "output": json.dumps({"result": "사용자가 직접 입력하는 중이라 실행하지 않았다"}, ensure_ascii=False)}})
        name, call_id = item.get("name"), item.get("call_id")
        if self.line() != "human":                 # ARS 처리는 판단 엔진의 일이다. 음성 모델의 도구 호출은 실행하지 않는다
            return await self.send({"type": "response.item.create", "item": {"type": "function_call_output", "call_id": call_id, "output": json.dumps({"result": "시스템이 처리합니다"}, ensure_ascii=False)}})
        args = json.loads(item.get("arguments") or "{}")
        self.call.emit("도구호출", f"{name} {json.dumps(args, ensure_ascii=False)}")
        loop = asyncio.get_running_loop()
        result = "완료"
        if name == "press_keypad":
            keys = args.get("keys", "")
            result = await loop.run_in_executor(None, self.call.press, keys) or "눌렀습니다"
        elif name == "handoff" and self.answered_at and self.heard_at < self.answered_at and not PRIVATE_ASK.search(args.get("reason", "")):   # 찾아 온 답을 말하지 않고 넘기려 했다
            result = "넘기지 않는다. 방금 받은 답을 네가 상대에게 바로 말하고 용건을 이어 간다"
        elif name == "handoff":
            await loop.run_in_executor(None, self._handoff, args.get("reason", "직접 입력 필요"))
            result = "사용자에게 알렸습니다. 상대에게 본인이 바로 이어받을 테니 잠시만 기다려 달라고 한 문장만 말하고 멈춘다"
        elif name == "ask_helper":
            result = await loop.run_in_executor(None, self._ask, args.get("question", ""))
        elif name == "end_call" and (self.asking or self.answers or (args.get("outcome") != "success" and self.answered_at and self.heard_at < self.answered_at)):
            result = "아직 끝내지 않는다. 찾던 답을 상대에게 전하고 상대의 대답을 들은 뒤에 끝낸다"
        elif name == "end_call":
            self.call.end(args.get("outcome", "failed"), args.get("summary", ""))
        if self.call.done.is_set():                # 통화가 이미 끝났으면 닫히는 세션에 보내지 않는다
            return
        if name == "ask_helper" and self.asking is not None and self.ask_call is None:
            self.ask_call = call_id                # 결과는 답이 왔을 때 돌려준다. 먼저 돌려주면 뒤쪽 모델이 답 없는 상태로 통화를 끝내기도 한다
            return
        await self.send({"type": "response.item.create", "item": {"type": "function_call_output", "call_id": call_id, "output": json.dumps({"result": result}, ensure_ascii=False)}})
        await self.send({"type": "response.create"})

    async def rx(self):
        async for m in self.ws:
            j = json.loads(m); t = j.get("type", "")
            if not t.endswith(".delta"):                 # 끼어들기 때 서버가 어떤 신호를 보내는지 확인용 (11-14). 확인 끝나면 줄인다
                sub = j.get("event", {}).get("type", "") if t == "response.event" else ""
                if not sub.endswith(".delta"):
                    self.call.emit("서버", f"{t} {sub} {json.dumps({k: v for k, v in j.items() if k not in ('type', 'event', 'delta', 'audio')}, ensure_ascii=False)[:120]}")
            if t == "session.started":
                self.ready.set()
            elif t == "session.output_audio.delta":
                b = base64.b64decode(j["delta"])
                if loud(b):
                    self.audio_at = time.time()
                self._route(b)
                self._release()
            elif t == "session.input_transcript.delta":
                if j.get("start_ms", self.deaf_ms) < self.deaf_ms or self.pause_at or getattr(self.call, "private", False):
                    continue
                self.flush("ai"); self.heard += j.get("delta", ""); self.heard_at = time.time()
                self.mark("받아쓰기 첫 글자")
                if self.line() != "human":
                    self.call.on_interim(self.heard)
            elif t == "session.output_transcript.delta":
                if getattr(self.call, "private", False):
                    continue
                if self.opening or self.tail:
                    continue
                line = self.line()                     # 내보내지 않은 말은 기록에도 남기지 않는다
                if line == "human":
                    self.flush("user"); self.said += j.get("delta", "")
                    self.said_at, self.ai_pending = time.time(), True
                elif line == "unknown":
                    self.said_held += j.get("delta", "")
                else:
                    self._ars_keep(); self.ars_said += j.get("delta", "")
            elif t == "response.event":
                ev = j.get("event", {})
                item = ev.get("item", {})
                if ev.get("type") == "response.output_item.done" and item.get("type") == "function_call":
                    asyncio.create_task(self.tool(item))
            elif t == "session.closed":
                self.call.emit("사용량", json.dumps(j.get("usage") or j.get("session", {}).get("usage") or {}, ensure_ascii=False)[:160])
                self.closed.set()
                return
            elif t == "error":
                self.call.emit("오류", json.dumps(j.get("error", j), ensure_ascii=False)[:200])

    async def tx(self):
        loop = asyncio.get_running_loop()
        while not self.call.done.is_set():
            b = await loop.run_in_executor(None, self.src.stdout.read, CHUNK)
            if not b:
                return
            now = time.time()
            if self.pause_at or getattr(self.call, "private", False):
                b = bytes(len(b))                  # 직접 입력하는 동안은 상대 소리를 모델에도 녹음에도 남기지 않는다
            if self.rec_rx:
                self.rec_rx.write(b); self.rec_rx_bytes += len(b)
                t0 = now - self.rec_rx_bytes / (RATE * 2)      # 통화 소리가 처음 잡힌 시각. 세션 준비 중 밀린 소리를 몰아 읽으므로 가장 이른 값이 맞다
                self.rec_t0 = min(self.rec_t0 or t0, t0)
            if self.echo_gate and now < self.speech_until + 0.3:
                b = bytes(len(b))                  # 스피커로 듣는 연습: 내 목소리가 마이크로 되돌아오지 않게 막는다
            elif loud(b):
                if self.picked_at and now - self.last_voice > 1.0 or self.burst_at < self.picked_at:
                    self.burst_at, self.burst_n = now, 0.0
                self.burst_n += len(b) / (RATE * 2)
                self.open_voice += len(b) / (RATE * 2)
                self.last_voice = now
                if self.tail and now > self.human_at + 0.3:   # 상대가 다시 말했다 → 이제 나오는 말은 새 대답이다
                    self.tail = False
                if now > self.speech_until:        # AI가 말하는 중에 섞인 소리로는 응답 지연을 재지 않는다
                    self.wait_reply = True
                self.mark("통화 소리 첫 감지")
            await self.send({"type": "session.input_audio.append", "audio": base64.b64encode(b).decode()})
            self.sent_bytes += len(b)

    async def run(self, is_phone):
        if self.call.done.is_set():
            return
        self.ready, self.closed = asyncio.Event(), asyncio.Event()
        self.src = subprocess.Popen(self.src_cmd, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL, env=self.src_env, start_new_session=True)
        self.out = subprocess.Popen(self.out_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, start_new_session=True)
        threading.Thread(target=self._writer, daemon=True).start()
        if self.monitor:
            self.mon = subprocess.Popen(self.monitor, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
            self.mon_q = queue.Queue()
            threading.Thread(target=self._monitor_writer, daemon=True).start()
        if self.record:                            # config.json record=true: 들은 소리(.rx.pcm)와 내보낸 소리(.tx.pcm)를 남긴다
            self.rec_rx, self.rec_tx = open(self.record + ".rx.pcm", "wb"), open(self.record + ".tx.pcm", "wb")
        call = self.call
        tpl = {"en": INSTRUCTIONS_EN, "th": INSTRUCTIONS_TH}.get(self.lang, INSTRUCTIONS)
        task_txt = koread.read(call.a.task, keypad=True) if self.lang == "ko" else call.a.task
        extra_txt = koread.read(call.a.extra, keypad=True) if self.lang == "ko" else call.a.extra
        tpl = tpl.replace("{lookup_rule}", LOOKUP_RULE.get(self.lang, LOOKUP_RULE["ko"]))
        tpl = tpl.replace("{private_rule}", PRIVATE_RULE.get(self.lang, PRIVATE_RULE["ko"])[0 if call.a.handoff else 1])
        brief = getattr(call, "brief", "")         # 짧으면 음성 모델이 바로 답하게 함께 준다. 길면 찾아보기가 읽는다
        if brief and len(brief) <= BRIEF_MAX:
            task_txt += "\n준비 자료(상대가 묻거나 조건을 정할 때만 필요한 만큼 쓴다. 먼저 늘어놓지 않는다): " + (koread.read(brief, keypad=True) if self.lang == "ko" else brief)
        elif brief:
            task_txt += "\n준비 자료가 따로 있다. 상대가 용건에 없는 것을 물으면 ask_helper로 찾는다."
        inst = personalize(tpl, call.owner).replace("{task}", task_txt).replace("{extra}", extra_txt)
        if self.voice_prompt:
            inst = self.voice_prompt + "\n" + inst
        start = {"type": "session.start", "session": {
            "model": self.model, "instructions": inst,
            "audio": {"format": {"type": "audio/pcm", "rate": RATE}, "output": {"voice": {"id": self.voice} if self.voice.startswith("voice_") else self.voice}},
            "delegation": {"type": "responses", "responses": {"model": self.backend, "tools": TOOLS, "tool_choice": "auto"}}}}
        async with websockets.connect(URL, additional_headers={"Authorization": f"Bearer {self.key}"}, max_size=None) as self.ws:
            await self.send(start)
            rx = asyncio.create_task(self.rx())
            await asyncio.wait_for(self.ready.wait(), 10)
            call.emit("세션", f"{self.model} · {self.voice} · 백엔드 {self.backend}")
            tx = asyncio.create_task(self.tx())
            if self.gate:
                threading.Thread(target=call.decider, daemon=True).start()
            t0, last_state, idle_n, hung = time.time(), 0.0, 0, False
            limit = getattr(call, "max_call", MAX_CALL)
            while time.time() - t0 < limit and not call.done.is_set():
                await asyncio.sleep(0.05)
                if self.pause_at and ((self.said_at > self.pause_at + 1 and self.ai_idle()) or time.time() - self.pause_at > 7):
                    self.pause_at = 0.0
                    self.flush("ai"); self.flush("user")
                    call.private = True
                if getattr(call, "private", False):        # 사용자가 직접 입력 중: 전화가 끊겼는지만 본다
                    order = None
                else:
                    order = None
                    if self.resumed:                       # 이 차례에는 다른 답을 꺼내지 않는다 (꺼내면 이 지시에 덮여 사라진다)
                        self.resumed = False
                        if self.line() == "human":
                            order = "사용자가 요구받은 정보를 직접 전했다. 그 내용은 묻지 말고, 지금 쓰던 언어로 확인됐는지 짧게 물은 뒤 용건을 이어 간다."
                    order = order or self._open() or self._pickup() or self._answer() or (None if self.asking else self._follow())
                    if self.open_log and self.heard.strip() and time.time() - self.heard_at > 0.6 and self.call.human:
                        self.flush("user")
                    if self.say_next and not order:
                        text, self.say_next = self.say_next, ""
                        order = f"지금 쓰던 언어로 다음 내용을 바로 상대에게 말한다: {text}"
                if not order and not getattr(call, "private", False) and not self.wrapped and time.time() - t0 > limit - 30 and self.line() == "human" and not self._fresh():
                    order = self._wrap_up()
                if self.note:
                    text, self.note = self.note, ""
                    await self.send({"type": "session.instructions.append", "event_id": "note", "delegation_id": None, "content": text})
                if order:
                    done = self.ask_call and self.asking is None
                    if self.ask_call:                  # 도구 결과가 밀려 있으면 서버가 새 말을 거절한다. 답이 왔으면 답을, 아직이면 '찾는 중'을 돌려준다
                        cid, self.ask_call = self.ask_call, None
                        await self.send({"type": "response.item.create", "item": {"type": "function_call_output", "call_id": cid, "output": json.dumps({"result": order if done else "아직 찾는 중이다. 답은 곧 따로 알려 준다. 통화를 끝내지 않는다"}, ensure_ascii=False)}})
                    if not done:
                        await self.send({"type": "session.instructions.append", "event_id": "nudge", "delegation_id": None, "content": order})
                    await self.send({"type": "response.create"})
                self._release()
                self._utterance()
                if is_phone and time.time() - t0 > 12 and time.time() - last_state > 0.5:   # 상태 조회는 0.08초. 끊김을 1초 안에 알아챈다
                    last_state = time.time()
                    state = await asyncio.get_running_loop().run_in_executor(None, phone.state)
                    idle_n = idle_n + 1 if state == "idle" else 0
                    if idle_n >= 4:                        # 배너가 잠깐 안 보인 것과 구별하려고 2초 이어질 때만
                        self._silence()
                        call.emit("종료", "통화가 끊김 — AI 말 중단")
                        hung = True
                        call.done.set()
                if rx.done() or tx.done():
                    if not call.done.is_set():
                        call.end("failed", "음성 연결 또는 소리 입력이 종료됐어요")
                    break
                if self.line() == "human" and self.heard.strip() and self.said_at and not self.open_log and time.time() - self.heard_at > 3 and time.time() - self.last_voice > 2 and self.ai_idle():
                    self.flush("user")             # 상대의 끝말에 AI가 대꾸하지 않았다 → 남은 글자가 종료 판정을 막지 않게 적고 판정한다
                    self.ai_pending = True
                if self.line() == "human" and self.ai_pending and not self.pause_at and not self.asking and not self.answers and not self.opening and not getattr(call, "private", False) and not self.heard.strip() and not self.held and not self.judging and self.ai_idle() \
                        and (self.said_at > self.heard_at or time.time() - self.heard_at > 3):   # 상대가 방금 말했으면 AI가 답할 틈을 준다
                    self.flush("ai")                   # AI가 말을 마쳤다 → 끝낼지 판정
                    self.ai_pending, self.judging = False, True
                    threading.Thread(target=self._judge, daemon=True).start()
            self.flush("user")
            if self.open_log:
                call.emit("AI말함", self.open_log); self.open_log = ""
            self.flush("ai")
            self._stop_source()                        # 통화가 끝나면 입력부터 멈춘다 (안 읽는 파이프에 sox가 계속 쓰면 overrun 경고가 쏟아진다)
            deadline = time.time() + 8.0           # 마지막 인사가 끝날 때까지. 종료 판정 뒤에도 남은 대사가 도착할 수 있어 도착이 멈출 때까지 본다
            while not hung and not call.cancelled and time.time() < deadline:
                self._release()
                if self.ai_idle() and not self.held and time.time() > self.speech_until + 0.3:
                    break
                await asyncio.sleep(0.05)
            self.flush("ai")
            tx.cancel()
            await asyncio.gather(tx, return_exceptions=True)
            if is_phone:
                await asyncio.get_running_loop().run_in_executor(None, call.hangup)   # 전화부터 끊고 결과를 매긴다
                self.hung_up = True
            if call.outcome == "timeout":
                call.outcome, call.summary = await asyncio.get_running_loop().run_in_executor(None, self._verdict_after_hangup, not hung)
                call.emit("판정", f"{'끊긴 통화' if hung else '시간 초과'} {call.outcome}")
            try:
                await self.send({"type": "session.close"})
                await asyncio.wait_for(self.closed.wait(), 5)
            except Exception:  # noqa: BLE001
                pass
            rx.cancel()
            await asyncio.gather(rx, return_exceptions=True)

    def _silence(self):
        """상대가 끊으면 이미 쌓아 둔 AI 음성(수 초 분량)까지 즉시 버리고 재생 장치를 닫는다."""
        self.cut = True
        self.held.clear()
        for q in (self.out_q, self.mon_q):
            while q is not None and not q.empty():
                try:
                    q.get_nowait()
                except queue.Empty:
                    break
        for p in (self.out, self.mon):
            try:
                os.killpg(p.pid, 15)
            except Exception:  # noqa: BLE001
                pass

    def _stop_source(self):
        try:
            os.killpg(self.src.pid, 15)
        except Exception:  # noqa: BLE001
            pass

    def cleanup(self):
        self.cut = True
        self.out_q.put(None)
        self._stop_source()
        if self.mon:
            self.mon_q.put(None)
            try:
                os.killpg(self.mon.pid, 15)
            except Exception:  # noqa: BLE001
                pass
        try:
            os.killpg(self.out.pid, 15)
        except Exception:  # noqa: BLE001
            pass
        for p in (self.src, self.out, self.mon):
            if p is not None:
                try:
                    p.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    p.kill(); p.wait(timeout=2)
                for stream in (p.stdin, p.stdout):
                    if stream is not None:
                        stream.close()
        for stream in (self.rec_rx, self.rec_tx):
            if stream is not None:
                stream.close()
        if self.rec_rx is not None:
            self._mix_recording()

    def _mix_recording(self):
        """상대(.rx.pcm, 왼쪽)와 AI(.tx.pcm, 오른쪽)를 스테레오 m4a 한 파일로 합치고 원본 pcm은 지운다. 기록(.md)에 파일 위치를 남긴다."""
        rx, tx, out = self.record + ".rx.pcm", self.record + ".tx.pcm", self.record + ".m4a"
        try:
            sizes = [os.path.getsize(p) for p in (rx, tx)]
            for p, n in zip((rx, tx), sizes):      # 두 줄 길이를 맞춰야 긴 쪽 끝까지 합쳐진다
                if n < max(sizes):
                    with open(p, "ab") as f:
                        f.write(bytes(max(sizes) - n))
            raw = ["-f", "s16le", "-ar", str(RATE), "-ac", "1"]
            r = subprocess.run(["ffmpeg", "-y", "-v", "error", *raw, "-i", rx, *raw, "-i", tx, "-filter_complex", "[0][1]join=inputs=2:channel_layout=stereo", "-c:a", "aac", "-b:a", "64k", out],
                               capture_output=True, timeout=60)
            if r.returncode == 0 and os.path.getsize(out) > 0:
                os.remove(rx); os.remove(tx)
                self.call.emit("녹음", os.path.abspath(out))
            else:
                self.call.emit("오류", f"녹음 합치기 실패 {r.stderr.decode(errors='ignore')[:100]}")
        except Exception as e:  # noqa: BLE001
            self.call.emit("오류", f"녹음 합치기 {repr(e)[:100]}")


def ensure_voice(call, cfg, cfg_path, api_key, voice, lang="ko"):
    """커스텀 음성은 API 프로젝트별로 저장된다. 키를 바꿔 음성이 없으면 같은 설명문으로 다시 만들어 설정에 저장한다."""
    hdr = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    try:
        urllib.request.urlopen(urllib.request.Request(f"https://api.openai.com/v1/audio/voices/{voice}", headers=hdr), timeout=15)
        return voice
    except urllib.error.HTTPError as e:
        if e.code != 404:
            return voice
    except OSError:
        return voice
    vkey = "voice" if lang == "ko" else f"voice_{lang}"
    pkey = "voice_prompt" if lang == "ko" else f"voice_prompt_{lang}"
    vname = {"ko": "ko_m_seoul", "en": "en_m_custom", "th": "th_m_bangkok"}.get(lang, f"{lang}_custom")
    try:
        body = json.dumps({"type": "prompt", "name": vname, "prompt": cfg.get(pkey, "")}).encode()
        new = json.load(urllib.request.urlopen(urllib.request.Request("https://api.openai.com/v1/audio/voices", data=body, headers=hdr), timeout=120))["id"]
    except Exception as e:  # noqa: BLE001
        raise RuntimeError("설정한 음성을 만들지 못했어요. 음성을 임의로 바꾸지 않습니다") from e
    saved = json.load(open(cfg_path)) if os.path.exists(cfg_path) else {}
    spec = cfg.get(vkey) or "live:gpt-live-1:cedar"
    saved[vkey] = f"live:{spec.split(':')[1]}:{new}"
    json.dump(saved, open(cfg_path, "w"), ensure_ascii=False, indent=2)
    call.emit("음성", f"이 API 프로젝트에 음성이 없어 새로 만들었어요 ({new})")
    return new


HELLO_STYLES = ["밝고 가볍게", "조금 천천히, 들리는지 확인하듯", "또렷하게, 끝을 조금 더 올려서"]   # 같은 녹음이 되풀이되면 기계 티가 난다


async def _record_hello(api_key, model, voice, voice_prompt, style):
    """"여보세요?" 한마디만 시키는 짧은 세션. 글자가 정확히 맞을 때만 앞뒤 무음을 잘라 돌려준다."""
    said, pcm, last = "", b"", 0.0
    start = {"type": "session.start", "session": {"model": model, "instructions": voice_prompt + f"\n너는 전화를 건 사람이다. 세션이 시작되면 곧바로 {style} {HELLO} 한마디만 하고 아무 말도 하지 않는다.",
             "input": [{"type": "message", "role": "developer", "content": [{"type": "input_text", "text": f"지금 바로 한국어로 {style} {HELLO} 라고만 말하고 멈춘다."}]}],
             "audio": {"format": {"type": "audio/pcm", "rate": RATE}, "output": {"voice": {"id": voice} if voice.startswith("voice_") else voice}}}}
    async with websockets.connect(URL, additional_headers={"Authorization": f"Bearer {api_key}"}, max_size=None) as ws:
        await ws.send(json.dumps(start))
        started, t0 = False, time.time()
        while time.time() - t0 < 8 and not (last and time.time() - last > 0.8):
            if started:
                await ws.send(json.dumps({"type": "session.input_audio.append", "audio": base64.b64encode(bytes(CHUNK)).decode()}))
            try:
                j = json.loads(await asyncio.wait_for(ws.recv(), 0.05))
            except asyncio.TimeoutError:
                continue
            t = j.get("type")
            if t == "session.started":
                started = True
            elif t == "session.output_transcript.delta":
                said += j.get("delta", "")
            elif t == "session.output_audio.delta":
                b = base64.b64decode(j["delta"]); pcm += b
                if loud(b):
                    last = time.time()
            elif t == "error":
                raise RuntimeError(json.dumps(j.get("error", j), ensure_ascii=False)[:200])
        await ws.send(json.dumps({"type": "session.close"}))
    if re.sub(r"[^가-힣]", "", said) != "여보세요":
        return b""
    step = RATE // 50 * 2                      # 20ms
    on = [i for i in range(0, len(pcm), step) if loud(pcm[i:i + step])]
    return pcm[max(0, on[0] - step):on[-1] + step * 5] if on else b""


async def _record_line(api_key, model, voice, voice_prompt, text):
    """문장 하나를 통화 목소리로 녹음한다. 모델이 말을 보태거나 바꾸면 버린다(빈 값)."""
    said, pcm, last, t0 = "", b"", 0.0, time.time()
    start = {"type": "session.start", "session": {"model": model, "instructions": voice_prompt + "\n너는 전화를 건 사람이다. 시키는 문장을 글자 그대로 한 번만 자연스럽게 말하고 멈춘다. 아무것도 덧붙이지 않는다.",
             "input": [{"type": "message", "role": "developer", "content": [{"type": "input_text", "text": f"지금 바로 이 문장만 그대로 말하고 멈춘다: {text}"}]}],
             "audio": {"format": {"type": "audio/pcm", "rate": RATE}, "output": {"voice": {"id": voice} if voice.startswith("voice_") else voice}}}}
    async with websockets.connect(URL, additional_headers={"Authorization": f"Bearer {api_key}"}, max_size=None) as ws:
        await ws.send(json.dumps(start))
        started = False
        while time.time() - t0 < 25 and not (last and time.time() - last > 0.9):
            if started:
                await ws.send(json.dumps({"type": "session.input_audio.append", "audio": base64.b64encode(bytes(CHUNK)).decode()}))
            try:
                j = json.loads(await asyncio.wait_for(ws.recv(), 0.05))
            except asyncio.TimeoutError:
                continue
            t = j.get("type")
            if t == "session.started":
                started = True
            elif t == "session.output_transcript.delta":
                said += j.get("delta", "")
            elif t == "session.output_audio.delta":
                b = base64.b64decode(j["delta"]); pcm += b
                if loud(b):
                    last = time.time()
            elif t == "error":
                raise RuntimeError(json.dumps(j.get("error", j), ensure_ascii=False)[:200])
        await ws.send(json.dumps({"type": "session.close"}))
    bare = lambda x: re.sub(r"[\W_]", "", x).lower()
    if not said or difflib.SequenceMatcher(None, bare(said), bare(text), autojunk=False).ratio() < 0.9 or abs(len(bare(said)) - len(bare(text))) > max(3, len(bare(text)) * 0.1):
        return b""
    step = RATE // 50 * 2
    on = [i for i in range(0, len(pcm), step) if loud(pcm[i:i + step])]
    return pcm[max(0, on[0] - step):on[-1] + step * 5] if on else b""


OPENER = """전화를 건 AI가 상대에게 할 첫 문장을 만든다. 상대는 방금 "여보세요"나 상호를 말했다. 문장만 쓴다.
- 언어: {lang}. {greet} 뒤에 바로 용건을 이어 한두 문장, 말로 6초 안에. 물어볼 것이 여럿이면 첫 번째 것만 묻는다.
- 용건에 있는 사실만 쓴다. 인사·AI라는 소개·이름·연락처를 더 붙이지 않는다. 진행 지시("끝나면 끊어라", "상담원에게 연결해", "몇 번을 눌러" 등)는 말하지 않는다. 상담원 연결이 필요했다면 이미 연결된 상담원에게 하는 말로 쓴다. 존댓말, 전화 말투.
- 숫자는 소리 나는 대로 글자로 쓴다(일곱 시, 두 명).
용건: {task}"""


def prepare_hold(call, s, api_key, model, voice, voice_prompt, folder):
    """찾는 동안 틀 두 마디를 목소리마다 한 번만 녹음해 둔다. 못 만들면 그 말 없이 기다린다."""
    paths = [os.path.join(folder, f"hold_{s.lang}_{voice}_{i}.pcm") for i in range(2)]

    async def make(path, text):
        for _ in range(4):
            b = await _record_line(api_key, model, voice, voice_prompt, text)
            if b:
                with open(path + ".tmp", "wb") as f:
                    f.write(b)
                return os.replace(path + ".tmp", path)

    async def make_all():
        await asyncio.gather(*(make(p, t) for p, t in zip(paths, HOLD.get(s.lang, HOLD["ko"])) if not os.path.exists(p)), return_exceptions=True)
    try:
        asyncio.run(make_all())
        s.hold = [open(p, "rb").read() if os.path.exists(p) else b"" for p in paths]
    except Exception as e:  # noqa: BLE001
        call.emit("오류", f"기다림 음성 준비 {repr(e)[:80]}")


def prepare_opener(call, s, llm, api_key, model, voice, voice_prompt):
    """거는 동안 첫마디를 만들어 둔다. 실패하면 비워 두고, 음성 모델이 예전처럼 직접 말한다."""
    lang, name = s.lang, {"en": "영어", "th": "태국어(남성 존댓말 ครับ)"}.get(s.lang, "한국어")
    greet = {"en": "Hello, ", "th": "สวัสดีครับ "}.get(lang, "안녕하세요, ") + call.owner["intro"]
    try:
        r = llm("chat/completions", {"model": s.backend, "reasoning_effort": "none", "messages": [{"role": "user", "content": OPENER.format(lang=name, greet=f'"{greet.strip()}"', task=call.a.task)}]})
        text = r["choices"][0]["message"]["content"].strip().strip('"“”').replace("\n", " ")
        if lang == "ko":
            text = koread.read(text)
        if not 5 <= len(text) <= 200:
            return

        async def race():                          # 셋 중 하나꼴로 말을 보태므로 둘을 함께 녹음해 먼저 맞은 것을 쓴다
            for _ in range(2):
                jobs = [asyncio.create_task(_record_line(api_key, model, voice, voice_prompt, text)) for _ in range(2)]
                for f in asyncio.as_completed(jobs):
                    b = await f
                    if b:
                        [j.cancel() for j in jobs]
                        return b
            return b""
        b = asyncio.run(race())
        if b and not call.done.is_set():
            s.opener_text, s.opener = text, b
            call.emit("음성", f"첫마디 준비됨({len(b) / (RATE * 2):.1f}초): {text}")
    except Exception as e:  # noqa: BLE001
        call.emit("오류", f"첫마디 준비 {repr(e)[:100]}")


def ensure_hello(call, api_key, model, voice, voice_prompt, folder):
    """받자마자 틀 "여보세요?" 셋을 통화와 같은 목소리로 한 번 만들어 저장해 둔다. 하나도 못 만들면 빈 목록(예전처럼 상대 첫마디를 기다린다)."""
    paths = [os.path.join(folder, f"hello_{voice}_{i}.pcm") for i in range(len(HELLO_STYLES))]

    async def make(path, style):
        for _ in range(4):
            try:
                b = await _record_hello(api_key, model, voice, voice_prompt, style)
            except Exception as e:  # noqa: BLE001
                call.emit("오류", f"첫인사 음성 {repr(e)[:120]}"); continue
            if b:
                open(path, "wb").write(b)
                return

    async def make_all(todo):
        await asyncio.gather(*(make(p, st) for p, st in todo))

    todo = [(p, st) for p, st in zip(paths, HELLO_STYLES) if not os.path.exists(p)]
    if todo:
        call.emit("음성", "처음이라 '여보세요?' 음성을 만들어요 (10초쯤)")
        asyncio.run(make_all(todo))
    out = [open(p, "rb").read() for p in paths if os.path.exists(p)]
    if not out:
        call.emit("오류", "첫인사 음성을 못 만들어 상대 첫마디를 기다려요")
    return out


def run_call(call, a, cfg, api_key, llm, arsear, finish, cfg_path):
    """연습이면 마이크·스피커, 전화면 통화 소리 탭·BlackHole을 연결해 GPT-Live 세션을 돌린다."""
    if call.done.is_set():
        return finish(call, call.outcome, call.summary)
    lang = getattr(call, "lang", "ko") or "ko"
    voice_spec = {"en": cfg.get("voice_en") or "live:gpt-live-1:cedar",
                  "th": cfg.get("voice_th") or "live:gpt-live-1:cedar"}.get(lang, cfg.get("voice") or "live:gpt-live-1:cedar")
    _, model, voice = voice_spec.split(":")
    voice_prompt = {"en": cfg.get("voice_prompt_en", ""),
                    "th": cfg.get("voice_prompt_th", "")}.get(lang, cfg.get("voice_prompt", ""))
    backend = cfg["llm"].partition(":")[2] or "gpt-6-luna"
    if voice.startswith("voice_"):
        try:
            voice = ensure_voice(call, cfg, cfg_path, api_key, voice, lang=lang)
        except Exception as e:
            call.emit("오류", f"음성 준비 실패: {e}")
            return finish(call, "failed", "설정한 음성을 준비하지 못했어요")
    if call.done.is_set():
        return finish(call, call.outcome, call.summary)
    s = Session(call, api_key, model, voice, backend, [], {}, [], False, llm)
    if not a.practice and cfg.get("gate", True) and cfg.get("opener", False):
        threading.Thread(target=prepare_opener, args=(call, s, llm, api_key, model, voice, voice_prompt), daemon=True).start()   # 발신음이 울리는 동안 끝난다
    if not a.practice and cfg.get("gate", True):
        threading.Thread(target=prepare_hold, args=(call, s, api_key, model, voice, voice_prompt, os.path.dirname(cfg_path)), daemon=True).start()
    if a.practice:
        mic = ["-t", "coreaudio", cfg["mic"]] if cfg.get("mic") else ["-d"]
        src = ["sox", "-q", "-V1", *mic, "-r", str(RATE), "-c", "1", "-b", "16", "-e", "signed", "-t", "raw", "-"]
        out = ["sox", "-q", "--buffer", "4096", *RAW, "-", "-r", str(cfg.get("out_rate", 48000)), "-d"]   # 스피커 장치 샘플레이트로 맞춘다
        env = os.environ.copy()
        echo = not cfg.get("headphones")
    else:
        mobile = lang == "ko" and call.num.startswith("01")     # 한국 휴대폰만 받자마자 "여보세요?" (유선·080·영어 통화는 상대 첫마디 대기)
        hello = ensure_hello(call, api_key, model, voice, voice_prompt, os.path.dirname(cfg_path)) if mobile else []
        watch = phone.watch_connect()
        atexit.register(watch.stop)            # 중간에 끝나도 로그 감시가 남지 않게
        if not watch:
            call.emit("오류", "전화 연결 순간을 알 수 없어 상대 첫마디를 기다려요"); hello = []
        ok, msg = phone.set_mic(PHONE_MIC); call.emit("마이크", msg)
        if not ok:
            return finish(call, "failed", "전화 앱 마이크 설정 실패")
        src = [arsear, str(int(getattr(call, "max_call", MAX_CALL)) + 60), "TAP", "PCMOUT"]
        out = ["sox", "-q", "--buffer", "1024", *RAW, "-", "-t", "coreaudio", SPEAK_DEV]
        env = {**os.environ, "AICALL_RATE": str(RATE), "AICALL_HEAR": "1" if cfg.get("monitor") else "0"}   # 끄면 상대 목소리도 스피커로 안 나간다
        echo = False                           # 통화 소리 탭에는 내 목소리가 섞이지 않는다
        if call.done.is_set():
            phone.set_mic("시스템 설정값 사용")
            return finish(call, call.outcome, call.summary)
        ok, msg = phone.dial(call.num); call.emit("발신", msg)
        if not ok:
            phone.set_mic("시스템 설정값 사용")
            return finish(call, "failed", f"발신 실패: {msg[:80]}")
    s.src_cmd, s.src_env, s.out_cmd, s.echo_gate, s.prebuffer = src, env, out, echo, 0.2 if echo else 0.0
    s.voice_prompt = voice_prompt
    s.gate = not a.practice and cfg.get("gate", True)
    s.record = call.logp[:-3] if cfg.get("record") else None
    if not a.practice:                        # 연습은 이미 스피커로 나온다. 통화는 늘 열어 두고 앱 단추(mon_on)로 켜고 끈다
        s.monitor = ["sox", "-q", "--buffer", "4096", *RAW, "-", "-r", str(cfg.get("out_rate", 48000)), "-d"]
        s.mon_on = bool(cfg.get("monitor"))
        s.watch, s.hello = watch, hello
    call.live_session = s                     # 앱 스피커 단추가 이 세션의 mon_on을 바꾼다 (call.live는 받아쓰기 중간 글자라 다른 이름)
    try:
        asyncio.run(s.run(not a.practice))
    except Exception as e:  # noqa: BLE001
        call.emit("오류", f"세션 {repr(e)[:160]}")
        if call.outcome == "timeout":
            call.outcome, call.summary = "failed", "음성 세션 오류"
    finally:
        try:                                   # 하나가 실패해도 나머지 정리는 끝까지 한다
            if not a.practice:
                try:
                    if not s.hung_up:
                        call.hangup()
                finally:
                    phone.set_mic("시스템 설정값 사용")
        finally:
            s.cleanup()
    return finish(call, call.outcome, call.summary)
