"""Stand-ins for the PixelMug firmware modules, for running MPY apps on a desktop.

Device class: PixelMug S1 (32x16 display, bottom touch area). Covers
`micropyxel` drawing/palette/run loop/events, `mpy_button`, `audio_service`
(PCM playback and recording), and the MicroPython `time` extras, all driven by a virtual clock that can run faster than real time.

mugreel (demo GIFs) carries a copy of this file and supplies its own Session; the
hooks for that are Session.monotonic() and Session.add_sounds().
"""
import calendar
import math
import sys
import threading
import time as _rt
import traceback
import types

try:
    from .font import CELL_H, CELL_W, glyph
except ImportError:
    from font import CELL_H, CELL_W, glyph

WIDTH, HEIGHT = 32, 16
PALETTE_SIZE = 255
DEFAULT_COLORS = (
    0x000000, 0x2B335F, 0x7E2072, 0x19959C, 0x8B4852, 0x395C98, 0xA9C1FF, 0xEEEEEE,
    0xD4186C, 0xD38441, 0xE9C35B, 0x70C6A9, 0x7696DE, 0xA3A3A3, 0xFF9798, 0xEDC7B0,
)
COLOR_NAMES = ("BLACK", "NAVY", "PURPLE", "GREEN", "BROWN", "DARK_BLUE", "LIGHT_BLUE",
               "WHITE", "RED", "ORANGE", "YELLOW", "LIME", "CYAN", "GRAY", "PINK", "PEACH")
BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))


class AppStopped(SystemExit):
    """Raised inside the app thread to end it (restart, long press, quit)."""


# --------------------------------------------------------------------------- clock

class VirtualClock:
    """Wall clock + tick counter that both run at `speed` x real time."""

    def __init__(self, start_epoch=None, speed=1.0):
        self.lock = threading.Lock()
        self.speed = float(speed)
        self.anchor_mono = _rt.monotonic()
        self.anchor_epoch = _rt.time() if start_epoch is None else float(start_epoch)
        self.anchor_ticks = 0.0

    def _elapsed(self):
        return (_rt.monotonic() - self.anchor_mono) * self.speed

    def epoch(self):
        with self.lock:
            return self.anchor_epoch + self._elapsed()

    def ticks_ms(self):
        with self.lock:
            return self.anchor_ticks + self._elapsed() * 1000.0

    def _reanchor(self):
        e = self._elapsed()
        self.anchor_epoch += e
        self.anchor_ticks += e * 1000.0
        self.anchor_mono = _rt.monotonic()

    def set_speed(self, speed):
        with self.lock:
            self._reanchor()
            self.speed = max(0.01, float(speed))

    def set_epoch(self, epoch):
        """Jump the wall clock (like the firmware syncing time); ticks keep running."""
        with self.lock:
            self._reanchor()
            self.anchor_epoch = float(epoch)


# --------------------------------------------------------------------------- session

class Session:
    """Everything one run of an app shares: clock, stop flag, display, touch."""

    def __init__(self, clock, palette_size=PALETTE_SIZE, rgb565=False):
        self.clock = clock
        self.palette_size = palette_size
        self.rgb565 = rgb565
        self.stop_reason = None
        self.thread = None
        self.palette = list(DEFAULT_COLORS) + [0] * (palette_size - len(DEFAULT_COLORS))
        self.fb = bytearray(WIDTH * HEIGHT)
        self.frame = bytes(WIDTH * HEIGHT * 3)
        self.frame_version = 0
        self.frame_lock = threading.Lock()
        self.button = Touch(self)
        self.on_message = None     # mpy_message.onMessage's callback
        self.inbox = []            # messages from the Bot (pushMessage), not yet delivered

    # The app thread calls this from every blocking/fake call.
    def check(self):
        if threading.current_thread() is self.thread:
            if self.stop_reason is not None:
                raise AppStopped(self.stop_reason)
            self.deliver()

    def deliver(self):
        """Hands waiting messages to the app's onMessage callback (in the app's thread)."""
        while self.inbox and self.on_message is not None:
            self.on_message(self.inbox.pop(0))

    def in_app(self):
        return threading.current_thread() is self.thread

    def monotonic(self):
        """Seconds, for timing touches."""
        return _rt.monotonic()

    def sleep_ms(self, ms):
        clock = self.clock
        target = clock.ticks_ms() + max(0.0, float(ms))
        while True:
            self.check()
            remaining = target - clock.ticks_ms()
            if remaining <= 0:
                return
            _rt.sleep(min(0.02, max(0.0005, remaining / 1000.0 / clock.speed)))

    def publish(self):
        pal = self.palette
        out = bytearray(WIDTH * HEIGHT * 3)
        for i, c in enumerate(self.fb):
            rgb = pal[c]
            out[i * 3] = (rgb >> 16) & 255
            out[i * 3 + 1] = (rgb >> 8) & 255
            out[i * 3 + 2] = rgb & 255
        with self.frame_lock:
            self.frame = bytes(out)
            self.frame_version += 1


# --------------------------------------------------------------------------- touch

