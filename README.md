# mugsim

A desktop stand-in for a PixelMug S1, for trying a Studio project's `mpy/` code
without the mug. It runs your unmodified `mpy/__main__.py` in desktop Python with
fake firmware modules, and shows the 32×16 display, the touch area, the clock and
the device log in a browser page. It needs Python 3.9 or newer and nothing else.

![mugsim running the hello example: confetti after a shake, the marble rolled into the corner by a tilt, with the clock, app, mug, sound and log controls beside it](screenshot.png)

```sh
git clone https://github.com/kimslawson/mugsim && cd mugsim
python3 sim.py examples/hello
# then open http://localhost:8732
```

Give it your own project's folder (the one with `mpy/` in it) instead of
`examples/hello`. `pip install .` adds a `mugsim` command that works anywhere.

To make a demo GIF of your app, see [mugreel](https://github.com/kimslawson/mugreel),
which films apps on the same simulated mug.

Options: `--port 8732`, `--speed 60` (virtual clock multiplier), `--start 2026-12-21T16:00Z`
(start the UTC clock at a given time), `--no-watch`, and two firmware variants:
`--palette 16` (only that many palette entries accepted; others raise `ValueError`) and
`--rgb565` (palette colours stored at 5/6/5-bit precision).

## New to this? Step by step

1. **Check that you have Python.** In a terminal (Terminal on a Mac, PowerShell on
   Windows), type `python3 --version`, or `py --version` on Windows. You need 3.9 or
   newer. If it's missing, install it from [python.org](https://www.python.org/downloads/).
2. **Get mugsim.** Either `git clone https://github.com/kimslawson/mugsim`, or on GitHub
   press **Code → Download ZIP** and unzip it. Then `cd` into the `mugsim` folder.
3. **Try the example**: `python3 sim.py examples/hello` (on Windows, `py sim.py
   examples/hello`), and open <http://localhost:8732> in a browser. Click and release the
   touch pad (or press the space bar) to tap, hold the arrow keys or drag the round tilt
   pad to tilt, and press S to shake.
4. **Run your own app.** Give mugsim the folder that has `mpy/__main__.py` in it, such as
   a PixelMug Studio project: `python3 sim.py path/to/my-app`. Each time you save a file
   in `mpy/`, the app starts again, as if you'd redeployed it.
5. **Stop it** with Ctrl+C in the terminal.

## What you get

- **Display**: the live 32×16 frame, redrawn whenever the app calls `render_graphics()`
  (directly or through `run()`).
- **Touch area**: click and hold the pad, or use the space bar. Gestures are recognised
  like the firmware: a touch of at least 50 ms is a `"click"` (queued 250 ms after
  release), a second touch within 250 ms makes it a `"double"`, and holding for 1 s
  exits the app, like the firmware's long-press exit.
- **Clock**: real time, or ×10 to ×3600. Ticks, sleeps, `run()` frame pacing and
  `time.gmtime()` all follow the virtual clock, so a one-minute update loop runs once
  a second at ×60. **Set** jumps the UTC clock (like the firmware syncing time) and
  **Now** returns it to the real time.
- **Tilt**: drag the round pad under the mug to tip it any amount up to 30°, or hold the
  arrow keys (or the tilt buttons) to tip it 25°: ← / → rim to the left / right (pitch),
  ↑ / ↓ rim away from / toward you (roll). Let go and it stands level. **Shake** (or the S key)
  shakes it for a second. **Turn** (or the T key) turns it a full circle on the table over
  2 s, its yaw (mugui's `"spin"`). Apps read it through the fake `g_sensor`.
- **Messages**: the box under the tilt pad sends text to the app as its Bot's `pushMessage` would
  (see `mpy_message` below).
- **Mug**: **Power off** stops the app and darkens the screen (what it saved in NVS stays, as
  on the mug); **Power on** starts it again, as the mug does with auto-start on.
  **Factory reset** (it asks first) erases what apps saved in NVS and starts the app as on a new
  mug, as removing the mug from your Bubble account does.
- **Sound**: **Sound on** plays what the app sends through `audio_service` (PCM). Tick
  *as the mug's speaker* to hear it as the mug's small speaker plays it: faint below 1 kHz
  (about −15 dB at 800 Hz, −28 dB at 500 Hz, −40 dB at 315 Hz, as measured on 2026-12-26)
  and a little down above 8 kHz.
  **Mic on** lets the app record from your computer's microphone. While it's off, a
  recording hears a made-up "tsk-boom" 0.3 s in.
- **Log**: everything the app prints, plus tracebacks, stamped with device UTC time.
- **Redeploy on save**: changing anything under `mpy/` restarts the app, like
  Studio's Restart agent with auto-run on. **Restart** and **Stop** do it by hand.

## Simulated APIs

| Module | Covered |
| --- | --- |
| `micropyxel` | `init`, `destroy`, constants, `cls`, `pget`, `pset`, `line`, `rect(b)`, `circ(b)`, `elli(b)`, `tri(b)`, `fill`, `text` (built-in font only), `clip`, `camera`, `dither`, `pal`, `color_rgb`, `set_color`, `set_palette` (255 entries by default), `render_graphics`, `run`, `quit`, `frame_count`, `on`/`off`/`emit`/`events`/`state` |
| `mpy_button` | `get`, `get_event`, `clear`, `available`, `is_pressed`, `stats` |
| `time` | `gmtime`, `localtime` (= UTC, like the device), `mktime`, `time`, `sleep`, `sleep_ms`, `sleep_us`, `ticks_ms`, `ticks_us`, `ticks_diff`, `ticks_add` |
| `requests` / `urequests` | `request`, `get`, `post`, … with `status_code`, `text`, `content`, `json()`, `close()`: real network calls through urllib (HTTP/1.1, unlike the device's HTTP/1.0) |
| `g_sensor` | `init`, `deinit`, `is_ready`, `get_euler`, `get_attitude`, `get_accel` from the tilt controls (pitch + = rim to the left, roll + = rim away, as on the mug), and yaw from the turn control; `get_gyro` and `get_quaternion` at rest; no events |
| `esp32` | `NVS` only (`set_blob` / `get_blob`, `set_i32` / `get_i32`, `erase_key`, `commit`): kept in memory, survives app restarts and redeploys while mugsim runs |
| `audio_service` | S1 Pro audio: `init`, `deinit`, `configure`, `poll`, `on`, `get_event`, `wait_event`, `stats`, `get_playback_queue_depths`; PCM `player` (`play`, `open_stream`, `write`/`writev` with a 200 ms queue that drains in real time, so a full one raises `EAGAIN` as on the mug, `end`, `drain`, `cancel`, `state`) and PCM `recorder` (16 kHz, `sink="queue"` or `"event"`). `input_gain` starts at 25, as on the mug (`stats()` reports it), and 25 leaves the microphone as it comes: other gains scale it by gain / 25, clipping as they go. Opus `player` and `recorder` too, with a stand-in codec: mugsim's "Opus" packets are 8-bit mu-law (`fakes.opus_encode` / `opus_decode`), so an app's Opus code runs, but real Opus packets are refused. As on the mug, Opus recording gives packets only through `sink="event"` (with `"queue"`, `read()` gives nothing), and each `poll()` hands over at most one frame. A simple `spectrum_analyzer` with the firmware's API (`enable_dump_input`/`_output`, `enable_on_pcm`, `get_bands_u8`, `get_spectrum_major_peak_hz`, `read_audio_input`/`_output`): Goertzel filters on 16 log-spaced bands, close in spirit to the mug's bars, not in exact scale. No VAD |
| `micropython` | `const` and no-op decorators (so `@micropython.viper` code runs as plain Python: give it `ptr8`/`ptr16`/`ptr32` stand-ins, such as memoryview casts) |
| `mpy_message` | `onMessage(callback)`: text typed in the page's message box (as a Bot's `pushMessage` would send it) is passed to `callback(text)` the next time the app calls into the device. On the mug (firmware 01.01.0143, 2026-12-27) the firmware calls it the same way: one argument, the `pushMessage` text as a str |
| `mpyvm_event` | `report(code, value, message)`: what an app sends up to the Bot and WebApp. `INFO` goes to the log, in green, as the `mpyVmEvent` they'd get (63 bytes at most, as on the mug); `ERROR` as the `mpyVmError`. The constants are the mug's |
| `gc`, `sys` | `gc.mem_free()` (reports a fixed 8 MB), `sys.print_exception()` |

Each run starts from a fresh temporary copy of `mpy/`, like Studio uploading it to
the mug, so files the app writes (caches, recordings) never land in your project.

Any other `micropyxel` call (images, tilemaps, sound, BDF fonts) raises
`NotImplementedError` naming the call. PixelDust, BLE and networking modules
are not simulated.

## Two mugs at once

Each mugsim is one mug, so run one per mug, each on its own port, and open each page in
its own window:

```sh
python3 sim.py examples/pair --port 8732
python3 sim.py examples/pair --port 8733
python3 examples/relay.py 8732 8733
```

On real mugs a Bot sits between them. A mug's `mpyvm_event.report(INFO, ...)` reaches the
Bot as an `mpyVmEvent`, and the Bot can `pushMessage` another mug, whose
`mpy_message.onMessage` callback gets the text. With mugsims, `examples/relay.py` plays
the Bot: every report one mug makes goes, as it is, to all the others, and it prints
each one it passes on. [examples/pair](examples/pair/mpy/__main__.py) is made for it: tap
one mug and the other lights up in its colour and counts the pokes (a double tap picks
another colour). Each mug keeps its own NVS, clock, sound and log. Both clocks follow
the real time unless you give `--start` (each mugsim's clock starts from it when that
mugsim starts).

The relay passes reports on blindly, which suits apps whose reports are meant for the
other mug. If your app's Bot does more (decides who gets what, answers, keeps state),
write a stand-in that does what your Bot does, using the same calls:

| Call | Does |
|---|---|
| `GET /state?since=N&fv=F` | `{"logs": [...], "logseq", "fv", "status", ...}`: the log lines after line `N`, each `{"seq", "t", "kind", "text"}`. A report is a line of kind `"event"` reading `mpyVmEvent to the Bot and WebApp: <message>`. Pass the last `logseq` and `fv` back, so you get only what's new, and no screen image (`frame`) unless it changed |
| `POST /message` | `{"text": "..."}`: the text goes to the app's `onMessage` callback, as `pushMessage` would send it. Answers `{"ok": true}`, or `{"ok": false, "error": ...}` if the app isn't running |
| `POST /touch` | `{"down": true}`, then `{"down": false}`: a finger on and off the touch area. A press of 50 ms or more makes a tap, as on the mug |
| `POST /tilt` | `{"pitch": 0, "roll": 0}`: tip the mug, in degrees (pitch + = rim to the left, roll + = rim away). Leave it at 0, 0 to stand it level |
| `POST /shake` | `{"seconds": 1}`: shake it |
| `POST /turn` | `{"degrees": 360, "seconds": 2}`: turn it round on the table, smoothly (its yaw) |

Pages on this computer (any `http://localhost` port) may make these calls too. So a
WebApp in development can stand in for the Bot as well, or a test can drive both mugs
at once.

## FAQ

**Do I need a mug, PixelMug Studio or an account?** No. mugsim needs only Python and your
app's `mpy/` folder. It's for trying things before they go to the mug, not instead of
it.

**It works in mugsim. Why not on the mug?** The usual reasons are speed (the mug is
about 200 times slower), memory, and MicroPython differences: see *What it can't tell
you* below. On the mug, every loop also needs a short pause (`time.sleep_ms`), or Studio
loses touch with the mug and the app stops.

**"Address already in use".** Another mugsim (or something else) has port 8732. Use
`--port 8733`, and open that port instead.

**I can't hear anything.** Browsers stay silent until you click: press **Sound on**.
Tick *as the mug's speaker* to hear it as faint in the bass as the mug is.

**Does it run my Bot or WebApp?** No, only `mpy/`. Type into the message box what your Bot
would send with `pushMessage`; what the app reports goes to the log.

**Can my app go online?** Yes: `requests` makes real network calls from your computer.

**Will it change my project?** No. Each run uses a fresh copy of `mpy/`, and no
`__pycache__` lands in it.

**Can I control it from a script?** Yes: the page talks to mugsim over plain HTTP, and so
can you (see *Two mugs at once* for the calls). [mugreel](https://github.com/kimslawson/mugreel)
is the easier way to script a whole scene.

## What it can't tell you

- **Speed and memory**: desktop Python is far faster than the mug and has far more
  memory. Watch the real device log in Studio for timings and `gc.mem_free()`.
- **MicroPython differences**: this is CPython, so code that works here can still
  hit a missing feature on the device (and vice versa). Floats here are double precision.
- **The Bot / WebApp side** isn't involved; only `mpy/` runs.
- **The time epoch**: `time.time()` returns Unix seconds; check the device if your app
  relies on the epoch.

It never writes into your project: bytecode caching is turned off so no
`__pycache__` lands in `mpy/` (Studio would upload it to the mug).
