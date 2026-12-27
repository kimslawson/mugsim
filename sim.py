"""mugsim - run a PixelMug Studio project's MPY code on your Mac.

    python3 mugsim/sim.py <project dir> [--port 8732] [--speed 1] [--start 2026-12-21T16:00Z] [--no-watch]
                          [--palette 255] [--rgb565]

Open http://localhost:8732 for the live 32x16 display, the touch area (click or
hold the pad, or use the space bar), clock speed controls and the device log.
Editing files under <project>/mpy restarts the app automatically (like Studio's
Restart agent with auto-run on).
"""
import argparse
import builtins
import datetime as dt
import json
import re
import os
import shutil
import sys
import tempfile
import threading
import time as real_time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.dont_write_bytecode = True  # never leave __pycache__ in mpy/ (Studio would upload it)
sys.path.insert(0, HERE)
import fakes  # noqa: E402

REAL_TIME_MODULE = sys.modules["time"]
SHADOWED = ("micropyxel", "mpy_button", "micropython", "time", "requests", "urequests", "esp32",
            "g_sensor", "mpy_message", "mpyvm_event", "audio_service")


# --------------------------------------------------------------------------- log

class Log:
    """Ring buffer of device-log lines, stamped with the virtual UTC time."""

    def __init__(self, clock, size=2000):
        self.clock = clock
        self.lines = []
        self.seq = 0
        self.size = size
        self.lock = threading.Lock()

    def add(self, text, kind="app"):
        stamp = dt.datetime.fromtimestamp(self.clock.epoch(), dt.timezone.utc).strftime("%H:%M:%S")
        with self.lock:
            for line in str(text).rstrip("\n").split("\n"):
                self.seq += 1
                self.lines.append({"seq": self.seq, "t": stamp, "kind": kind, "text": line})
            del self.lines[:-self.size]
        sys.__stdout__.write("[%s] %s\n" % (stamp, text.rstrip("\n")))

    def since(self, seq):
        with self.lock:
            return [line for line in self.lines if line["seq"] > seq], self.seq


class AppStdout:
    """Sends prints from the app thread to the device log; others pass through."""

    def __init__(self, runner):
        self.runner = runner
        self.buf = {}

    def write(self, s):
        t = threading.current_thread()
        session = self.runner.session
        if session is None or t is not session.thread:
            return sys.__stdout__.write(s)
        b = self.buf.get(t, "") + s
        while "\n" in b:
            line, b = b.split("\n", 1)
            self.runner.log.add(line)
        self.buf[t] = b
        return len(s)

    def flush(self):
        sys.__stdout__.flush()


# --------------------------------------------------------------------------- sound

