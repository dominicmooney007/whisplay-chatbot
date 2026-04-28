import re
import threading
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 240, 280

STATE_LABEL = {
    "idle":      "READY",
    "listening": "LISTENING",
    "thinking":  "THINKING",
    "speaking":  "SPEAKING",
    "error":     "ERROR",
}

STATE_ACCENT = {
    "idle":      (60, 90, 200),
    "listening": (220, 60, 60),
    "thinking":  (230, 180, 50),
    "speaking":  (50, 180, 220),
    "error":     (220, 50, 100),
}

STATE_BG_TOP = {
    "idle":      (20, 30, 70),
    "listening": (70, 15, 25),
    "thinking":  (70, 50, 10),
    "speaking":  (10, 50, 70),
    "error":     (70, 15, 35),
}

STATE_BG_BOTTOM = {
    "idle":      (4, 6, 18),
    "listening": (18, 4, 6),
    "thinking":  (18, 12, 2),
    "speaking":  (2, 12, 18),
    "error":     (18, 4, 10),
}

STATE_LED = {
    "idle":      (0, 0, 30),
    "listening": (220, 0, 0),
    "thinking":  (220, 160, 0),
    "speaking":  (0, 180, 200),
    "error":     (220, 0, 60),
}

STATE_DEFAULT_MOOD = {
    "idle":      "neutral",
    "listening": "listening",
    "thinking":  "thinking",
    "speaking":  "neutral",
    "error":     "sad",
}

MOOD_KEYWORDS = [
    ("love",      ["love", "heart", "adore", "romantic"]),
    ("happy",     ["happy", "glad", "great", "wonderful", "awesome", "fun",
                   "smile", "laugh", "joy", "fantastic", "delight", "yay",
                   "haha", "hooray"]),
    ("sad",       ["sad", "sorry", "unfortunately", "miss", "lonely",
                   "regret", "cry", "terrible", "awful", "tragic"]),
    ("surprised", ["wow", "amazing", "incredible", "unbelievable", "whoa",
                   "astonishing", "remarkable"]),
    ("cool",      ["cool", "slick", "no problem", "easy peasy"]),
    ("angry",     ["angry", "mad", "furious", "annoyed", "frustrating"]),
    ("thinking",  ["hmm", "perhaps", "maybe", "consider", "let me think",
                   "interesting question"]),
]

FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
FONT_REG = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

FACE_CX, FACE_CY, FACE_R = 120, 66, 32
CAPTION_Y = 100
TEXT_TOP_Y = 118
BODY_LINE_H = 24


def _load_font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except (OSError, IOError):
        return ImageFont.load_default()


def _lerp(a, b, t):
    return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


def _vertical_gradient(top, bottom, width, height):
    arr = np.empty((height, width, 3), dtype=np.uint8)
    for y in range(height):
        t = y / max(1, height - 1)
        arr[y, :, 0] = int(top[0] + (bottom[0] - top[0]) * t)
        arr[y, :, 1] = int(top[1] + (bottom[1] - top[1]) * t)
        arr[y, :, 2] = int(top[2] + (bottom[2] - top[2]) * t)
    return arr