class Touch:
    """Firmware-like gesture recognition for the bottom touch area.

    >= 50 ms valid touch; second touch starting <= 250 ms after release = double;
    otherwise "click" is queued 250 ms after release; >= 1000 ms = long press,
    which the firmware uses to exit the app.
    """

    def __init__(self, session):
        self.session = session
        self.lock = threading.Lock()
        self.queue = []
        self.seq = 0
        self.dropped = 0
        self.last = None
        self.last_tick = 0
        self.pressed = False
        self.down_at = 0.0
        self.pending_release = None   # release time of a click awaiting a possible double
        self.second_touch = False
        self.long_fired = False
        self.on_long_press = None

    def _push(self, kind):
        self.seq += 1
        if len(self.queue) >= 16:
            self.queue.pop(0)
            self.dropped += 1
        tick = int(self.session.clock.ticks_ms())
        self.queue.append((kind, tick, self.seq))
        self.last, self.last_tick = kind, tick

    def press(self):
        now = self.session.monotonic()
        with self.lock:
            if self.pressed:
                return
            self.pressed = True
            self.down_at = now
            self.long_fired = False
            self.second_touch = (self.pending_release is not None
                                 and now - self.pending_release <= 0.25)

    def release(self):
        now = self.session.monotonic()
        with self.lock:
            if not self.pressed:
                return
            self.pressed = False
            held = now - self.down_at
            if self.long_fired or held >= 1.0 or held < 0.05:
                if self.second_touch and self.pending_release is not None:
                    self._push("click")
                    self.pending_release = None
                return
            if self.second_touch and self.pending_release is not None:
                self.pending_release = None
                self._push("double")
            else:
                self.pending_release = now

    def tick(self):
        """Called ~every 20 ms by the server to time out clicks and long presses."""
        now = self.session.monotonic()
        fire_long = False
        with self.lock:
            if (self.pending_release is not None and not self.pressed
                    and now - self.pending_release > 0.25):
                self.pending_release = None
                self._push("click")
            if self.pressed and not self.long_fired and now - self.down_at >= 1.0:
                self.long_fired = True
                fire_long = True
        if fire_long and self.on_long_press:
            self.on_long_press()

    # mpy_button API
    def module(self):
        m = types.ModuleType("mpy_button")
        s = self

        def get():
            s.session.check()
            with s.lock:
                return s.queue.pop(0)[0] if s.queue else None

        def get_event():
            s.session.check()
            with s.lock:
                return s.queue.pop(0) if s.queue else None

        def clear():
            with s.lock:
                s.queue.clear()

        def available():
            with s.lock:
                return len(s.queue)

        def is_pressed():
            return s.pressed

        def stats():
            with s.lock:
                return {"queued": len(s.queue), "seq": s.seq, "dropped": s.dropped,
                        "last": s.last, "last_tick": s.last_tick, "pressed": s.pressed}

        for f in (get, get_event, clear, available, is_pressed, stats):
            setattr(m, f.__name__, f)
        return m


# --------------------------------------------------------------------------- micropyxel

