# Whisplay Voice Chatbot on Hailo-10H — Conversation Log

> Build session for an on-device voice chatbot running on a Raspberry Pi 5 with the Hailo AI Hat+ 2 (Hailo-10H NPU) and a PiSugar Whisplay HAT (WM8960 audio codec, 240×280 LCD, RGB LED, single button).

---

## 1. User's request

> "i am running on a raspberry pi 5 with the hailo ai hat+2 installed. I also have installed the PiSugar Whisplay board to give audio i/o. can you do some research and help me build a ai chatbot that uses the Hailo hat+2 LLM."

---

## 2. Hardware / software state discovered

A first sweep of the Pi revealed an unusually well-prepared starting point — most of the heavy lifting was already done.

### Hailo-10H side
- Device detected: `0001:01:00.0  Co-processor: Hailo Technologies Ltd. Hailo-10H AI Processor`
- `/dev/hailo0` present, kernel module `hailo1x` loaded
- **HailoRT 5.2.0** installed (`hailortcli --version` reports `HailoRT-CLI version 5.2.0`)
- Models already on disk in `/usr/local/hailo/resources/models/hailo10h/`:
  - `Qwen2.5-1.5B-Instruct.hef` (LLM)
  - `Whisper-Base.hef` (STT)
  - plus VLM, OCR, YOLO, depth etc. — not needed for this build
- `hailo-apps` repo at `/home/dom/hailo-apps-APC-Hailo10h-Hat+2-2026/`
  - venv `venv_hailo_apps` (Python 3.13.5)
  - editable install of `hailo-apps 25.12.0`
  - bundled Piper TTS voice model `local_resources/piper_models/en_US-amy-low.onnx`
  - reference voice loop: `hailo_apps/python/gen_ai_apps/voice_assistant/voice_assistant.py` — already does Whisper STT → Qwen LLM → Piper TTS with sentence-chunked streaming + interruption.

### Whisplay side
- `/home/dom/Whisplay/Driver/WhisPlay.py` — single-class driver `WhisPlayBoard`:
  - LCD: 240×280 RGB565 over SPI, ST7789-style
  - Single button, polled at 10 ms (driver invokes user callbacks inline on its own thread)
  - RGB LED (software PWM on GPIO 22/18/16)
  - Backlight control on GPIO 15
  - **No audio API** — relies on ALSA / sounddevice directly
- WM8960 audio codec is live on ALSA `card 2: wm8960soundcard` (mic + speaker both working)

### Prior user code
- `/home/dom/pillama.py` — a streaming chat CLI for the `hailo-ollama` HTTP API. Text-only, no Whisplay integration. Useful as confirmation of intent (the user wants on-device LLM chat) but not as a starting point.

---

## 3. Design decisions

Three choices were put to the user; all three landed on the recommended option.

| Question | Choice |
|---|---|
| Mic UX | **Hold-to-talk** (push-to-talk). Long-press ≥1.5 s clears chat context. Tap during reply = interrupt + new turn. |
| LLM API | **Direct Hailo Python API** (in-process `LLM(vdevice, hef)`) rather than `hailo-ollama` HTTP. Lower latency and the streaming-with-TTS-while-generating plumbing already exists in `voice_assistant.py`. |
| Project location | **New `/home/dom/whisplay-chatbot/`** — keeps both upstream repos untouched; bridges them via `PYTHONPATH`. |

Architectural strategy: **fork `voice_assistant.py` and substitute its keyboard-driven `VoiceInteractionManager` with a Whisplay-driven manager.** Reuse every AI component (`SpeechToTextProcessor`, `LLM`, `TextToSpeechProcessor`, `streaming.generate_and_stream_response`) verbatim. Add a small Pillow-backed UI module for the LCD + RGB LED.

---

## 4. Files created (`/home/dom/whisplay-chatbot/`)

