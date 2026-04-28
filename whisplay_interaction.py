import logging
import threading
import time
import traceback

from hailo_apps.python.gen_ai_apps.gen_ai_utils.voice_processing.audio_recorder import AudioRecorder

logger = logging.getLogger(__name__)


class WhisplayInteractionManager:
    """
    Button-driven replacement for hailo-apps' VoiceInteractionManager.

    Push-to-talk: press to start recording, release to send.
    Long-press (>= long_press_seconds) clears LLM context.
    Tap during TTS playback interrupts and starts a new turn.
    """

    def __init__(
        self,
        title,
        on_audio_ready,
        on_processing_start=None,
        on_clear_context=None,
        on_shutdown=None,
        on_abort=None,
        debug=False,
        # VAD args accepted for signature parity; ignored in v1 (PTT only).
        vad_enabled=False,
        vad_aggressiveness=1,
        vad_energy_threshold=0.2,
        vad_inhibit=None,
        tts=None,
        ui=None,
        board=None,
        long_press_seconds=1.5,
    ):
        if board is None or ui is None:
            raise ValueError("WhisplayInteractionManager requires both `board` and `ui`.")

        self.title = title
        self.on_audio_ready = on_audio_ready
        self.on_processing_start = on_processing_start
        self.on_clear_context = on_clear_context
        self.on_shutdown = on_shutdown
        self.on_abort = on_abort
        self.debug = debug
        self.tts = tts
        self.ui = ui
        self.board = board
        self.long_press_seconds = long_press_seconds

        self.recorder = AudioRecorder(debug=debug)
        if self.recorder.device_id is None:
            print("\n⚠️  No audio input device detected. Run `hailo-audio-troubleshoot`.")

        self._lock = threading.Lock()
        self._press_monotonic = None
        self._is_recording = False
        self._processing = False
        self._shutdown_event = threading.Event()

        self.board.on_button_press(self._on_button_press)
        self.board.on_button_release(self._on_button_release)

    # ----- public API matching VoiceInteractionManager -----

    def run(self):
        self.ui.set_state("idle")
        try:
            while not self._shutdown_event.wait(timeout=0.5):
                pass
        except KeyboardInterrupt:
            logger.info("KeyboardInterrupt in interaction loop")
        finally:
            self.close()

    def close(self):
        if self._shutdown_event.is_set():
            return
        self._shutdown_event.set()
        with self._lock:
            if self._is_recording:
                try:
                    self.recorder.stop()
                except Exception:
                    pass
                self._is_recording = False
        try:
            self.recorder.close()
        except Exception:
            pass
        if self.on_shutdown:
            try:
                self.on_shutdown()
            except Exception:
                logger.error("on_shutdown raised: %s", traceback.format_exc())

    def restart_after_tts(self):
        if self.tts:
            try:
                self.tts.wait_for_completion()
            except Exception:
                pass
        self.ui.set_state("idle")

    # ----- button handlers (called inline on Whisplay's poll thread) -----

    def _on_button_press(self):
        if self._shutdown_event.is_set():
            return
        self._press_monotonic = time.monotonic()
        with self._lock:
            tts_speaking = bool(self.tts and self.tts.is_speaking)
            if tts_speaking:
                # Tap during TTS = interrupt + start a new turn.
                if self.on_processing_start:
                    try:
                        self.on_processing_start()
                    except Exception:
                        logger.error("on_processing_start raised: %s", traceback.format_exc())
                self._begin_recording_locked()
                return
            if self._processing or self._is_recording:
                return
            if self.on_processing_start:
                try:
                    self.on_processing_start()
                except Exception:
                    logger.error("on_processing_start raised: %s", traceback.format_exc())
            self._begin_recording_locked()

    def _on_button_release(self):
        if self._shutdown_event.is_set() or self._press_monotonic is None:
            return
        held = time.monotonic() - self._press_monotonic
        self._press_monotonic = None
        with self._lock:
            if held >= self.long_press_seconds:
                if self._is_recording:
                    self._cancel_recording_locked()
                if self.on_clear_context:
                    try:
                        self.on_clear_context()
                    except Exception:
                        logger.error("on_clear_context raised: %s", traceback.format_exc())
                try:
                    self.ui.flash_caption("Context cleared")
                except Exception:
                    pass
                return
            if self._is_recording:
                self._end_recording_locked()

    # ----- recording state machine (must be called with self._lock held) -----

    def _begin_recording_locked(self):
        try:
            self.recorder.start()
        except Exception as e:
            logger.error("Failed to start recording: %s", e)
            self.ui.flash_caption("Mic error")
            return
        self._is_recording = True
        self.ui.set_state("listening")

    def _cancel_recording_locked(self):
        try:
            self.recorder.stop()
        except Exception:
            pass
        self._is_recording = False
        self.ui.set_state("idle")

    def _end_recording_locked(self):
        try:
            audio = self.recorder.stop()
        except Exception as e:
            logger.error("Failed to stop recording: %s", e)
            self.ui.flash_caption("Mic error")
            self._is_recording = False
            self.ui.set_state("idle")
            return
        self._is_recording = False
        self._processing = True
        worker = threading.Thread(
            target=self._processing_wrapper, args=(audio,), daemon=True
        )
        worker.start()

    def _processing_wrapper(self, audio):
        try:
            self.ui.set_state("thinking")
            if self.on_audio_ready:
                self.on_audio_ready(audio)
        except Exception:
            logger.error("on_audio_ready raised: %s", traceback.format_exc())
            self.ui.set_state("error")
            self.ui.flash_caption("Error")
        finally:
            with self._lock:
                self._processing = False