def make_micropyxel(session):
    m = types.ModuleType("micropyxel")
    st = {"clip": (0, 0, WIDTH, HEIGHT), "cam": (0, 0), "dither": 1.0,
          "pal": list(range(session.palette_size)), "inited": False, "quit": None,
          "handlers": {}, "queue": [], "events": [], "state": {}}
    fb = session.fb
    rgbs = session.palette

    m.width, m.height = WIDTH, HEIGHT
    m.NUM_COLORS = 16
    m.NUM_IMAGES = m.NUM_TILEMAPS = 1
    m.IMAGE_SIZE = m.TILEMAP_SIZE = 256
    m.TILE_SIZE = 8
    m.DEFAULT_FONT_WIDTH, m.DEFAULT_FONT_HEIGHT = CELL_W, CELL_H
    m.NUM_CHANNELS = m.NUM_TONES = 4
    m.NUM_SOUNDS, m.NUM_MUSICS = 64, 8
    m.VERSION = "mugsim"
    m.frame_count = 0
    for i, name in enumerate(COLOR_NAMES):
        setattr(m, "COLOR_" + name, i)

    def _idx(col):
        col = int(col)
        if not 0 <= col < session.palette_size:
            raise ValueError("color index out of range: %d" % col)
        return col

    def _put(x, y, col):
        x = int(math.floor(x)) - st["cam"][0]
        y = int(math.floor(y)) - st["cam"][1]
        cx, cy, cw, ch = st["clip"]
        if not (cx <= x < cx + cw and cy <= y < cy + ch and 0 <= x < WIDTH and 0 <= y < HEIGHT):
            return
        d = st["dither"]
        if d < 1.0 and BAYER[y & 3][x & 3] >= d * 16:
            return
        fb[y * WIDTH + x] = st["pal"][col]

    # lifecycle
    def init(*, start_audio=False):
        new = not st["inited"]
        st["inited"] = True
        return new

    def destroy():
        was = st["inited"]
        st["inited"] = False
        return was

    # drawing
    def cls(col):
        c = st["pal"][_idx(col)]
        fb[:] = bytes([c]) * len(fb)

    def pget(x, y):
        x, y = int(x), int(y)
        return fb[y * WIDTH + x] if 0 <= x < WIDTH and 0 <= y < HEIGHT else 0

    def pset(x, y, col):
        _put(x, y, _idx(col))

    def line(x1, y1, x2, y2, col):
        col = _idx(col)
        x1, y1, x2, y2 = (int(round(v)) for v in (x1, y1, x2, y2))
        dx, dy = abs(x2 - x1), -abs(y2 - y1)
        sx, sy = (1 if x1 < x2 else -1), (1 if y1 < y2 else -1)
        err = dx + dy
        while True:
            _put(x1, y1, col)
            if x1 == x2 and y1 == y2:
                break
            e2 = 2 * err
            if e2 >= dy:
                err += dy
                x1 += sx
            if e2 <= dx:
                err += dx
                y1 += sy

    def rect(x, y, w, h, col):
        col = _idx(col)
        for yy in range(int(y), int(y) + int(h)):
            for xx in range(int(x), int(x) + int(w)):
                _put(xx, yy, col)

    def rectb(x, y, w, h, col):
        x, y, w, h = int(x), int(y), int(w), int(h)
        if w <= 0 or h <= 0:
            return
        line(x, y, x + w - 1, y, col)
        line(x, y + h - 1, x + w - 1, y + h - 1, col)
        line(x, y, x, y + h - 1, col)
        line(x + w - 1, y, x + w - 1, y + h - 1, col)

    def _ellipse(cx, cy, rx, ry, col, filled):
        col = _idx(col)
        if rx < 0 or ry < 0:
            return
        for yy in range(int(math.floor(cy - ry)), int(math.ceil(cy + ry)) + 1):
            for xx in range(int(math.floor(cx - rx)), int(math.ceil(cx + rx)) + 1):
                nx = (xx - cx) / (rx + 0.5)
                ny = (yy - cy) / (ry + 0.5)
                d = nx * nx + ny * ny
                if d <= 1.0 and (filled or d >= (1.0 - 2.0 / (max(rx, ry) + 1.0))):
                    _put(xx, yy, col)

    def circ(x, y, r, col):
        _ellipse(x, y, r, r, col, True)

    def circb(x, y, r, col):
        _ellipse(x, y, r, r, col, False)

    def elli(x, y, w, h, col):
        _ellipse(x + (w - 1) / 2, y + (h - 1) / 2, (w - 1) / 2, (h - 1) / 2, col, True)

    def ellib(x, y, w, h, col):
        _ellipse(x + (w - 1) / 2, y + (h - 1) / 2, (w - 1) / 2, (h - 1) / 2, col, False)

    def tri(x1, y1, x2, y2, x3, y3, col):
        col = _idx(col)
        xs, ys = (x1, x2, x3), (y1, y2, y3)

        def edge(ax, ay, bx, by, px, py):
            return (bx - ax) * (py - ay) - (by - ay) * (px - ax)

        area = edge(x1, y1, x2, y2, x3, y3)
        for yy in range(int(min(ys)), int(max(ys)) + 1):
            for xx in range(int(min(xs)), int(max(xs)) + 1):
                w0 = edge(x2, y2, x3, y3, xx, yy)
                w1 = edge(x3, y3, x1, y1, xx, yy)
                w2 = edge(x1, y1, x2, y2, xx, yy)
                if area >= 0 and w0 >= 0 and w1 >= 0 and w2 >= 0:
                    _put(xx, yy, col)
                elif area < 0 and w0 <= 0 and w1 <= 0 and w2 <= 0:
                    _put(xx, yy, col)

    def trib(x1, y1, x2, y2, x3, y3, col):
        line(x1, y1, x2, y2, col)
        line(x2, y2, x3, y3, col)
        line(x3, y3, x1, y1, col)

    def fill(x, y, col):
        col = _idx(col)
        x, y = int(x), int(y)
        if not (0 <= x < WIDTH and 0 <= y < HEIGHT):
            return
        target = fb[y * WIDTH + x]
        new = st["pal"][col]
        if target == new:
            return
        stack = [(x, y)]
        while stack:
            px, py = stack.pop()
            if 0 <= px < WIDTH and 0 <= py < HEIGHT and fb[py * WIDTH + px] == target:
                fb[py * WIDTH + px] = new
                stack.extend(((px + 1, py), (px - 1, py), (px, py + 1), (px, py - 1)))

    def text(x, y, s, col, font=None):
        if font is not None:
            raise NotImplementedError("mugsim: custom BDF fonts are not simulated")
        col = _idx(col)
        cx, cy = int(x), int(y)
        for ch in str(s):
            if ch == "\n":
                cx, cy = int(x), cy + CELL_H
                continue
            for r, row in enumerate(glyph(ch)):
                for c, bit in enumerate(row):
                    if bit == "1":
                        _put(cx + c, cy + r, col)
            cx += CELL_W

    # state
    def clip(x=None, y=None, w=None, h=None):
        st["clip"] = (0, 0, WIDTH, HEIGHT) if x is None else (int(x), int(y), int(w), int(h))

    def camera(x=None, y=None):
        st["cam"] = (0, 0) if x is None else (int(x), int(y))

    def dither(alpha):
        st["dither"] = float(alpha)

    def pal(col1=None, col2=None):
        if col1 is None:
            st["pal"] = list(range(session.palette_size))
        else:
            st["pal"][_idx(col1)] = _idx(col2)

    def _store(rgb):
        rgb = int(rgb) & 0xFFFFFF
        if session.rgb565:
            # Keep 5/6/5 bits, expanded back to 8 bits the usual way (bit replication).
            r, g, b = (rgb >> 19) & 31, (rgb >> 10) & 63, (rgb >> 3) & 31
            rgb = (((r << 3) | (r >> 2)) << 16) | (((g << 2) | (g >> 4)) << 8) | ((b << 3) | (b >> 2))
        return rgb

    def color_rgb(index):
        c = rgbs[_idx(index)]
        return ((c >> 16) & 255, (c >> 8) & 255, c & 255)

    def set_color(index, rgb):
        rgbs[_idx(index)] = _store(rgb)

    def set_palette(colors, start_color=0):
        start_color = int(start_color)
        if start_color < 0 or start_color + len(colors) > session.palette_size:
            raise ValueError("palette range out of bounds")
        for i, c in enumerate(colors):
            rgbs[start_color + i] = _store(c)

    # rendering & loop
    def render_graphics():
        session.check()
        session.publish()

    def quit():
        st["quit"] = "stop"

    def _dispatch():
        evs = st["queue"][:64]
        del st["queue"][:64]
        st["events"] = evs
        for ev in evs:
            for h in list(st["handlers"].get(ev.type, ())):
                try:
                    h(ev, st["state"])
                except TypeError:
                    h(ev)
        return evs

    def run(update, draw, fps=30, on_exit=None, quit_event_type="quit"):
        if fps <= 0:
            raise ValueError("fps must be > 0")
        m.frame_count = 0
        st["quit"] = None
        reason, exc = "stop", None
        frame_ms = 1000.0 / fps
        try:
            next_at = session.clock.ticks_ms()
            while True:
                session.check()
                for ev in _dispatch():
                    if quit_event_type is not None and ev.type == quit_event_type:
                        st["quit"] = "quit"
                update(m)
                draw(m)
                render_graphics()
                m.frame_count += 1
                if st["quit"]:
                    reason = st["quit"]
                    break
                next_at += frame_ms
                session.sleep_ms(max(0.0, next_at - session.clock.ticks_ms()))
        except KeyboardInterrupt as e:
            reason, exc = "keyboardinterrupt", e
        except AppStopped:
            raise
        except Exception as e:
            reason, exc = "exception", e
            if on_exit:
                on_exit(m, reason, exc)
            raise
        if on_exit:
            on_exit(m, reason, exc)

    class Event:
        __slots__ = ("type", "data", "ts_ms")

        def __init__(self, t, d, ts):
            self.type, self.data, self.ts_ms = t, d, ts

    def on(ev_type, handler):
        st["handlers"].setdefault(ev_type, []).append(handler)

    def off(ev_type, handler):
        hs = st["handlers"].get(ev_type, [])
        if handler in hs:
            hs.remove(handler)

    def emit(ev_type, data=None, ts_ms=None):
        if len(st["queue"]) >= 128:
            st["queue"].pop(0)
        ts = int(session.clock.ticks_ms()) if ts_ms is None else ts_ms
        st["queue"].append(Event(ev_type, data, ts))

    def events():
        return st["events"]

    def state():
        return st["state"]

    for f in (init, destroy, cls, pget, pset, line, rect, rectb, circ, circb, elli, ellib,
              tri, trib, fill, text, clip, camera, dither, pal, color_rgb, set_color,
              set_palette, render_graphics, quit, run, on, off, emit, events, state):
        setattr(m, f.__name__, f)

    if hasattr(session, "add_sounds"):
        session.add_sounds(m)

    def __getattr__(name):
        if name.startswith("__"):
            raise AttributeError(name)

        def unsupported(*a, **k):
            raise NotImplementedError("mugsim: micropyxel.%s is not simulated yet" % name)
        return unsupported

    m.__getattr__ = __getattr__
    return m