class AudioHub:
    """What the app plays (audio_service PCM, 48 kHz), for the page to fetch and
    play, and what the page's microphone hears (16 kHz), for the app to record."""

    KEEP = 100          # chunks kept for the page (a couple of seconds)

    def __init__(self):
        self.lock = threading.Lock()
        self.chunks, self.seq = [], 0
        self.mic, self.mic_at = bytearray(), 0.0

    def play(self, pcm, start=None):
        with self.lock:
            self.seq += 1
            self.chunks.append((self.seq, pcm))
            del self.chunks[:-self.KEEP]

    def since(self, seq):
        """(PCM played after seq, the latest seq). A new listener (seq < 0) starts now."""
        with self.lock:
            if seq < 0:
                return b"", self.seq
            return b"".join(c for n, c in self.chunks if n > seq), self.seq

    def hear(self, pcm):
        with self.lock:
            self.mic += pcm
            del self.mic[:-16000 * 2 * 3 // 10]          # never more than 0.3 s behind
            self.mic_at = real_time.monotonic()

    def mic_read(self, n):
        """n samples from the page's microphone, or None when it isn't on."""
        with self.lock:
            if real_time.monotonic() - self.mic_at > 1.0:
                return None
            take = bytes(self.mic[:2 * n])
            del self.mic[:2 * n]
        return take.ljust(2 * n, b"\0")


# --------------------------------------------------------------------------- runner

class Runner:
    def __init__(self, project, clock, palette_size=fakes.PALETTE_SIZE, rgb565=False):
        self.palette_size, self.rgb565 = palette_size, rgb565
        self.tilt = [0.0, 0.0, 0.0, 0.0, None]  # pitch, roll (degrees), shake until (monotonic), yaw, a turn under way
        self.nvs = {}  # simulated NVS: survives app restarts, like the real one survives redeploys
        self.mpy = os.path.join(os.path.abspath(project), "mpy")
        if not os.path.isfile(os.path.join(self.mpy, "__main__.py")):
            raise SystemExit("No mpy/__main__.py in %s" % project)
        self.clock = clock
        self.log = Log(clock)
        self.session = None
        self.status = "stopped"
        self.powered = True     # the Mug card's Power off / Power on
        self.audio = AudioHub()
        self.lock = threading.Lock()
        fakes.install_global_shims()
        sys.stdout = AppStdout(self)

    def start(self):
        with self.lock:
            self._stop_locked("restart")
            session = fakes.Session(self.clock, self.palette_size, self.rgb565)
            session.button.on_long_press = lambda: self.stop("long press (firmware exit)")
            self.session = session
            t = threading.Thread(target=self._run, args=(session,), daemon=True, name="mpy-app")
            session.thread = t
            self.status = "running"
            t.start()

    def stop(self, reason="stopped"):
        with self.lock:
            self._stop_locked(reason)

    def factory_reset(self):
        """Like removing the mug from your Bubble account: everything apps saved in
        NVS is erased (on the mug, Wi-Fi and other settings too). The app then
        starts as on a new mug, if the mug is on."""
        self.stop("factory reset")
        self.nvs.clear()            # the same dict esp32.NVS uses: cleared in place
        self.log.add("Factory reset: NVS erased", "sim")
        if self.powered:
            self.start()

    def power(self, on):
        """Off: the app stops and the screen goes dark; NVS is kept, as on the mug.
        On: the app starts, as the mug does with auto-start on."""
        if on == self.powered:
            return
        self.powered = on
        if on:
            self.log.add("Mug powered on", "sim")
            self.start()
            return
        self.stop("power off")
        self.log.add("Mug powered off", "sim")
        s = self.session
        if s is not None:
            s.fb[:] = bytes(len(s.fb))
            s.publish()
        self.status = "off"

    def _stop_locked(self, reason):
        s = self.session
        if s is None or s.thread is None or not s.thread.is_alive():
            return
        s.stop_reason = reason
        s.thread.join(timeout=3)
        if s.thread.is_alive():
            self.log.add("App did not stop within 3 s (busy loop without sleep?)", "sim")

    def _run(self, session):
        home = os.path.expanduser("~")
        shown = "~" + self.mpy[len(home):] if self.mpy.startswith(home + os.sep) else self.mpy
        self.log.add("Program started (%s)" % shown, "sim")    # ~ keeps names out of screenshots
        before = set(sys.modules)
        sys.modules["micropyxel"] = fakes.make_micropyxel(session)
        sys.modules["mpy_button"] = session.button.module()
        sys.modules["micropython"] = fakes.make_micropython()
        sys.modules["requests"] = sys.modules["urequests"] = fakes.make_requests(session)
        sys.modules["esp32"] = fakes.make_esp32(self.nvs)
        sys.modules["g_sensor"] = fakes.make_g_sensor(session, self.tilt)
        sys.modules["mpy_message"] = fakes.make_mpy_message(session)
        sys.modules["mpyvm_event"] = fakes.make_mpyvm_event(lambda text: self.log.add(text, "event"))
        session.audio = sys.modules["audio_service"] = fakes.make_audio_service(
            session, self.audio.play, self.audio.mic_read)
        sys.modules["time"] = fakes.make_time(session)
        # Run from a fresh copy of mpy/, like Studio uploading it to the mug: files the
        # app writes (caches, recordings) land in the copy, never in the project.
        workdir = tempfile.mkdtemp(prefix="mugsim-app-")
        shutil.copytree(self.mpy, workdir, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", ".*"))
        sys.path.insert(0, workdir)
        os.chdir(workdir)  # the device runs with cwd = app root
        status = "exited"
        try:
            path = os.path.join(workdir, "__main__.py")
            with open(path) as fh:
                code = compile(fh.read(), path, "exec")
            exec(code, {"__name__": "__main__", "__file__": "/__main__.py", "__builtins__": builtins})
            self.log.add("Program finished", "sim")
        except fakes.AppStopped as e:
            status = "stopped: %s" % e
            self.log.add("App stopped: %s" % e, "sim")
        except SystemExit as e:
            self.log.add("Program exited (%s)" % e, "sim")
        except BaseException:
            status = "crashed"
            self.log.add(traceback.format_exc(), "error")
        finally:
            sys.path.remove(workdir)
            os.chdir(HERE)
            shutil.rmtree(workdir, ignore_errors=True)
            for name in set(sys.modules) - before:
                sys.modules.pop(name, None)
            for name in SHADOWED:
                sys.modules.pop(name, None)
            sys.modules["time"] = REAL_TIME_MODULE
            if self.session is session:
                self.status = status


def watch(runner, interval=1.0):
    def snapshot():
        out = {}
        for root, dirs, files in os.walk(runner.mpy):
            dirs[:] = [d for d in dirs if d != "__pycache__" and not d.startswith(".")]
            for f in files:
                if f.endswith(".pyc") or f.startswith("."):
                    continue
                p = os.path.join(root, f)
                try:
                    out[p] = os.stat(p).st_mtime
                except OSError:
                    pass
        return out

    last = snapshot()
    while True:
        real_time.sleep(interval)
        now = snapshot()
        if now != last:
            last = now
            if not runner.powered:
                runner.log.add("mpy/ changed - it runs when the mug is powered on", "sim")
                continue
            runner.log.add("mpy/ changed - redeploying", "sim")
            runner.start()


def ticker(runner):
    while True:
        s = runner.session
        if s is not None:
            s.button.tick()
        real_time.sleep(0.02)


# --------------------------------------------------------------------------- http

def make_handler(runner, ui_path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            # A page on this computer (an app's WebApp in development, say Dialogue's)
            # may send messages and read the log, as the Bot and WebApp would on a mug.
            origin = self.headers.get("Origin") or ""
            if re.match(r"^http://(localhost|127\.0\.0\.1)(:\d+)?$", origin):
                self.send_header("Access-Control-Allow-Origin", origin)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path, _, query = self.path.partition("?")
            if path in ("/", "/index.html"):
                with open(ui_path, "rb") as fh:
                    body = fh.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path == "/state":
                params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
                since = int(params.get("since", 0))
                fv = int(params.get("fv", -1))
                s = runner.session
                lines, seq = runner.log.since(since)
                out = {"status": runner.status, "speed": runner.clock.speed,
                       "epoch": runner.clock.epoch(), "logs": lines, "logseq": seq,
                       "project": os.path.basename(os.path.dirname(runner.mpy)),
                       "pressed": bool(s and s.button.pressed), "fv": -1, "powered": runner.powered,
                       "audio": runner.audio.seq, "recording": False}
                if s is not None and getattr(s, "audio", None) is not None:
                    rec = s.audio.state["rec"]
                    out["recording"] = rec is not None and rec.st == "recording"
                if s is not None:
                    with s.frame_lock:
                        out["fv"] = s.frame_version
                        if s.frame_version != fv:
                            out["frame"] = s.frame.hex()
                self._json(out)
                return
            if path == "/audio":
                params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
                body, seq = runner.audio.since(int(params.get("since", -1)))
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Seq", str(seq))
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self._json({"error": "not found"}, 404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if self.path == "/mic":                     # 16 kHz PCM from the page's microphone
                runner.audio.hear(self.rfile.read(length))
                self._json({"ok": True})
                return
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                body = {}
            s = runner.session
            if self.path == "/touch":
                if s is not None:
                    (s.button.press if body.get("down") else s.button.release)()
                self._json({"ok": True})
            elif self.path == "/message":
                text = str(body.get("text", ""))
                if runner.session is not None and runner.status == "running":
                    runner.session.inbox.append(text)
                    runner.log.add("Message to the app: %s" % text, "sim")
                    self._json({"ok": True})
                else:
                    runner.log.add("Message not delivered, the app isn't running (Restart starts it): %s"
                                   % text, "error")
                    self._json({"ok": False, "error": "the app isn't running"})
            elif self.path == "/shake":
                runner.tilt[2] = real_time.monotonic() + max(0.1, min(5.0, float(body.get("seconds", 1.0))))
                self._json({"ok": True})
            elif self.path == "/factory-reset":
                runner.factory_reset()
                self._json({"ok": True})
            elif self.path == "/power":
                runner.power(bool(body.get("on")))
                self._json({"ok": True})
            elif self.path == "/turn":
                deg = max(-1080.0, min(1080.0, float(body.get("degrees", 360))))
                secs = max(0.1, min(10.0, float(body.get("seconds", 2.0))))
                runner.tilt[4] = (real_time.monotonic(), secs, deg)
                self._json({"ok": True})
            elif self.path == "/tilt":
                runner.tilt[0] = max(-90.0, min(90.0, float(body.get("pitch", 0))))
                runner.tilt[1] = max(-90.0, min(90.0, float(body.get("roll", 0))))
                self._json({"ok": True})
            elif self.path == "/speed":
                runner.clock.set_speed(float(body.get("speed", 1)))
                runner.log.add("Clock speed x%g" % runner.clock.speed, "sim")
                self._json({"ok": True})
            elif self.path == "/time":
                if body.get("now"):
                    runner.clock.set_epoch(real_time.time())
                else:
                    when = dt.datetime.fromisoformat(body["iso"].replace("Z", "+00:00"))
                    if when.tzinfo is None:
                        when = when.replace(tzinfo=dt.timezone.utc)
                    runner.clock.set_epoch(when.timestamp())
                runner.log.add("Clock set to %s UTC" % dt.datetime.fromtimestamp(
                    runner.clock.epoch(), dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), "sim")
                self._json({"ok": True})
            elif self.path == "/restart":
                runner.power(True) if not runner.powered else runner.start()
                self._json({"ok": True})
            elif self.path == "/stop":
                runner.stop("stopped from simulator")
                self._json({"ok": True})
            else:
                self._json({"error": "not found"}, 404)

    return Handler


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", help="PixelMug Studio project directory (contains mpy/)")
    ap.add_argument("--port", type=int, default=8732)
    ap.add_argument("--speed", type=float, default=1.0, help="virtual clock speed multiplier")
    ap.add_argument("--start", help="start the virtual UTC clock at this ISO time")
    ap.add_argument("--no-watch", action="store_true", help="don't restart on mpy/ changes")
    ap.add_argument("--palette", type=int, default=fakes.PALETTE_SIZE,
                    help="palette entries the fake firmware accepts (e.g. 16)")
    ap.add_argument("--rgb565", action="store_true", help="store palette colours at RGB565 precision")
    args = ap.parse_args()

    start = None
    if args.start:
        when = dt.datetime.fromisoformat(args.start.replace("Z", "+00:00"))
        if when.tzinfo is None:
            when = when.replace(tzinfo=dt.timezone.utc)
        start = when.timestamp()
    clock = fakes.VirtualClock(start, args.speed)
    runner = Runner(args.project, clock, max(16, min(255, args.palette)), args.rgb565)
    runner.start()
    threading.Thread(target=ticker, args=(runner,), daemon=True).start()
    if not args.no_watch:
        threading.Thread(target=watch, args=(runner,), daemon=True).start()

    server = ThreadingHTTPServer(("127.0.0.1", args.port),
                                 make_handler(runner, os.path.join(HERE, "ui.html")))
    sys.__stdout__.write("mugsim: http://localhost:%d  (project %s)\n" % (args.port, args.project))
    sys.__stdout__.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        runner.stop("simulator shut down")


if __name__ == "__main__":
    main()
