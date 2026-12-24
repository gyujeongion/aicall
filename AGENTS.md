# AGENTS.md — setting up and extending AICall

Instructions for a coding agent (Claude Code, Codex, …) helping a user install, configure or extend AICall.

## Install and verify

0. Check the iPhone is linked: iPhone Settings → Apps → Phone → Calls on Other Devices → this Mac on; Mac Phone app settings → Calls from iPhone on. The Mac must be in Korean (`aicall doctor` checks). Full Korean guide: `docs/setup-ko.md`.
1. Run the installer: `curl -fsSL https://raw.githubusercontent.com/gyujeongion/aicall/main/install.sh | zsh`
   Allow at least 10 minutes. It needs the user's Mac password once (to install the audio device). Without a terminal it opens a macOS password window; tell the user to expect it and let them type it.
   It also installs the `/aicall` skill (`skills/aicall/SKILL.md`) into `~/.claude/skills` and, for Codex, `~/.agents/skills`. An existing skill with the same name is kept.
2. Run `aicall doctor`. Each `✗` line prints the command that fixes it. Repeat until it says ready.
   `aicall doctor --json` gives the same list as `[{id, name, ok, fix}]`.
3. Have the user enter the OpenAI key, name and number on the app's first-run screen, so the key stays out of the chat. Or save them from the terminal; ask for each value, never invent one:
   `aicall setup --key <OpenAI key> --name <name to introduce them by> --phone <their number>`
   The number may be in any format (`01012345678`, `+82 10 …`); it is stored as digits.
4. Permissions can only be granted by the user, in System Settings → Privacy & Security:
   `aicall doctor` does not check these. **Accessibility** (macOS 27: *Device Control & Data Access*), **Screen & System Audio Recording** (system audio only) and **Microphone** for *AICall*. **Contacts** is optional (call by name).
5. Smoke test without a phone call: `aicall call 0 "say hello" --practice --follow` (uses the Mac mic and speakers).
6. Tell the user to start a new session, then call with `/aicall <number> <task>` (Codex: `$aicall`).

Where things live:

| What | Path |
|---|---|
| API keys | `~/.config/aicall/.env` (`OPENAI_API_KEY=…`), mode 600 |
| Settings | `~/Library/Application Support/AICall/config.json` |
| Call transcripts / recordings | `~/Library/Application Support/AICall/calls/` |
| Source (installer) | `~/.local/share/aicall` |
| Python env | `~/.config/aicall/venv` |
| Local signing keychain | `~/.config/aicall/signing/` — a self-signed identity made on first build so permissions survive rebuilds |

## Calling by name

`aicall call <name> "<task>"` and `aicall contacts <name>` search the Mac's Contacts through the app (only the app holds the Contacts permission). A call goes ahead only when the name narrows to one number — for one person with several numbers, their single mobile number. Otherwise it returns the candidates; pick one and call by number. Contact names stay on the Mac; they are not sent to the voice model.

## Answering questions mid-call

Place calls with `--until-question` (or MCP `call_start` + `call_events`). When the AI needs something it cannot find in the task, `--brief` or on the web, a `답필요` ("answer needed") event arrives with a question id and the CLI exits with code 3. The other person is waiting, so reply within 35 seconds: `aicall answer "<one sentence>" --id <id>` (MCP `call_answer`), then `aicall follow --until-question` again. If only the user can decide, ask them or answer that you will check and call back; never guess. Put likely answers in `--brief` up front, but only things the other side may hear.

After a `넘겨받기` (handoff) event the AI has stopped listening so the user can type private data. Run `aicall resume` (MCP `call_resume`) only when the user says they are done.

## Settings (`config.json`)

| Key | Default | Meaning |
|---|---|---|
| `owner_name`, `owner_phone` | — | Who the AI calls for; used in prompts and to confirm "is this your number?" menus |
| `voice` | `live:gpt-live-1:voice_new` | Realtime voice model and voice. `voice_new` creates a voice from `voice_prompt` on first use |
| `voice_prompt` | Korean male voice description | Voice description for the custom voice |
| `llm` | `openai:gpt-6-luna` | Judge model that handles phone menus and decides when a call is done |
| `introduce` | `true` | Open with "I'm an AI calling on behalf of …". `false` goes straight to the point; asked, the AI still says what it is. Check local AI-voice disclosure rules before turning it off (`aicall config --introduce off`) |
| `opener` | `false` | Experimental. `true` records the first sentence while the phone is ringing and plays it about 0.3 s after the other side stops talking, instead of about 1.3 s. Not yet checked on real calls (`aicall config --opener on`) |
| `max_minutes` | `5` | Call limit, 1-30 (`aicall config --max-minutes`) |
| `voice_en`, `voice_th`, `owner_name_en`, `owner_phone_en`, … | — | Per-language voice, name and callback number |
| `monitor` | `false` | Play call audio (both sides) on the Mac speakers. Off = transcript only |
| `record` | `false` | Keep a stereo `.m4a` per call |
| `stt`, `tts` | `deepgram`, `say:Yuna` | Only used by the older `--brain external` path, not by normal calls |

`aicall config --llm openai:<model>` changes the judge model.

## Voice providers

Normal calls use **GPT-Live**, a realtime speech-to-speech model (`live.py`). Keep it as the default: one model hears and speaks, so replies start in about a second. A speech-to-text → LLM → text-to-speech chain adds roughly 1–2 s per turn on a live call.

If the user still wants another provider, these are the seams:

- **Realtime voice session** — `live.py`, class `Session`: `run()` opens the websocket and streams 24 kHz mono PCM in (`tx`) and out (`rx` → `_route` → `_play`). A different realtime provider replaces `run`/`rx`/`tx`; the gate logic (`line()`, `_utterance`, `_release`) stays.
- **Phone-menu judge** — `agent.py`, `Call.decide` and `openai()`: an OpenAI-compatible chat-completions call with tool calling. Any compatible endpoint works by changing `openai()`'s host.
- **Legacy STT/TTS** — `arsear.swift` (Deepgram streaming) and `Call.say` in `agent.py` (`say:` macOS voices or `openai:` TTS).

Run `python3 tests/test_live_gate.py`, `tests/test_koread.py` and `tests/test_offline.py` after any change.

## Reading numbers aloud

`koread.read()` turns digits in the task into the words a Korean speaker would say (`19시` → 저녁 일곱 시, `2~3명` → 두세 명, `35,000원` → 삼만 오천 원). Add a failing example to `tests/test_koread.py` before changing a rule.

## Language

Korean, English and Thai are supported; `lang_for()` in `agent.py` (and `langFor` in the app) picks one from the number. The Korean prompts are the reference: `SYSTEM` and `HYBRID` in `agent.py`, `INSTRUCTIONS` in `live.py`. The person/menu keyword lists (`ARS_WORDS`, `UNANSWERED`, `KEYPAD_CUE`, `NOT_PERSON`) are at the top of `live.py`. Translate both together, and add phone-menu transcripts in the new language to `tests/test_offline.py`.

## Rules the code enforces — keep them

- The AI never speaks or types resident ID, birth date, card/account numbers or passwords; it hands off to the user.
- No payments or commitments; off-script ends as `needs_user`.
- Calls only from the user's own line; no caller-ID spoofing.