# --------------------------------------------------------------------------- audio_service

_VOICE = []


def stand_in_voice(rate=16000, seconds=4):
    """What the simulated microphone hears when there's no real one: quiet room
    noise, and 0.3 s in, someone saying "tsk-boom" into the mug (a click and a
    falling hum, made up here). PCM bytes from the start of the recording."""
    if _VOICE:
        return _VOICE[0]
    import random
    n = rate * seconds
    r = random.Random(7)
    out = bytearray(2 * n)
    for i in range(n):
        t = i / rate - 0.3
        v = r.uniform(-1, 1) * 60
        if 0 <= t < 0.6:
            v += r.uniform(-1, 1) * 9000 * math.exp(-t / 0.01)                       # the click
            if t > 0.05:
                u = t - 0.05
                v += 14000 * math.exp(-u / 0.12) * math.sin(2 * math.pi * (180 * u + 300 * (1 - math.exp(-u / 0.05)) * 0.05))
                v += 5000 * math.exp(-u / 0.08) * math.sin(2 * math.pi * 1100 * u)
        out[2 * i:2 * i + 2] = int(max(-32767, min(32767, v))).to_bytes(2, "little", signed=True)
    _VOICE.append(bytes(out))
    return _VOICE[0]


OPUS_TAG = b"mOp"        # mugsim's stand-in Opus packet: this, then mu-law samples at 16 kHz


def _mulaw_byte(x):
    sign = 0x80 if x < 0 else 0
    x = min(32635, abs(x)) + 132
    exp = min(7, (x >> 7).bit_length() - 1)
    return ~(sign | (exp << 4) | ((x >> (exp + 3)) & 0x0F)) & 0xFF


_MULAW = []
for _b in range(256):
    _u = ~_b & 0xFF
    _t = (((_u & 0x0F) << 3) + 132) << ((_u >> 4) & 7)
    _MULAW.append((132 - _t) if _u & 0x80 else (_t - 132))


def opus_encode(pcm16):
    """mugsim's stand-in Opus packet for 16 kHz mono 16-bit PCM (see make_audio_service)."""
    b = bytes(pcm16)
    return OPUS_TAG + bytes(_mulaw_byte(int.from_bytes(b[i:i + 2], "little", signed=True))
                            for i in range(0, len(b) - 1, 2))


