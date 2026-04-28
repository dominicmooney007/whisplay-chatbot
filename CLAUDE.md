# Whisplay Chatbot

Voice chatbot running on a Raspberry Pi 5 with a Hailo AI HAT+ 2 (Hailo-10H NPU) and a PiSugar Whisplay HAT. Hold-to-talk → on-device Whisper STT → Qwen2.5-1.5B LLM → Piper TTS, all in-process.

A full build log (issues hit, package recovery, design rationale) lives in [CONVERSATION.md](CONVERSATION.md). This file is the cheat-sheet — read it first.

## External dependencies (hidden — not derivable from this dir)

Two out-of-tree paths must be on `PYTHONPATH`. Both must remain **unmodified**:

- `/home/dom/Whisplay/Driver/` — provides `WhisPlayBoard` (the LCD/RGB/button driver). Imported as `from WhisPlay import WhisPlayBoard`.
- `/home/dom/hailo-apps-APC-Hailo10h-Hat+2-2026/` — provides the venv `venv_hailo_apps` (Python 3.13), `hailo_platform`, the `hailo_apps.*` package tree, and `setup_env.sh`.

[run.sh](run.sh) sources `setup_env.sh`, prepends both dirs to `PYTHONPATH`, and execs the chatbot inside the venv.

## Entry points — pick ONE, never run two

All three variants call `WhisPlayBoard()` which exclusively claims `/dev/gpiochipN` lines (see [WhisPlay.py:296-313](../Whisplay/Driver/WhisPlay.py#L296)). Running a second variant while another is alive raises:

```
OSError: [Errno 16] Device or resource busy
  at WhisPlay.py:145 in chip.request_lines(...)
```

Recovery: `ps aux | grep -E 'chatbot(_big|_usb)?\.py'` then `kill <PID>` (SIGTERM, not -9 — only the `finally` block in `main()` releases GPIO; SIGKILL leaves lines busy until the kernel reaps the FD).

| Variant | Purpose |
|---|---|
| [chatbot.py](chatbot.py) | Default. Standard text/state UI ([whisplay_ui.py](whisplay_ui.py)). What `run.sh` execs. |
| [chatbot_big.py](chatbot_big.py) | Reuses `WhisplayChatbotApp` from `chatbot.py`; swaps in [whisplay_ui_big.py](whisplay_ui_big.py) for a large-font emoticon display. |
| [chatbot_usb.py](chatbot_usb.py) | Like `chatbot.py` but constructs `TextToSpeechProcessor(device_id="USB")` ([chatbot_usb.py:75](chatbot_usb.py#L75)) so TTS plays out a USB audio device instead of the WM8960 codec. |

## Architecture (3 layers)

- **AI pipeline** — [`WhisplayChatbotApp`](chatbot.py#L42): Whisper STT → Qwen2.5 LLM → Piper TTS. Init wrapped in `redirect_stderr` to swallow ALSA noise. Streaming token callback updates the LCD and queues sentence chunks to TTS in the same loop, so the screen scrolls while the speaker speaks.
- **Interaction state machine** — [`WhisplayInteractionManager`](whisplay_interaction.py#L11): press to record, release to submit. Long-press ≥ `long_press_seconds` (default 12 s) clears the LLM context. Tap during TTS interrupts and starts a new turn. State guarded by a single `threading.Lock`.
- **Display + RGB LED** — [`WhisplayUI`](whisplay_ui.py#L52) (or `whisplay_ui_big.WhisplayUI`): one persistent Pillow image; daemon flush thread coalesces redraws to ~12 Hz; render path is Pillow → NumPy → RGB565 (big-endian uint16) → SPI. Each state (`idle / listening / thinking / speaking / error`) maps to a header color, body tint, and RGB LED via `board.set_rgb_fade(...)`.

## Cleanup order is load-bearing

[chatbot.py:229-248](chatbot.py#L229) — must run in this order:

1. `interaction.close()` — stop recorder, fire `on_shutdown` chain.
2. `app.close()` — stop TTS, release LLM.
3. `ui.shutdown()` — join the flush thread.
4. `board.cleanup()` — release GPIO lines, close SPI, close gpiochips.

Reversing means the UI thread issues `board.draw_image(...)` after the SPI device is closed, or the RGB PWM threads write to released GPIO lines → segfault. The flush thread MUST be joined before `board.cleanup()`.

## WhisPlay driver characteristics worth knowing

- No `__del__`, no `atexit`, no signal handler — GPIO is released **only** if `board.cleanup()` is reached. SIGKILL or an exception in `WhisPlayBoard.__init__` before the caller's `try/finally` is registered both leak lines.
- Button callbacks fire **inline on the driver's 10 ms poll thread** ([WhisPlay.py:338](../Whisplay/Driver/WhisPlay.py#L338)). Handlers must be O(ms); heavy work is offloaded via [`_processing_wrapper`](whisplay_interaction.py#L192) onto a daemon worker.
- Uses `gpiod` v2 API (`LineSettings`, `chip.request_lines(consumer=..., config={offset: settings})`). v1 fallback exists but is untested on this Pi.
- LCD is 240×280 ST7789-style RGB565 over SPI; RGB LED is software PWM on GPIO 22/18/16; backlight on GPIO 15; single button polled at 10 ms.

## How to run

```bash
# Default (recommended)
bash /home/dom/whisplay-chatbot/run.sh

# A non-default variant — replicate run.sh's env setup
source /home/dom/hailo-apps-APC-Hailo10h-Hat+2-2026/setup_env.sh
export PYTHONPATH=/home/dom/whisplay-chatbot:/home/dom/Whisplay/Driver:$PYTHONPATH
python /home/dom/whisplay-chatbot/chatbot_big.py
```

Direct `python chatbot.py` outside the venv → `ModuleNotFoundError: hailo_platform`.

## Common errors → root cause

| Symptom | Cause |
|---|---|
| `OSError: [Errno 16] Device or resource busy` at `WhisPlay.py:145` | Another `chatbot*.py` is already running. Kill it (SIGTERM). |
| `ModuleNotFoundError: hailo_platform` | Not running through `run.sh` / venv not active. |
| `[HailoRT] Mismatch Driver version pcie driver 5:2:0 pci_ep driver 5:1:1` | Host runtime upgraded but SoC firmware not reflashed. Reboot. See [CONVERSATION.md](CONVERSATION.md) §6 Issue 2. |
| `PiperModelNotFoundError` | Expected when the Piper voice is missing; the app falls back to text-only. |
| `⚠️  No audio input device detected` | WM8960 not enumerated. Run `hailo-audio-troubleshoot`. |

## Out of scope — do not add unprompted

Wake-word / hands-free VAD trigger, agent tools, function calling, VLM / camera input, persistent chat log on disk, Open WebUI or `hailo-ollama` HTTP integration, backlight auto-dim / screensaver, multi-turn history rendered on the LCD.

## Where to look beyond this repo

- Reference voice loop (do not modify): `/home/dom/hailo-apps-APC-Hailo10h-Hat+2-2026/hailo_apps/python/gen_ai_apps/voice_assistant/voice_assistant.py` — the upstream keyboard-driven equivalent that this project forks the AI pipeline from.
- WhisPlay driver source (do not modify): `/home/dom/Whisplay/Driver/WhisPlay.py`.
- Full build log, package-recovery procedures, lessons from prior session: [CONVERSATION.md](CONVERSATION.md).
