import argparse
import sys
import threading
from contextlib import redirect_stderr
from io import StringIO

# Allow direct invocation outside of run.sh by ensuring the Whisplay driver
# is importable. run.sh sets PYTHONPATH already; this is a redundant safety net.
sys.path.insert(0, "/home/dom/Whisplay/Driver")

from hailo_platform import VDevice
from hailo_platform.genai import LLM

from hailo_apps.python.core.common.core import resolve_hef_path
from hailo_apps.python.core.common.defines import (
    HAILO10H_ARCH,
    LLM_PROMPT_PREFIX,
    SHARED_VDEVICE_GROUP_ID,
    VOICE_ASSISTANT_APP,
    VOICE_ASSISTANT_MODEL_NAME,
)
from hailo_apps.python.core.common.hailo_logger import (
    add_logging_cli_args,
    init_logging,
    level_from_args,
)
from hailo_apps.python.gen_ai_apps.gen_ai_utils.llm_utils import streaming
from hailo_apps.python.gen_ai_apps.gen_ai_utils.voice_processing.speech_to_text import (
    SpeechToTextProcessor,
)
from hailo_apps.python.gen_ai_apps.gen_ai_utils.voice_processing.text_to_speech import (
    PiperModelNotFoundError,
    TextToSpeechProcessor,
)

from WhisPlay import WhisPlayBoard

from whisplay_interaction import WhisplayInteractionManager
from whisplay_ui import WhisplayUI


class WhisplayChatbotApp:
    def __init__(self, ui, debug=False, no_tts=False):
        self.ui = ui
        self.debug = debug
        self.no_tts = no_tts
        self.abort_event = threading.Event()
        self.interaction = None
        self._stream_text = ""

        print("Initializing AI components... (this can take ~20-40s on first run)")

        with redirect_stderr(StringIO()):
            params = VDevice.create_params()
            params.group_id = SHARED_VDEVICE_GROUP_ID
            self.vdevice = VDevice(params)

            self.s2t = SpeechToTextProcessor(self.vdevice)

            model_path = resolve_hef_path(
                hef_path=VOICE_ASSISTANT_MODEL_NAME,
                app_name=VOICE_ASSISTANT_APP,
                arch=HAILO10H_ARCH,
            )
            if model_path is None:
                raise RuntimeError(
                    "Failed to resolve LLM HEF path. Run "
                    "`hailo-download-resources --group voice_assistant --arch hailo10h`."
                )
            self.llm = LLM(self.vdevice, str(model_path))

            self.tts = None
            if not no_tts:
                try:
                    self.tts = TextToSpeechProcessor(device_id="USB")
                except PiperModelNotFoundError:
                    self.tts = None

        print("✅ AI components ready.")

    # ----- callbacks for WhisplayInteractionManager -----

    def on_processing_start(self):
        self.abort_event.set()
        if self.tts:
            self.tts.interrupt()

    def on_abort(self):
        self.abort_event.set()
        if self.tts:
            self.tts.interrupt()

    def on_clear_context(self):
        try:
            self.llm.clear_context()
        except Exception:
            pass
        self._stream_text = ""
        self.ui.set_streaming_text("")

    def on_audio_ready(self, audio):
        self.abort_event.clear()
        self.ui.set_state("thinking")

        try:
            user_text = self.s2t.transcribe(audio)
        except Exception as e:
            self.ui.flash_caption(f"STT error: {e}")
            self.ui.set_state("idle")
            return

        if not user_text or not user_text.strip():
            self.ui.flash_caption("(no speech)")
            self.ui.set_state("idle")
            return

        user_text = user_text.strip()
        print(f"\nYou: {user_text}")
        print("\nAssistant:\n")
        self._stream_text = ""
        self.ui.set_streaming_text(f"You: {user_text}\n\n")

        prompt_text = LLM_PROMPT_PREFIX + user_text
        formatted_prompt = [{"role": "user", "content": prompt_text}]

        current_gen_id = None
        state = {"sentence_buffer": "", "first_chunk_sent": False}
        if self.tts:
            self.tts.clear_interruption()
            current_gen_id = self.tts.get_current_gen_id()

        self.ui.set_state("speaking" if self.tts else "thinking")

        def tts_callback(chunk: str):
            self._stream_text += chunk
            self.ui.set_streaming_text(f"You: {user_text}\n\n{self._stream_text}")
            if self.tts:
                state["sentence_buffer"] += chunk
                state["sentence_buffer"] = self.tts.chunk_and_queue(
                    state["sentence_buffer"], current_gen_id, not state["first_chunk_sent"]
                )
                if not state["first_chunk_sent"] and not self.tts.speech_queue.empty():
                    state["first_chunk_sent"] = True

        try:
            streaming.generate_and_stream_response(
                llm=self.llm,
                prompt=formatted_prompt,
                prefix="",
                show_raw_stream=self.debug,
                token_callback=tts_callback,
                abort_callback=self.abort_event.is_set,
            )
        except Exception as e:
            self.ui.flash_caption(f"LLM error: {e}")
            self.ui.set_state("idle")
            return

        if self.tts and state["sentence_buffer"].strip():
            self.tts.queue_text(state["sentence_buffer"].strip(), current_gen_id)

        print()

        if self.interaction is not None:
            try:
                self.interaction.restart_after_tts()
            except Exception:
                pass

    def close(self):
        if self.tts:
            try:
                self.tts.stop()
            except Exception:
                pass
        try:
            self.llm.release()
        except Exception:
            pass


def main():
    parser = argparse.ArgumentParser(
        description="Whisplay-driven voice chatbot on Hailo-10H (Whisper + Qwen2.5 + Piper)."
    )
    add_logging_cli_args(parser)
    parser.add_argument("--no-tts", action="store_true", help="Disable text-to-speech.")
    parser.add_argument(
        "--long-press-seconds",
        type=float,
        default=12.0,
        help="Hold-time threshold to clear LLM context (default 12s).",
    )
    args = parser.parse_args()
    init_logging(level=level_from_args(args))
    debug_mode = getattr(args, "debug", False)

    board = WhisPlayBoard()
    ui = WhisplayUI(board)
    ui.set_state("thinking")
    ui.set_caption("Loading models...")

    app = None
    interaction = None
    try:
        app = WhisplayChatbotApp(ui, debug=debug_mode, no_tts=args.no_tts)
        ui.set_caption("")
        ui.set_state("idle")

        interaction = WhisplayInteractionManager(
            title="Whisplay Chatbot",
            on_audio_ready=app.on_audio_ready,
            on_processing_start=app.on_processing_start,
            on_clear_context=app.on_clear_context,
            on_shutdown=app.close,
            on_abort=app.on_abort,
            debug=debug_mode,
            tts=app.tts,
            ui=ui,
            board=board,
            long_press_seconds=args.long_press_seconds,
        )
        app.interaction = interaction

        print("\n🎤 Hold the Whisplay button to talk. Long-press to clear context. Ctrl+C to quit.")
        interaction.run()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        # Order matters: close LLM/TTS, then UI thread, then GPIO/SPI.
        if interaction is not None:
            try:
                interaction.close()
            except Exception:
                pass
        if app is not None:
            try:
                app.close()
            except Exception:
                pass
        try:
            ui.shutdown()
        except Exception:
            pass
        try:
            board.cleanup()
        except Exception:
            pass


if __name__ == "__main__":
    main()