class WhisplayUI:
    def __init__(self, board):
        self.board = board
        self._img = Image.new("RGB", (WIDTH, HEIGHT), STATE_BG_BOTTOM["idle"])
        self._draw = ImageDraw.Draw(self._img)

        self._font_state = _load_font(FONT_BOLD, 16)
        self._font_body = _load_font(FONT_BOLD, 20)
        self._font_caption = _load_font(FONT_REG, 13)

        self._state = "idle"
        self._caption = ""
        self._streaming = ""
        self._mood = "neutral"

        self._lock = threading.Lock()
        self._dirty = threading.Event()
        self._stop = threading.Event()
        self._last_flush = 0.0
        self._anim_phase = 0

        self._bg_cache = {}

        self.board.set_backlight(70)
        self._thread = threading.Thread(target=self._flush_loop, daemon=True)
        self._thread.start()
        self._dirty.set()

    # ----- public API (mirrors WhisplayUI in whisplay_ui.py) -----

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
            self._mood = self._detect_mood(self._streaming, self._state)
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

    # ----- render thread -----

    def _flush_loop(self):
        while not self._stop.is_set():
            with self._lock:
                animating = self._state == "listening"
            timeout = 0.08 if animating else 0.5
            self._dirty.wait(timeout=timeout)
            if self._stop.is_set():
                break
            self._dirty.clear()
            now = time.monotonic()
            since = now - self._last_flush
            if since < 0.060:
                time.sleep(0.060 - since)
            try:
                self._render_and_push()
            except Exception:
                pass
            self._last_flush = time.monotonic()
            self._anim_phase = (self._anim_phase + 1) % 1024
            if animating:
                self._dirty.set()

    def _render_and_push(self):
        with self._lock:
            state = self._state
            caption = self._caption
            stream = self._streaming
            mood = self._mood
            phase = self._anim_phase

        # Background gradient (cached per state).
        bg = self._bg_cache.get(state)
        if bg is None:
            bg = _vertical_gradient(
                STATE_BG_TOP[state], STATE_BG_BOTTOM[state], WIDTH, HEIGHT
            )
            self._bg_cache[state] = bg
        self._img.paste(Image.fromarray(bg, mode="RGB"))

        # Top accent pill with state label.
        accent = STATE_ACCENT[state]
        self._draw.rectangle((0, 0, WIDTH, 28), fill=accent)
        # subtle highlight edge
        self._draw.line((0, 28, WIDTH, 28), fill=_lerp(accent, (0, 0, 0), 0.5))
        label = STATE_LABEL[state]
        lw = self._draw.textlength(label, font=self._font_state)
        self._draw.text(
            ((WIDTH - lw) / 2, 5), label, font=self._font_state, fill=(255, 255, 255)
        )

        # Soft radial glow behind the face (kept tight to avoid the top pill).
        glow_color = STATE_ACCENT[state]
        for i, scale in enumerate((1.18, 1.10, 1.04)):
            alpha = 0.10 + 0.06 * i
            color = _lerp(glow_color, STATE_BG_BOTTOM[state], 1 - alpha)
            r = int(FACE_R * scale)
            self._draw.ellipse(
                (FACE_CX - r, FACE_CY - r, FACE_CX + r, FACE_CY + r),
                fill=color,
            )

        # Listening pulse rings (animated).
        if state == "listening":
            for i in range(3):
                p = (phase + i * 8) % 24
                if p < 18:
                    rr = FACE_R + 8 + p * 3
                    fade = max(0.0, 1.0 - p / 18.0)
                    ring = _lerp(STATE_BG_BOTTOM[state], (255, 90, 90), fade)
                    self._draw.ellipse(
                        (FACE_CX - rr, FACE_CY - rr, FACE_CX + rr, FACE_CY + rr),
                        outline=ring, width=2,
                    )

        # Speaking sound waves on the right side of the face.
        if state == "speaking":
            base_x = FACE_CX + FACE_R + 6
            for i in range(3):
                offset = (phase // 3 + i) % 3
                arc_r = 8 + i * 7
                fade = 0.6 - offset * 0.18
                color = _lerp(STATE_BG_BOTTOM[state], (140, 220, 255), fade)
                self._draw.arc(
                    (base_x - arc_r, FACE_CY - arc_r, base_x + arc_r, FACE_CY + arc_r),
                    start=300, end=60, fill=color, width=2,
                )

        # Face.
        self._draw_face(self._draw, FACE_CX, FACE_CY, FACE_R, mood)

        # Caption (e.g. flash messages) tucked under the face.
        if caption:
            cw = self._draw.textlength(caption, font=self._font_caption)
            self._draw.text(
                ((WIDTH - cw) / 2, CAPTION_Y),
                caption, font=self._font_caption, fill=(255, 230, 140),
            )

        # Streaming body text — full assistant response, scrolling.
        self._draw_body_text(stream, TEXT_TOP_Y, state)

        # Push framebuffer.
        arr = np.asarray(self._img, dtype=np.uint8)
        r = (arr[:, :, 0] >> 3).astype(np.uint16) << 11
        g = (arr[:, :, 1] >> 2).astype(np.uint16) << 5
        b = (arr[:, :, 2] >> 3).astype(np.uint16)
        rgb565 = (r | g | b).astype(">u2")
        self.board.draw_image(0, 0, WIDTH, HEIGHT, rgb565.tobytes())

    # ----- text helpers -----

    @staticmethod
    def _strip_user_prefix(text):
        if not text:
            return ""
        if text.startswith("You: "):
            parts = text.split("\n\n", 1)
            return parts[1] if len(parts) == 2 else ""
        return text

    @classmethod
    def _detect_mood(cls, stream_text, state):
        latest = cls._strip_user_prefix(stream_text).strip()
        if not latest:
            return STATE_DEFAULT_MOOD.get(state, "neutral")
        # Examine the trailing chunk so mood follows what's currently being said.
        tail = latest[-200:]
        lower = tail.lower()
        m = re.search(r"([.!?])\s*$", latest)
        last_terminator = m.group(1) if m else ""
        if last_terminator == "?":
            return "question"
        for mood, words in MOOD_KEYWORDS:
            for w in words:
                if w in lower:
                    return mood
        if last_terminator == "!":
            return "surprised"
        return STATE_DEFAULT_MOOD.get(state, "neutral")

    def _draw_body_text(self, stream_text, y, state):
        body = self._strip_user_prefix(stream_text).strip()
        if not body:
            if state == "idle":
                body = "Hold button to talk"
            else:
                return

        max_chars = self._max_chars(self._font_body)
        lines = self._wrap(body, max_chars)
        if not lines:
            return

        available_h = HEIGHT - y - 4
        max_lines = max(1, available_h // BODY_LINE_H)
        visible = lines[-max_lines:]

        # Newest line gets full white; older lines fade slightly so the
        # eye lands on the latest streamed words.
        n = len(visible)
        cur_y = y
        for i, line in enumerate(visible):
            if i == n - 1:
                color = (255, 255, 255)
            else:
                fade = 0.55 + 0.35 * (i / max(1, n - 1))
                color = tuple(int(255 * fade) for _ in range(3))
            self._draw.text((10, cur_y), line, font=self._font_body, fill=color)
            cur_y += BODY_LINE_H

    def _max_chars(self, font):
        # Approximate: width budget / average glyph width.
        sample = "Mw abcdefghij"
        avg = self._draw.textlength(sample, font=font) / len(sample)
        if avg <= 0:
            return 16
        return max(8, int((WIDTH - 16) / avg))

    @staticmethod
    def _wrap(text, max_chars):
        out = []
        for paragraph in text.split("\n"):
            if not paragraph:
                out.append("")
                continue
            line = ""
            for word in paragraph.split():
                candidate = word if not line else line + " " + word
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

    # ----- emoticon drawing -----

    @staticmethod
    def _draw_face(draw, cx, cy, r, mood):
        # Scale all proportions relative to the original r=54 design.
        s = r / 54.0
        def S(v):
            return max(1, int(round(v * s)))
        lw_thin = max(1, S(2))
        lw_med = max(2, S(3))

        # Drop shadow.
        draw.ellipse((cx - r + S(2), cy - r + S(4), cx + r + S(2), cy + r + S(4)),
                     fill=(0, 0, 0))
        # Rim (darker).
        draw.ellipse((cx - r - 1, cy - r - 1, cx + r + 1, cy + r + 1),
                     fill=(200, 160, 40))
        # Face base (warm yellow).
        face_color = (255, 210, 77)
        if mood == "angry":
            face_color = (255, 150, 100)
        draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=face_color)
        # Top highlight.
        draw.ellipse(
            (cx - r // 2, cy - r + S(6), cx + r // 3, cy - r + S(22)),
            fill=(255, 230, 140),
        )

        eye_y = cy - S(8)
        eye_dx = S(18)
        ex_l, ex_r = cx - eye_dx, cx + eye_dx
        mouth_y = cy + S(16)

        # Eyes.
        if mood == "surprised":
            for ex in (ex_l, ex_r):
                draw.ellipse((ex - S(8), eye_y - S(8), ex + S(8), eye_y + S(8)), fill=(255, 255, 255))
                draw.ellipse((ex - S(4), eye_y - S(4), ex + S(4), eye_y + S(4)), fill=(0, 0, 0))
        elif mood == "sad":
            for ex in (ex_l, ex_r):
                draw.arc((ex - S(7), eye_y - S(4), ex + S(7), eye_y + S(8)),
                         start=200, end=340, fill=(0, 0, 0), width=lw_thin)
            # tear drop on left
            draw.ellipse((ex_l - S(3), eye_y + S(8), ex_l + S(3), eye_y + S(16)),
                         fill=(120, 200, 255))
        elif mood == "listening":
            for ex in (ex_l, ex_r):
                draw.arc((ex - S(8), eye_y - S(4), ex + S(8), eye_y + S(6)),
                         start=200, end=340, fill=(0, 0, 0), width=lw_thin)
        elif mood == "love":
            _draw_heart(draw, ex_l, eye_y, S(7), (220, 60, 90))
            _draw_heart(draw, ex_r, eye_y, S(7), (220, 60, 90))
        elif mood == "cool":
            # sunglasses bar
            draw.rounded_rectangle(
                (ex_l - S(12), eye_y - S(6), ex_r + S(12), eye_y + S(8)),
                radius=S(5), fill=(20, 20, 30),
            )
            draw.line((ex_l + S(8), eye_y + 1, ex_r - S(8), eye_y + 1),
                      fill=(20, 20, 30), width=lw_thin)
            # subtle lens shine
            draw.line((ex_l - S(8), eye_y - S(3), ex_l - S(2), eye_y - S(3)),
                      fill=(120, 130, 160), width=lw_thin)
            draw.line((ex_r + S(2), eye_y - S(3), ex_r + S(8), eye_y - S(3)),
                      fill=(120, 130, 160), width=lw_thin)
        elif mood == "thinking":
            # raised brow on right
            draw.line((ex_r - S(10), eye_y - S(12), ex_r + S(8), eye_y - S(8)),
                      fill=(0, 0, 0), width=lw_thin)
            draw.line((ex_l - S(8), eye_y - S(8), ex_l + S(10), eye_y - S(8)),
                      fill=(0, 0, 0), width=lw_thin)
            # eyes look up-left
            for ex in (ex_l, ex_r):
                draw.ellipse((ex - S(5), eye_y - S(5), ex + S(5), eye_y + S(5)), fill=(255, 255, 255))
                draw.ellipse((ex - S(5), eye_y - S(5), ex + S(1), eye_y + S(1)), fill=(0, 0, 0))
        elif mood == "angry":
            # angled brows
            draw.line((ex_l - S(8), eye_y - S(12), ex_l + S(10), eye_y - S(6)),
                      fill=(0, 0, 0), width=lw_med)
            draw.line((ex_r - S(10), eye_y - S(6), ex_r + S(8), eye_y - S(12)),
                      fill=(0, 0, 0), width=lw_med)
            for ex in (ex_l, ex_r):
                draw.ellipse((ex - S(4), eye_y - S(3), ex + S(4), eye_y + S(5)), fill=(0, 0, 0))
        elif mood == "happy":
            for ex in (ex_l, ex_r):
                draw.arc((ex - S(7), eye_y - S(7), ex + S(7), eye_y + S(7)),
                         start=190, end=350, fill=(0, 0, 0), width=lw_thin)
        else:  # neutral, question, default
            for ex in (ex_l, ex_r):
                draw.ellipse((ex - S(4), eye_y - S(4), ex + S(4), eye_y + S(4)), fill=(0, 0, 0))

        # Cheeks for happy/love.
        if mood in ("happy", "love"):
            for ex in (ex_l - S(6), ex_r + S(6)):
                draw.ellipse((ex - S(6), mouth_y - S(6), ex + S(6), mouth_y + S(4)),
                             fill=(255, 140, 150))

        # Mouth.
        if mood in ("happy", "love"):
            draw.arc((cx - S(18), mouth_y - S(12), cx + S(18), mouth_y + S(12)),
                     start=20, end=160, fill=(60, 20, 20), width=lw_med)
            # tongue/lower fill for cuteness
            draw.chord((cx - S(14), mouth_y - S(4), cx + S(14), mouth_y + S(10)),
                       start=20, end=160, fill=(220, 80, 100))
        elif mood == "listening":
            draw.arc((cx - S(12), mouth_y - S(6), cx + S(12), mouth_y + S(8)),
                     start=20, end=160, fill=(60, 20, 20), width=lw_thin)
        elif mood == "sad":
            draw.arc((cx - S(16), mouth_y + S(2), cx + S(16), mouth_y + S(22)),
                     start=200, end=340, fill=(60, 20, 20), width=lw_med)
        elif mood == "angry":
            draw.line((cx - S(14), mouth_y + S(8), cx + S(14), mouth_y + S(8)),
                      fill=(60, 20, 20), width=lw_med)
        elif mood == "surprised":
            draw.ellipse((cx - S(7), mouth_y - S(4), cx + S(7), mouth_y + S(12)),
                         fill=(60, 20, 20))
        elif mood == "cool":
            draw.arc((cx - S(14), mouth_y - S(4), cx + S(14), mouth_y + S(10)),
                     start=10, end=120, fill=(60, 20, 20), width=lw_med)
        elif mood == "thinking":
            draw.line((cx - S(8), mouth_y + S(6), cx + S(10), mouth_y + S(2)),
                      fill=(60, 20, 20), width=lw_thin)
        elif mood == "question":
            draw.ellipse((cx - S(5), mouth_y - S(2), cx + S(5), mouth_y + S(10)),
                         fill=(60, 20, 20))
        else:  # neutral
            draw.line((cx - S(10), mouth_y + S(5), cx + S(10), mouth_y + S(5)),
                      fill=(60, 20, 20), width=lw_thin)

        # Floating "?" beside the face for question mood.
        if mood == "question":
            qx, qy = cx + r + S(4), cy - r - S(2)
            font_q = _load_font(FONT_BOLD, max(14, S(28)))
            draw.text((qx, qy), "?", font=font_q, fill=(255, 240, 120))


def _draw_heart(draw, cx, cy, size, color):
    # Two circles + a triangle = heart.
    s = size
    draw.ellipse((cx - s, cy - s, cx, cy), fill=color)
    draw.ellipse((cx, cy - s, cx + s, cy), fill=color)
    draw.polygon(
        [(cx - s, cy - s // 2), (cx + s, cy - s // 2), (cx, cy + s)],
        fill=color,
    )
