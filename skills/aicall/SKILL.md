---
name: aicall
description: Place a phone call from the user's own iPhone number through the AICall Mac app — opt out of marketing texts on a 080 line, work through a phone menu, book a table, ask opening hours. Use for "/aicall", "전화해 줘", "수신거부해 줘", "예약 전화", "call this number".
---

# aicall

AICall dials through the Mac's Phone app, so the call goes out on the user's own number. The app talks and presses keys by itself. Your job is to start the call, answer questions while it runs, and report the result.

Setup, settings and file locations: https://github.com/gyujeongion/aicall (`AGENTS.md`, also at `~/.local/share/aicall/AGENTS.md`).

## Before calling

1. A call needs a number (or a contact name) and a task, both from the user. If either is missing, ask. Never call a number the user did not give or confirm.
2. Run `aicall doctor`. If `aicall` is not found, try `/opt/homebrew/bin/aicall`. If something is missing, follow `AGENTS.md` first. The doctor does not check permissions: if a call cannot dial or hears nothing, ask the user to check System Settings → Privacy & Security for *AI 통화* (or *AICall*).

## Call

```bash
aicall call 0801234567 "광고 문자 수신거부 등록. 문자를 보낸 번호는 01012345678. 등록 완료 안내를 들으면 끝내." --until-question
aicall call 0212345678 "토요일 저녁 7시에 두 명 예약. 안 되면 끝내." --brief "8시도 괜찮음" --until-question
```

- A call lasts up to 5 minutes by default. Use a command timeout above 6 minutes, or run it in the background.
- Write the task in the user's language, with the facts the call needs. Say when to stop.
- **Marketing text opt-out:** some 080 menus ask for the number that sent the text. Get it from the user before calling and put it in the task. The user's own number comes from settings.
- `--brief` is for facts the AI may say aloud. Leave out anything the other side should not hear, such as a maximum budget.

## During the call

- **Exit code 3** means the AI needs an answer and someone is waiting. Reply within 35 seconds: `aicall answer "<one sentence>" --id <id>`, then `aicall follow --until-question`. If you do not know, answer that you will check and call back. Do not guess.
- **`넘겨받기` event:** the menu wants private data. Tell the user to type it on the iPhone. Run `aicall resume` only after they say they are done.
- `aicall end needs_user "<reason>"` hangs up.

## After the call

- `aicall status` gives the result and the transcript path. Report what the other side actually said.
- Say something is registered or booked only if the other side confirmed it. A finished call is not proof.
- If it failed, say why and ask before calling again.

## Limits

- Resident ID, birth date, card, account numbers and passwords: never put them in the task, brief or an answer.
- No payments, deposits or contracts.
- One call at a time, for the user's own errands. No bulk or marketing calls.
