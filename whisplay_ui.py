import threading
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 240, 280

STATE_HEADER_BG = {
    "idle":      (10, 10, 60),
    "listening": (200, 30, 30),
    "thinking":  (220, 170, 30),
    "speaking":  (30, 170, 200),
    "error":     (200, 30, 80),
}

STATE_BACKGROUND = {
    "idle":      (0, 0, 24),
    "listening": (32, 0, 0),
    "thinking":  (32, 24, 0),
    "speaking":  (0, 24, 32),
    "error":     (32, 0, 16),
}

STATE_LED = {
    "idle":      (0, 0, 30),
    "listening": (220, 0, 0),
    "thinking":  (220, 160, 0),
    "speaking":  (0, 180, 200),
    "error":     (220, 0, 60),
}

STATE_LABEL = {
    "idle":      "Hold button to talk",
    "listening": "Listening...",
    "thinking":  "Thinking...",
    "speaking":  "Speaking...",
    "error":     "Error",
}

FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_REG = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"


def _load_font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except (OSError, IOError):
        return ImageFont.load_default()


class WhisplayUI:
    def __init__(self, board):
        self.board = board
        self._img = Image.new("RGB", (WIDTH, HEIGHT), STATE_BACKGROUND["idle"])
        self._draw = ImageDraw.Draw(self._img)
        self._font_title = _load_font(FONT_BOLD, 18)
        self._font_body = _load_font(FONT_REG, 14)
        self._state = "idle"
        self._caption = ""
        self._streaming = ""
        self._lock = threading.Lock()
        self._dirty = threading.Event()
        self._stop = threading.Event()
        self._last_flush = 0.0
        self.board.set_backlight(70)
        self._thread = threading.Thread(target=self._flush_loop, daemon=True)
        self._thread.start()
        self._dirty.set()

    def set_state(self, state):
        if state not in STATE_LABEL:
            state = "idle"
        with self._lock:
            self._state = state
        try:
            self.board.set_rgb_fade(*STATE_LED[state], duration_ms=120)
        except Exception:
            pass
        self._dirty.set()

    def set_caption(self, text):
        with self._lock:
            self._caption = text or ""
        self._dirty.set()

    def set_streaming_text(self, text):
        with self._lock:
            self._streaming = text or ""
        self._dirty.set()

    def flash_caption(self, text, ms=1500):
        self.set_caption(text)

        def _clear():
            with self._lock:
                if self._caption == text:
                    self._caption = ""
            self._dirty.set()

        threading.Timer(ms / 1000.0, _clear).start()

    def shutdown(self):
        self._stop.set()
        self._dirty.set()
        self._thread.join(timeout=1.0)

    def _flush_loop(self):
        while not self._stop.is_set():
            self._dirty.wait(timeout=0.5)
            if self._stop.is_set():
                break
            self._dirty.clear()
            now = time.monotonic()
            since = now - self._last_flush
            if since < 0.080:
                time.sleep(0.080 - since)
            try:
                self._render_and_push()
            except Exception:
                pass
            self._last_flush = time.monotonic()

    def _render_and_push(self):
        with self._lock:
            state = self._state
            caption = self._caption
            stream = self._streaming
        bg = STATE_BACKGROUND[state]
        accent = STATE_HEADER_BG[state]
        self._draw.rectangle((0, 0, WIDTH, HEIGHT), fill=bg)
        self._draw.rectangle((0, 0, WIDTH, 30), fill=accent)
        self._draw.text((8, 5), STATE_LABEL[state], font=self._font_title, fill=(255, 255, 255))
        y = 36
        if caption:
            self._draw.text((8, y), caption, font=self._font_body, fill=(255, 230, 120))
            y += 18
        wrapped = self._wrap(stream, max_chars=28)
        max_lines = (HEIGHT - y - 4) // 16
        if max_lines < 1:
            max_lines = 1
        for line in wrapped[-max_lines:]:
            self._draw.text((8, y), line, font=self._font_body, fill=(230, 230, 230))
            y += 16
        arr = np.asarray(self._img, dtype=np.uint8)
        r = (arr[:, :, 0] >> 3).astype(np.uint16) << 11
        g = (arr[:, :, 1] >> 2).astype(np.uint16) << 5
        b = (arr[:, :, 2] >> 3).astype(np.uint16)
        rgb565 = (r | g | b).astype(">u2")  # big-endian uint16 = ST7789 word order
        self.board.draw_image(0, 0, WIDTH, HEIGHT, rgb565.tobytes())

    @staticmethod
    def _wrap(text, max_chars):
        out = []
        for paragraph in text.split("\n"):
            if not paragraph:
                out.append("")
                continue
            line = ""
            for word in paragraph.split():
                if not line:
                    candidate = word
                else:
                    candidate = line + " " + word
                if len(candidate) <= max_chars:
                    line = candidate
                else:
                    if line:
                        out.append(line)
                    while len(word) > max_chars:
                        out.append(word[:max_chars])
                        word = word[max_chars:]
                    line = word
            if line:
                out.append(line)
        return out
