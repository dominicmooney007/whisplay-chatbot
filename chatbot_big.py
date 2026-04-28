"""Alternative big-face/large-text UI variant of the Whisplay chatbot.

Reuses the LLM/STT/TTS pipeline from chatbot.py and swaps in the large-font
emoticon-driven display from whisplay_ui_big.
"""

import argparse
import sys

sys.path.insert(0, "/home/dom/Whisplay/Driver")

from hailo_apps.python.core.common.hailo_logger import (
    add_logging_cli_args,
    init_logging,
    level_from_args,
)

from WhisPlay import WhisPlayBoard

from chatbot import WhisplayChatbotApp
from whisplay_interaction import WhisplayInteractionManager
from whisplay_ui_big import WhisplayUI


def main():
    parser = argparse.ArgumentParser(
        description="Whisplay voice chatbot with big-font + emoticon display."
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