def opus_decode(packet):
    """A stand-in Opus packet back to 48 kHz mono 16-bit PCM, as the mug's decoder gives."""
    packet = bytes(packet)
    if not packet.startswith(OPUS_TAG):
        raise ValueError("mugsim plays only its own stand-in Opus packets (from its recorder), "
                         "not real Opus")
    s16 = [_MULAW[c] for c in packet[len(OPUS_TAG):]]
    out = bytearray()
    for i, a in enumerate(s16):
        b = s16[i + 1] if i + 1 < len(s16) else a
        for k in (0, 1, 2):
            out += int(a + (b - a) * k // 3).to_bytes(2, "little", signed=True)
    return bytes(out)


def _samples(pcm):
    b = bytes(pcm)
    return [int.from_bytes(b[i:i + 2], "little", signed=True) for i in range(0, len(b) - 1, 2)]


def _bands(samples, rate, count, top, noise, amplitude):
    """Bar heights 0..top for `count` log-spaced bands (Goertzel filters, Hann window)."""
    n = len(samples)
    if n < 64:
        return None
    lo, hi = 120.0, min(rate / 2.0 * 0.9, 7000.0)
    win = [0.5 - 0.5 * math.cos(2 * math.pi * i / (n - 1)) for i in range(n)]
    xs = [s * w for s, w in zip(samples, win)]
    out = bytearray(count)
    for k in range(count):
        f = lo * (hi / lo) ** ((k + 0.5) / count)
        c = 2 * math.cos(2 * math.pi * f / rate)
        s1 = s2 = 0.0
        for x in xs:
            s0 = x + c * s1 - s2
            s2, s1 = s1, s0
        mag = math.sqrt(max(0.0, s1 * s1 + s2 * s2 - c * s1 * s2)) / (n / 4.0) / 32768.0
        db = 20 * math.log10(mag + 1e-9)
        v = (db + 66.0) / 60.0 * amplitude - (1.0 - noise) * 0.25
        out[k] = int(max(0.0, min(1.0, v)) * top)
    return out


def make_audio_service(session, out=None, mic=None, queue_ms=200):
    """The firmware's audio_service (S1 Pro): PCM playback and recording. What the
    app plays goes to out(pcm, start) as it's submitted: 48 kHz mono 16-bit
    little-endian bytes, and when (clock ms) the speaker gets to them; the playback queue drains in real time on the session's clock and
    holds queue_ms, so a full queue raises EAGAIN like the mug's. Recording gives
    16 kHz PCM from mic(n) (n samples: n * 2 bytes back, or None for none), else
    stand_in_voice().

    Opus: mugsim has no Opus codec, so its "Opus" packets are a stand-in (OPUS_TAG,
    then the frame as 8-bit mu-law at 16 kHz): the recorder makes them and the
    player plays them, so an app's Opus code runs, but packets from a real mug (or
    a real encoder) are refused. The spectrum analyser is a simple one (Goertzel
    filters on 16 log-spaced bands) that follows the firmware's API; its bar
    heights are close in spirit, not in exact scale."""
    m = types.ModuleType("audio_service")
    now = session.clock.ticks_ms
    st = {"on": False, "input": False, "output": False, "volume": 70, "gain": 25.0,
          "events": [], "handlers": {}, "next_id": 1, "play": None, "rec": None,
          "enc": False, "dec": False, "dump_in": False, "dump_out": False,
          "obs_in": bytearray(), "obs_out": [], "fft": None}

    def need(flag, what):
        session.check()
        if not st["on"] or not st[flag]:
            raise OSError(1, "audio_service: %s needs audio.init(%s=True)" % (what, "enable_" + flag))

    def event(kind, data):
        st["events"].append({"type": kind, "t": int(now()), "data": data})

    class PlaySession:
        def __init__(self, fmt="pcm"):
            self.fmt = fmt
            self.sid = st["next_id"]
            st["next_id"] += 1
            self.st, self.until, self.ending = "playing", now(), False
            st["play"] = self

        def _queued(self):
            return max(0.0, self.until - now())

        def write(self, data, wait=True):
            if self.ending or self.st != "playing":
                raise OSError(22, "audio_service: the session has ended")
            if self.fmt == "opus":
                if isinstance(data, (list, tuple)):
                    for packet in data:
                        self.write(packet, wait)
                    return True
                data = opus_decode(data)
            data = bytes(data)
            if len(data) % 2:
                raise ValueError("PCM needs whole 16-bit samples")
            ms = len(data) / 96.0
            while self._queued() + ms > max(queue_ms, ms):
                if not wait:
                    raise OSError(11, "EAGAIN")
                session.sleep_ms(5)
            start = max(self.until, now())
            self.until = start + ms
            if out is not None and st["volume"]:
                out(data, start)
            if st["dump_out"]:
                st["obs_out"] = [c for c in st["obs_out"] if c[0] + len(c[1]) / 96.0 > now() - 500]
                st["obs_out"].append((start, data))
            return True

        def writev(self, chunks, wait=True):
            n = 0
            for c in chunks:
                try:
                    self.write(c, wait)
                except OSError:
                    break
                n += 1
            return n

        def end(self):
            self.ending = True

        def drain(self, timeout_ms=None):
            self.ending = True
            limit = None if timeout_ms is None or timeout_ms < 0 else now() + timeout_ms
            while self.state() == "draining" and (limit is None or now() < limit):
                session.sleep_ms(5)

        def join(self):
            self.drain()

        def cancel(self):
            if self.st in ("playing", "draining"):
                self._finish("canceled")

        def _finish(self, how):
            self.st = how
            event("play_end", {"session_id": self.sid, "reason": how})
            if st["play"] is self:
                st["play"] = None

        def state(self):
            if self.ending and self.st == "playing":
                self.st = "draining"
            if self.st == "draining" and self._queued() <= 0:
                self._finish("ended")
            return self.st

        def id(self):
            return self.sid

        def error(self):
            return None

    class Player:
        def __init__(self, fmt, sample_rate=48000, frame_ms=60):
            if fmt not in ("pcm", "opus"):
                raise ValueError("format is 'pcm' or 'opus'")
            if sample_rate != 48000:
                raise ValueError("audio_service plays 48 kHz only")
            self.fmt = fmt

        def open_stream(self, mode="replace"):
            need("output", "playback")
            if self.fmt == "opus" and not st["dec"]:
                raise OSError(1, "audio_service: Opus playback needs audio.init(with_opus_decoder=True)")
            if st["play"] is not None:
                st["play"].cancel()
            return PlaySession(self.fmt)

        def play(self, data, mode="replace", blocking=False):
            s = self.open_stream()
            s.write(data, wait=True)
            s.end()
            if blocking:
                s.drain()
            return s

        def stop(self):
            if st["play"] is not None:
                st["play"].cancel()

        def drain(self):
            if st["play"] is not None:
                st["play"].drain()

    class RecordSession:
        def __init__(self, sink, frame_ms, fmt="pcm"):
            self.sid = st["next_id"]
            st["next_id"] += 1
            self.fmt, self.frame_ms = fmt, frame_ms
            self.sink, self.frame = sink, 16 * frame_ms
            self.start, self.taken, self.st = now(), 0, "recording"
            st["rec"] = self

        def _due(self):
            """Frames the microphone has filled by now."""
            heard = int((now() - self.start) * 16) // self.frame
            return heard - self.taken // self.frame

        def _frame(self):
            n = self.frame
            pcm = mic(n) if mic is not None else None
            if pcm is None:
                pcm = stand_in_voice()[2 * self.taken:2 * (self.taken + n)]
            pcm = bytes(pcm)[:2 * n].ljust(2 * n, b"\0")
            if st["gain"] != 25.0:
                # input_gain starts at 25 on the mug (fw 0143, audio.stats(), 2026-12-26), so
                # mugsim takes 25 as the microphone as it comes and scales by gain / 25.
                k = st["gain"] / 25.0
                pcm = b"".join(int(max(-32767, min(32767, int.from_bytes(pcm[i:i + 2], "little", signed=True)
                                                    * k))).to_bytes(2, "little", signed=True)
                               for i in range(0, len(pcm), 2))
            if st["dump_in"]:
                st["obs_in"] = (st["obs_in"] + pcm)[-2 * 4096:]
            if self.fmt == "opus":
                f = {"timestamp": self.taken, "sample_rate": 16000, "frame_ms": self.frame_ms,
                     "payload": opus_encode(pcm)}
            else:
                f = {"timestamp": self.taken, "payload": pcm}
            self.taken += n
            return f

        def read(self, timeout_ms=0):
            session.check()
            if self.sink != "queue":
                raise RuntimeError("read() is for sink='queue'")
            if self.st not in ("recording", "stopping"):
                return None
            if self.fmt == "opus":
                # On the mug (fw 0143, 2026-12-27) Opus through sink="queue" gave read()
                # nothing at all; sink="event" with a record_frame callback works.
                if not st.get("opus_queue_warned"):
                    st["opus_queue_warned"] = True
                    print("mugsim: Opus recording with sink='queue' gives nothing on the mug; "
                          "use sink='event' and a record_frame callback")
                return None
            if self._due() <= 0 and timeout_ms:
                session.sleep_ms(1000.0 * self.frame / 16000 if timeout_ms < 0 else
                                 min(timeout_ms, 1000.0 * self.frame / 16000))
            if self._due() <= 0:
                if self.st == "stopping":
                    self._finish("ended")
                return None
            return self._frame()

        def stop(self):
            if self.st == "recording":
                self.st = "stopping"

        def drain(self, timeout_ms=None):
            self.stop()
            self._finish("ended")

        def cancel(self):
            if self.st in ("recording", "stopping"):
                self._finish("canceled")

        def _finish(self, how):
            self.st = how
            event("record_end", {"session_id": self.sid, "reason": how})

        def close(self):
            if st["rec"] is self:
                st["rec"] = None

        def state(self):
            return self.st

        def id(self):
            return self.sid

    class Recorder:
        def __init__(self, fmt, sample_rate=16000, frame_ms=60):
            if fmt not in ("pcm", "opus"):
                raise ValueError("format is 'pcm' or 'opus'")
            self.fmt, self.frame_ms = fmt, frame_ms

        def start(self, sink="queue"):
            need("input", "recording")
            if self.fmt == "opus" and not st["enc"]:
                raise OSError(1, "audio_service: Opus recording needs audio.init(with_opus_encoder=True)")
            if st["rec"] is not None and st["rec"].st in ("recording", "stopping"):
                raise RuntimeError("a recording is already running")
            return RecordSession(sink, self.frame_ms, self.fmt)

    class SpectrumAnalyzer:
        def __init__(self, fft_size=None, sample_rate=None, pcm_ringbuf_cap=None):
            if fft_size is not None and (not isinstance(fft_size, int) or fft_size <= 0):
                raise ValueError("fft_size must be a positive integer")
            self.fft = fft_size or 512
            self.rate = float(sample_rate or 16000.0)
            self.fps = 30

        def enable_dump_input(self, on):
            st["dump_in"] = bool(on)
            if on:
                st["obs_in"] = bytearray()

        def enable_dump_output(self, on):
            st["dump_out"] = bool(on)
            if on:
                st["obs_out"] = []

        def enable_on_pcm(self, source):
            if source not in (1, 2):
                raise ValueError("enable_on_pcm takes 1 (input) or 2 (output)")
            st["fft"] = source
            return True

        def disable(self):
            st["fft"] = None

        def set_fps(self, fps):
            self.fps = max(1, min(60, int(fps)))

        def _now_samples(self):
            if st["fft"] == 1:
                return _samples(st["obs_in"][-2 * self.fft:]) if st["dump_in"] else []
            if st["fft"] == 2 and st["dump_out"]:
                t, n, got = now(), self.fft, []
                for start, pcm in st["obs_out"]:
                    end = int((t - start) * 48)            # samples of this chunk heard by now
                    if end > 0:
                        got += _samples(pcm[:2 * min(end, len(pcm) // 2)])
                return got[-n:] if t < max((s + len(p) / 96.0) for s, p in st["obs_out"]) + 20 \
                    else []
            return []

        def get_bands_u8(self, max_height, noise=0.8, amplitude=1.5):
            if not 1 <= max_height <= 255:
                raise ValueError("max_height is 1..255")
            got = self._now_samples()
            return _bands(got, self.rate, 16, max_height, noise, amplitude) if got else None

        def get_bands_u8_into(self, out, max_height, noise=0.8, amplitude=1.5):
            bars = self.get_bands_u8(max_height, noise, amplitude)
            if bars is None:
                return 0
            out[:16] = bars
            return 16

        def get_spectrum_major_peak_hz(self):
            bars = self.get_bands_u8(255)
            if not bars or not max(bars):
                return None
            k = max(range(16), key=lambda i: bars[i])
            hi = min(self.rate / 2.0 * 0.9, 7000.0)
            return 120.0 * (hi / 120.0) ** ((k + 0.5) / 16)

        def audio_input_available(self):
            return len(st["obs_in"]) // 2

        def read_audio_input(self, n):
            if n <= 0:
                raise ValueError("n must be positive")
            if len(st["obs_in"]) < 2 * n:
                return None
            got, st["obs_in"] = bytearray(st["obs_in"][:2 * n]), st["obs_in"][2 * n:]
            return got

        def audio_output_available(self):
            return sum(len(p) for _, p in st["obs_out"]) // 2

        def read_audio_output(self, n):
            if n <= 0:
                raise ValueError("n must be positive")
            got = bytearray(b"".join(p for _, p in st["obs_out"]))
            if len(got) < 2 * n:
                return None
            st["obs_out"] = []
            return got[:2 * n]

    class Audio:
        def init(self, *, enable_input, enable_output, with_opus_encoder, with_opus_decoder):
            session.check()
            if not st["on"]:
                st.update(on=True, input=bool(enable_input), output=bool(enable_output),
                          enc=bool(with_opus_encoder), dec=bool(with_opus_decoder))

        def deinit(self):
            if st["play"] is not None:
                st["play"].cancel()
            st.update(on=False, input=False, output=False, play=None, rec=None, events=[], handlers={},
                      enc=False, dec=False, dump_in=False, dump_out=False, obs_in=bytearray(), obs_out=[],
                      fft=None)

        def configure(self, *, output_volume=None, input_gain=None):
            if output_volume is not None:
                if not 0 <= output_volume <= 100:
                    raise ValueError("output_volume is 0..100")
                st["volume"] = int(output_volume)
            if input_gain is not None:
                st["gain"] = float(input_gain)

        def player(self, fmt, sample_rate=48000, frame_ms=60):
            return Player(fmt, sample_rate, frame_ms)

        def recorder(self, fmt, sample_rate=16000, frame_ms=60):
            return Recorder(fmt, sample_rate, frame_ms)

        def spectrum_analyzer(self, *, fft_size=None, sample_rate=None, pcm_ringbuf_cap=None):
            need("output" if st["output"] else "input", "the spectrum analyser")
            return SpectrumAnalyzer(fft_size, sample_rate, pcm_ringbuf_cap)

        def poll(self):
            session.check()
            if st["play"] is not None:
                st["play"].state()
            r = st["rec"]
            if r is not None and r.sink == "event":
                # At most one frame a poll, as on the mug: poll several times a frame.
                if r.st == "recording" and r._due() > 0:
                    f = r._frame()
                    event("record_frame", {"session_id": r.sid, "timestamp": f["timestamp"], "format": r.fmt,
                                           "payload": f["payload"]})
            handlers, n = st["handlers"], 0
            keep = []
            for e in st["events"]:
                if e["type"] in handlers:
                    handlers[e["type"]](e)
                    n += 1
                else:
                    keep.append(e)
            st["events"] = keep
            return n

        def on(self, name, callback):
            if name not in ("vad", "error", "play_end", "record_frame", "record_end"):
                raise ValueError("unknown event %r" % name)
            if callback is None:
                st["handlers"].pop(name, None)
            elif not callable(callback):
                raise ValueError("callback must be callable")
            else:
                st["handlers"][name] = callback

        def get_event(self):
            return st["events"].pop(0) if st["events"] else None

        def wait_event(self, type=None, timeout_ms=None):
            limit = None if timeout_ms is None or timeout_ms < 0 else now() + timeout_ms
            while True:
                self.poll()
                for i, e in enumerate(st["events"]):
                    if type is None or e["type"] == type:
                        return st["events"].pop(i)
                if limit is not None and now() >= limit:
                    return None
                session.sleep_ms(5)

        def stats(self):
            p = st["play"]
            return {"output_volume": st["volume"], "input_gain": st["gain"],
                    "playback_queue_ms": int(p._queued()) if p else 0}

        def get_playback_queue_depths(self):
            p = st["play"]
            return (int(p._queued() // 20) if p else 0), 0

    m.audio = Audio()
    m.state = st
    return m


# --------------------------------------------------------------------------- time

def make_time(session):
    """A `time` module: real behaviour for other threads, virtual + MicroPython API for the app."""
    m = types.ModuleType("time")
    for k in dir(_rt):
        if not k.startswith("__"):
            setattr(m, k, getattr(_rt, k))
    clock = session.clock

    def _tuple(secs):
        t = _rt.gmtime(secs)
        return (t.tm_year, t.tm_mon, t.tm_mday, t.tm_hour, t.tm_min, t.tm_sec, t.tm_wday, t.tm_yday)

    def gmtime(secs=None):
        if not session.in_app():
            return _rt.gmtime(secs)
        return _tuple(clock.epoch() if secs is None else secs)

    def localtime(secs=None):
        # The device has no time zone: localtime == gmtime.
        if not session.in_app():
            return _rt.localtime(secs)
        return _tuple(clock.epoch() if secs is None else secs)

    def mktime(t):
        if not session.in_app():
            return _rt.mktime(t)
        return calendar.timegm(tuple(t[:6]) + (0, 0, 0))

    def time_():
        if not session.in_app():
            return _rt.time()
        session.check()
        return int(clock.epoch())

    def time_ns():
        if not session.in_app():
            return _rt.time_ns()
        return int(clock.epoch() * 1e9)

    def sleep(s):
        if not session.in_app():
            return _rt.sleep(s)
        session.sleep_ms(float(s) * 1000.0)

    def sleep_ms(ms):
        session.sleep_ms(ms)

    def sleep_us(us):
        session.sleep_ms(us / 1000.0)

    TICKS_PERIOD = 1 << 30

    def ticks_ms():
        session.check()
        return int(clock.ticks_ms()) % TICKS_PERIOD

    def ticks_us():
        session.check()
        return int(clock.ticks_ms() * 1000) % TICKS_PERIOD

    def ticks_diff(a, b):
        return ((a - b + TICKS_PERIOD // 2) % TICKS_PERIOD) - TICKS_PERIOD // 2

    def ticks_add(t, d):
        return (t + d) % TICKS_PERIOD

    m.gmtime, m.localtime, m.mktime, m.time, m.time_ns = gmtime, localtime, mktime, time_, time_ns
    m.sleep, m.sleep_ms, m.sleep_us = sleep, sleep_ms, sleep_us
    m.ticks_ms, m.ticks_us, m.ticks_cpu = ticks_ms, ticks_us, ticks_us
    m.ticks_diff, m.ticks_add = ticks_diff, ticks_add
    return m


def make_requests(session):
    """The firmware's `requests` (micropython-lib) on top of urllib: real network calls."""
    import json as _json
    import urllib.error
    import urllib.request

    m = types.ModuleType("requests")

    class Response:
        def __init__(self, status, reason, headers, body):
            self.status_code = status
            self.reason = reason.encode() if isinstance(reason, str) else reason
            self.headers = headers
            self.encoding = "utf-8"
            self._body = body
            self.raw = None

        @property
        def content(self):
            return self._body

        @property
        def text(self):
            return self._body.decode(self.encoding)

        def json(self):
            return _json.loads(self._body)

        def close(self):
            self._body = b""

    def request(method, url, data=None, json=None, headers=None, stream=None, auth=None,
                timeout=None, parse_headers=True, ssl_context=None):
        session.check()
        assert not (data is not None and json is not None)
        headers = dict(headers or {})
        if json is not None:
            data = _json.dumps(json).encode()
            headers.setdefault("Content-Type", "application/json")
        elif isinstance(data, str):
            data = data.encode()
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return Response(r.status, r.reason, dict(r.headers.items()), r.read())
        except urllib.error.HTTPError as e:  # like the device: 4xx/5xx still return a Response
            return Response(e.code, e.reason, dict(e.headers.items()), e.read())
        except (urllib.error.URLError, TimeoutError) as e:
            raise OSError(str(getattr(e, "reason", e)))

    m.request = request
    for verb in ("head", "get", "post", "put", "patch", "delete"):
        setattr(m, verb, (lambda v: lambda url, **kw: request(v.upper(), url, **kw))(verb))
    return m


def make_esp32(nvs_store):
    """Just the esp32 module's NVS key-value storage, kept in `nvs_store` (a dict
    owned by the simulator), so it survives app restarts like the real NVS
    survives redeploys. Other esp32 calls raise AttributeError."""
    m = types.ModuleType("esp32")

    class NVS:
        def __init__(self, namespace):
            if not isinstance(namespace, str) or not 0 < len(namespace) <= 15:
                raise ValueError("NVS namespace must be 1-15 characters")
            self.ns = nvs_store.setdefault(namespace, {})
            self.pending = {}

        def _get(self, key):
            if key in self.pending:
                value = self.pending[key]
            elif key in self.ns:
                value = self.ns[key]
            else:
                raise OSError(-4354, "ESP_ERR_NVS_NOT_FOUND")
            return value

        def set_i32(self, key, value):
            self.pending[key] = int(value)

        def get_i32(self, key):
            return int(self._get(key))

        def set_blob(self, key, value):
            self.pending[key] = bytes(value)

        def get_blob(self, key, buffer):
            value = self._get(key)
            if len(value) > len(buffer):
                raise OSError(-4364, "ESP_ERR_NVS_INVALID_LENGTH")
            buffer[:len(value)] = value
            return len(value)

        def erase_key(self, key):
            self._get(key)
            self.pending[key] = None

        def commit(self):
            for k, v in self.pending.items():
                if v is None:
                    self.ns.pop(k, None)
                else:
                    self.ns[k] = v
            self.pending.clear()

    m.NVS = NVS

    def __getattr__(name):
        raise AttributeError("mugsim: esp32.%s is not simulated (only NVS)" % name)

    m.__getattr__ = __getattr__
    return m


def make_g_sensor(session, tilt):
    """The motion sensor, held at the angles in `tilt` ([pitch, roll] in degrees,
    set from the simulator page, and optionally a third item: shake until this
    time.monotonic()). pitch + = rim tipped to the left, roll + = rim tipped away
    from you, as measured on the mug. Readings are steady: no noise, no gyro, no
    events."""
    m = types.ModuleType("g_sensor")
    m.STATUS_OK = 0
    for i, name in enumerate(("NO_MOTION", "ANY_MOTION", "FLAT", "ORIENTATION", "STEP_DETECTOR",
                              "STEP_COUNTER", "SIG_MOTION", "TILT", "TAP")):
        setattr(m, "EVENT_" + name, 1 << i)

    def accel():
        p, r = math.radians(tilt[0]), math.radians(tilt[1])
        # Upright at rest is (0, 0, 1) g; tipping left gives -x, tipping toward you -y.
        x, y, z = -math.sin(p), math.sin(r), math.cos(p) * math.cos(r)
        if len(tilt) > 2 and _rt.monotonic() < tilt[2]:
            # A shake, about six strokes a second: the force swings from over 2 g
            # (and to one side) to almost none.
            n = int(_rt.monotonic() * 12)
            side = 1 if n % 4 == 0 else -1
            jolt = (1.2 * side, 0.3 * side, 1.1) if n % 2 == 0 else (0.0, 0.0, -1.0)
            x, y, z = x + jolt[0], y + jolt[1], z + jolt[2]
        return x, y, z

    def get_accel():
        session.check()
        return accel()

    def get_euler():
        session.check()
        return yaw(), float(tilt[0]), float(tilt[1])        # yaw, pitch, roll

    def yaw():
        """tilt[3] is the mug's turn on the table; tilt[4] a turn under way:
        (start, seconds, degrees), on the monotonic clock (like a shake)."""
        if len(tilt) < 5:
            return 0.0
        if tilt[4]:
            start, secs, deg = tilt[4]
            f = min(1.0, (_rt.monotonic() - start) / secs)
            if f >= 1.0:
                tilt[3], tilt[4] = (tilt[3] + deg) % 360.0, None
            else:
                return (tilt[3] + deg * f) % 360.0
        return float(tilt[3]) % 360.0

    def get_attitude():
        session.check()
        return get_euler() + (0.0, 0.0, 0.0) + accel()     # + gyro, accel

    m.init = lambda *a, **k: True
    m.deinit = m.on = m.off = lambda *a, **k: None
    m.is_ready = lambda: m.STATUS_OK
    m.poll_events = lambda: 0
    m.get_accel, m.get_euler, m.get_attitude = get_accel, get_euler, get_attitude
    m.get_gyro = lambda: (0.0, 0.0, 0.0)
    m.get_quaternion = lambda: (1.0, 0.0, 0.0, 0.0)
    return m


def make_mpyvm_event(log):
    """mpyvm_event: report(code, value=0, message="") sends an app's event up to the
    Bot and WebApp. On the mug, INFO arrives as an mpyVmEvent carrying the message
    (63 bytes at most) and ERROR as an mpyVmError; here they go to the log. The
    constants are the mug's own (read by inputprobe)."""
    m = types.ModuleType("mpyvm_event")
    for name, value in (("INFO", 1), ("HTTP_STATUS", 2), ("DOWNLOAD_PROGRESS", 3),
                        ("INSTALL_PROGRESS", 4), ("STAGE", 5), ("ERROR", 6)):
        setattr(m, name, value)

    def report(code, value=0, message=b""):
        if isinstance(message, str):
            message = message.encode()
        message = bytes(message).split(b"\0", 1)[0][:63].decode("utf-8", "ignore")
        if code == m.INFO:
            log("mpyVmEvent to the Bot and WebApp: %s" % (message or value))
        elif code == m.ERROR:
            log("mpyVmError to the Bot and WebApp: INSTALL_ERROR:%d" % value)
        return True

    m.report = report
    return m


def make_mpy_message(session):
    """Messages from the Bot (rpc.pushMessage): the app registers a callback with
    onMessage(fn), and fn(text) runs the next time the app calls into the device.
    (On the mug, firmware 01.01.0143, the firmware calls it with one argument, the
    pushMessage text as a str: confirmed 2026-12-27 by the launcher.)"""
    m = types.ModuleType("mpy_message")

    def onMessage(callback):
        session.on_message = callback

    m.onMessage = onMessage
    return m


def make_micropython():
    m = types.ModuleType("micropython")
    m.const = lambda x: x
    m.native = m.viper = m.bytecode = lambda f: f
    m.mem_info = lambda *a: print("mugsim: mem_info not available")
    m.opt_level = lambda *a: 0
    m.alloc_emergency_exception_buf = lambda n: None
    m.schedule = lambda f, arg: f(arg)
    return m


def install_global_shims():
    """MicroPython-only helpers on CPython modules the app imports itself."""
    import gc
    if not hasattr(gc, "mem_free"):
        gc.mem_free = lambda: 8 * 1024 * 1024
        gc.mem_alloc = lambda: 0
        gc.threshold = lambda *a: -1
    if not hasattr(sys, "print_exception"):
        sys.print_exception = lambda e, f=None: traceback.print_exception(
            type(e), e, e.__traceback__, file=f or sys.stdout)