```
chatbot.py                  # entry point; mirrors voice_assistant.py
whisplay_ui.py              # LCD/RGB UI (Pillow → RGB565) on a coalesced 12 Hz flush thread
whisplay_interaction.py     # button-driven replacement for VoiceInteractionManager
run.sh                      # sources setup_env.sh + sets PYTHONPATH + execs chatbot.py
```

### `chatbot.py`
- `WhisplayChatbotApp.__init__` wraps VDevice / S2T / LLM / TTS init in `redirect_stderr(StringIO())` to swallow ALSA spam (matches upstream).
- Uses `SHARED_VDEVICE_GROUP_ID` so the Hailo VDevice can be shared if other apps run.
- Resolves the LLM `.hef` via `resolve_hef_path(VOICE_ASSISTANT_MODEL_NAME, VOICE_ASSISTANT_APP, HAILO10H_ARCH)`.
- TTS is optional: `PiperModelNotFoundError` falls back to text-only.
- The streaming token callback updates the LCD via `ui.set_streaming_text(...)` AND queues sentence chunks to TTS via `tts.chunk_and_queue(...)` — so the LCD scrolls and the speaker speaks at the same time.

### `whisplay_interaction.py`
- Drop-in replacement for `VoiceInteractionManager`. Same constructor signature plus `ui` and `board` kwargs. VAD args are accepted but ignored in v1.
- `_on_button_press` — captures `time.monotonic()`, starts recording. If TTS is currently speaking, calls `on_processing_start()` first (which interrupts TTS) and starts a fresh recording.
- `_on_button_release` — computes hold duration. If ≥1.5 s, cancels the in-flight recording and calls `on_clear_context()`. Otherwise stops recording and dispatches `on_audio_ready(audio)` onto a daemon worker thread (so the AI work doesn't block the Whisplay poll thread).
- `restart_after_tts()` blocks on `tts.wait_for_completion()` then sets UI back to idle. Does NOT auto-start recording (PTT design).
- All state mutations behind a single `threading.Lock`.

### `whisplay_ui.py`
- `WhisplayUI(board)` owns one persistent 240×280 RGB Pillow image and a daemon flush thread.
- Redraws are coalesced to ~12 Hz (80 ms debounce) — per-token redraws would saturate SPI.
- Public API: `set_state(state)`, `set_caption(text)`, `set_streaming_text(text)`, `flash_caption(text, ms)`, `shutdown()`.
- States: `idle / listening / thinking / speaking / error` — each maps to a header bar color, body background tint, and RGB LED color via `board.set_rgb_fade(...)`.
- Render path: Pillow → NumPy → RGB565 (bit shifts) → big-endian uint16 (`.astype(">u2")`) → `board.draw_image(0, 0, 240, 280, bytes)`.
- Greedy word-wrap helper handles long tokens by hard-breaking.

### `run.sh`
```bash
#!/usr/bin/env bash
set -euo pipefail
HAILO_APPS_DIR="/home/dom/hailo-apps-APC-Hailo10h-Hat+2-2026"
WHISPLAY_DRIVER_DIR="/home/dom/Whisplay/Driver"
PROJECT_DIR="/home/dom/whisplay-chatbot"

source "${HAILO_APPS_DIR}/setup_env.sh"   # kernel gate, .env, venv activation
export PYTHONPATH="${PROJECT_DIR}:${WHISPLAY_DRIVER_DIR}:${PYTHONPATH:-}"
exec python "${PROJECT_DIR}/chatbot.py" "$@"
```

---

## 5. Smoke-test sequence

```bash
# (a) Whisplay hardware standalone
cd /home/dom/Whisplay/example
bash run_test.sh        # button + LCD + RGB
bash mic_test.sh        # WM8960 record/play

# (b) Hailo voice loop standalone (keyboard-driven reference)
cd /home/dom/hailo-apps-APC-Hailo10h-Hat+2-2026
source setup_env.sh
python -m hailo_apps.python.gen_ai_apps.voice_assistant.voice_assistant

# (c) Run the Whisplay chatbot
bash /home/dom/whisplay-chatbot/run.sh
```

In-app exercise:
1. **PTT round-trip** — hold → "Hello" → release. LCD: idle → listening → thinking → speaking → idle. LED: blue → red → amber → cyan → blue. TTS plays.
2. **Long-press clears context** — hold ≥1.5 s with no speech, release. "Context cleared" flashes; next turn has no memory.
3. **Tap during TTS interrupts** — ask for a long answer; mid-reply tap+release. TTS cuts; new recording begins.
4. **Ctrl+C clean shutdown** — no traceback.

---

## 6. Issues hit and fixed during the session

### Issue 1 — venv missing the `[gen-ai]` extras

`python -m hailo_apps.python.gen_ai_apps.voice_assistant.voice_assistant` failed with:

```
❌ MISSING REQUIRED DEPENDENCIES
  • sounddevice
```

**Fix**: install the gen-ai extras into the existing venv. Note that `pip` itself doesn't work as a script in this venv because the shebang at the top points to a stale path (`/home/dom/hailo-apps/venv_hailo_apps/bin/python3`) — the venv was created before the directory was renamed to `-APC-Hailo10h-Hat+2-2026`. `python -m pip` works regardless of shebangs:

```bash
/home/dom/hailo-apps-APC-Hailo10h-Hat+2-2026/venv_hailo_apps/bin/python \
    -m pip install -e ".[gen-ai]"
```

This installed `sounddevice 0.5.1`, `piper-tts 1.4.1`, `PyAudio 0.2.14`, `webrtcvad-wheels 2.0.14`.

### Issue 2 — Hailo SoC firmware version mismatch

`VDevice(params)` and `hailortcli fw-control identify` both fail with:

```
[HailoRT] [error] Ioctl HAILO_SOC_CONNECT failed with 22.
[HailoRT] [error] CHECK_SUCCESS failed with status=HAILO_DRIVER_OPERATION_FAILED(36) - Failed soc_connect
```

`dmesg | grep hailo` shows the real cause:

```
hailo1x: Mismatch Driver version  pcie driver 5:2:0   pci_ep driver 5:1:1
hailo1x: hailo_soc_get_driver_info has failed with err -22
hailo1x: driver_compatible is false
```

The host PCIe driver is HailoRT 5.2.0 but the firmware running on the Hailo SoC is still 5.1.1.

**Root cause from `/var/log/apt/history.log`**: at **2026-04-28 10:32** an `apt upgrade -y` (run before this session began) had upgraded `h10-hailort`, `python3-h10-hailort`, `h10-hailort-pcie-driver`, and `hailo-tappas-core` from 5.1.1 → 5.2.0. The on-chip firmware persists across reboots and was still 5.1.1 because the system hadn't been rebooted since the upgrade to re-flash it.

PiSugar's own upstream chatbot project (https://github.com/PiSugar/whisplay-ai-chatbot, GPL-3.0) is built and tested against the **5.1.1** stack — `hailo-h10-all` and `hailo_gen_ai_model_zoo_5.1.1_arm64.deb` (the same `.deb` sitting in `$HOME`). Their wiki for the AI HAT+ 2 doesn't mention the mismatch issue. Their architecture uses HTTP services (`hailo-whisper-host.py` :8807, `hailo-vlm-host.py` :8808), unlike our direct Python API approach.

Downgrading to 5.1.1 across the board is *not* an option from apt — `apt-cache madison` shows only 5.2.0 is in the Pi OS repo for `h10-hailort`, `h10-hailort-pcie-driver`, `hailo-tappas-core`, and `hailo-gen-ai-model-zoo`. The only practical fix is to bring everything to 5.2.0 and reflash the on-chip firmware via reboot.

### Issue 3 — `apt install --only-upgrade hailo-gen-ai-model-zoo` cascade broke the install further

**This was on Claude — the command was suggested without checking the solver's plan.** Running:

```bash
sudo apt install --only-upgrade hailo-gen-ai-model-zoo
```

caused apt's dependency resolver to:
- Pull in `hailort 4.23.0` (a *different* 4.x package, wrong major version).
- **Remove** `h10-hailort 5.2.0`, `python3-h10-hailort 5.2.0-1`, and `hailo-h10-all 5.1.1`.
- Then the post-install script of `hailo-gen-ai-model-zoo 5.2.0` crashed:

```
chmod: cannot access '/usr/share/hailo-ollama/models': No such file or directory
dpkg: error processing package hailo-gen-ai-model-zoo (--configure):
 installed hailo-gen-ai-model-zoo package post-installation script subprocess
 returned error exit status 1
```

— a packaging bug: the postinst script expects `/usr/share/hailo-ollama/models` to exist but the .deb never created it. The package is now half-configured (`iF` flag in `dpkg -l`).

After this, `from hailo_platform import VDevice` fails with `ModuleNotFoundError` because the Python bindings (`python3-h10-hailort`) were removed.

**Why the cascade happened**: `hailo-h10-all 5.1.1` was the only thing holding `h10-hailort` and `python3-h10-hailort` in the system. The 5.2.0 `hailo-gen-ai-model-zoo` declares a dep on `hailort >= 4.23` rather than the older `h10-hailort`, so apt was free to swap them out. Removing `hailo-h10-all` *first*, then upgrading model-zoo, would have left the host runtime intact.

### Recovery plan (BEFORE REBOOT — current state)

Current state of installed Hailo packages (`dpkg -l | grep hailo`):

| Package | State | Version |
|---|---|---|
| `h10-hailort-pcie-driver` | `ii` (OK) | 5.2.0 — owns firmware files in `/lib/firmware/hailo/hailo10h/` |
| `hailo-tappas-core` | `ii` (OK) | 5.2.0 |
| `hailo-gen-ai-model-zoo` | `iF` (half-configured) | 5.2.0 |
| `hailort` | `ii` (OK but wrong major) | 4.23.0 — pulled in by the cascade |
| `h10-hailort` | removed | — |
| `python3-h10-hailort` | removed | — |
| `hailo-h10-all` | removed | — |

Run these in order:

```bash
# 1. Unstick the failed model-zoo postinst by creating the missing dir
sudo mkdir -p /usr/share/hailo-ollama/models
sudo dpkg --configure hailo-gen-ai-model-zoo

# 2. Reinstate the 5.2.0 host runtime + Python bindings.
#    Apt's dry-run confirms this also removes `hailort 4.23.0` (the wrong 4.x package).
sudo apt install h10-hailort python3-h10-hailort

# 3. Reboot so the PCIe driver flashes the on-chip firmware to 5.2.0
sudo reboot
```

After reboot, verify:

```bash
hailortcli fw-control identify          # should succeed
sudo dmesg | grep -i hailo | tail -10   # should NOT show "Mismatch Driver version"
```

If `fw-control identify` still fails, refresh hailo-apps' env file by re-running its installer:

```bash
cd /home/dom/hailo-apps-APC-Hailo10h-Hat+2-2026
sudo ./install.sh
```

— this regenerates `.env` with `hailort_version=5.2.0` and pulls the matching model-zoo metadata.

Then re-run the chatbot:

```bash
bash /home/dom/whisplay-chatbot/run.sh
```

### Lessons logged

- `hailo-h10-all` is a metapackage that pinned the working 5.1.1 stack. Don't remove it without first ensuring the individual packages it pulled in (`h10-hailort`, `python3-h10-hailort`) are explicitly installed.
- When upgrading just one package in a tightly-coupled stack, always run `apt install <pkg> --dry-run` first and read the proposed REMOVE list. Claude should have done that.
- An unattended `apt upgrade -y` on a Pi running Hailo packages can desync the host runtime from the on-chip firmware. Either reboot immediately after to re-flash, or pin the Hailo packages via `apt-mark hold`.

---

## 7. Risks / gotchas to keep in mind

- **Cleanup ordering on Ctrl+C** — `app.close()` (LLM/TTS release) → `ui.shutdown()` (join flush thread) → `board.cleanup()` (release gpiochip/SPI). Reversing this order will trigger GPIO writes after gpiochip is closed.
- **Mic = speaker (WM8960 full-duplex)** — TTS echo into Whisper is prevented by serializing: `on_processing_start()` calls `tts.interrupt()` before the recorder starts.
- **ALSA stderr spam** — `redirect_stderr(StringIO())` wraps the AI init block.
- **`LLM_PROMPT_PREFIX`** is `"Respond in up to three sentences. "` — kept; brevity fits voice + small LCD.
- **Pillow fonts** — DejaVu under `/usr/share/fonts/truetype/dejavu/`; falls back to `ImageFont.load_default()` if missing.
- **Whisplay button thread** — driver invokes callbacks inline on its 10 ms poll thread. Handlers must lock + dispatch heavy work to a daemon worker.
- **Kernel 6.12.75** is outside Hailo's blocked range (6.12.21–6.12.25). OK.
- **GPIO/SPI permissions** — the `dom` user is normally in `gpio`/`spi` groups; if `WhisPlayBoard()` raises a permission error, run `sudo -E bash run.sh`.

---

## 8. Out of scope (v1)

- No Open WebUI / no `hailo-ollama` HTTP integration.
- No agent tools / function calling.
- No VLM / camera input.
- No wake-word, no hands-free VAD trigger.
- No persistence (no chat log on disk; LLM context lives in-process only).
- No volume UI on Whisplay (use `amixer` if needed).
- No backlight auto-dim, no screensaver.
- No multi-turn conversation history rendered on the LCD (current turn only; the LLM keeps its own context internally).

---

## 9. Status at end of session (pre-reboot)

- Code complete; all three Python modules parse and import cleanly under the venv (verified before the apt cascade removed `python3-h10-hailort`).
- `[gen-ai]` extras (`sounddevice`, `piper-tts`, `PyAudio`, `webrtcvad-wheels`) installed in `venv_hailo_apps`.
- **Blocked on a broken Hailo install** that needs to be repaired before reboot — see §6 Issue 3 "Recovery plan".
- The fix is three commands + reboot:
  ```bash
  sudo mkdir -p /usr/share/hailo-ollama/models
  sudo dpkg --configure hailo-gen-ai-model-zoo
  sudo apt install h10-hailort python3-h10-hailort
  sudo reboot
  ```
- After reboot: `hailortcli fw-control identify` should succeed and `bash /home/dom/whisplay-chatbot/run.sh` should bring up the chatbot end-to-end without further changes.

---

## References

- Upstream PiSugar voice chatbot: https://github.com/PiSugar/whisplay-ai-chatbot — GPL-3.0, built against the 5.1.1 Hailo stack, uses HTTP service architecture (`hailo-whisper-host.py` :8807, `hailo-vlm-host.py` :8808). Different design; useful as cross-reference.
- AI HAT+ 2 setup wiki: https://github.com/PiSugar/whisplay-ai-chatbot/wiki/Raspberry-Pi-AI-HAT+-2 — recommends `sudo apt install -y hailo-h10-all` and `hailo_gen_ai_model_zoo_5.1.1_arm64.deb`. Doesn't address the host/SoC mismatch encountered here.
- Hailo apps (the source we built on top of): `/home/dom/hailo-apps-APC-Hailo10h-Hat+2-2026/`

---

## 10. File index

- `/home/dom/whisplay-chatbot/chatbot.py` — entry point
- `/home/dom/whisplay-chatbot/whisplay_ui.py` — LCD/RGB UI
- `/home/dom/whisplay-chatbot/whisplay_interaction.py` — button-driven interaction manager
- `/home/dom/whisplay-chatbot/run.sh` — launcher
- `/home/dom/.claude/plans/i-am-running-on-dynamic-brook.md` — approved implementation plan
- `/home/dom/hailo-apps-APC-Hailo10h-Hat+2-2026/hailo_apps/python/gen_ai_apps/voice_assistant/voice_assistant.py` — reference (do not modify)
- `/home/dom/Whisplay/Driver/WhisPlay.py` — Whisplay driver (do not modify)
