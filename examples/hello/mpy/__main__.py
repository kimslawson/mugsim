# A marble on a tray. Tilt: it rolls. Tap: another colour. Double tap: back to
# the middle. Shake: confetti.
import random
import time

import g_sensor
import micropyxel as pyxel
import mpy_button

COLOURS = (0xFF4D6D, 0xFFB02E, 0x3DDC84, 0x4FB7FF, 0xB57BFF)

pyxel.init(start_audio=False)
pyxel.set_palette([0x000000, 0x10141C, 0xFFFFFF] + list(COLOURS), 0)
g_sensor.init()
x, y, vx, vy, colour = 15.0, 7.0, 0.0, 0.0, 0
trail, confetti = [], []
try:
    while True:
        event = mpy_button.get()
        while event:
            if event == "click":
                colour = (colour + 1) % len(COLOURS)
            elif event == "double":
                x, y, vx, vy, trail = 15.0, 7.0, 0.0, 0.0, []
            event = mpy_button.get()
        ax, ay, az = g_sensor.get_accel()
        if az > 1.8:
            confetti += [(random.randrange(32), 0, 3 + random.randrange(len(COLOURS))) for _ in range(4)]
        else:
            vx, vy = (vx + ax * 1.2) * 0.96, (vy - ay * 1.2) * 0.96
        x, y = x + vx * 0.3, y + vy * 0.3
        if not 0 <= x <= 30:
            x, vx = min(30.0, max(0.0, x)), -vx * 0.5
        if not 0 <= y <= 14:
            y, vy = min(14.0, max(0.0, y)), -vy * 0.5
        trail = (trail + [(int(x), int(y))])[-10:]
        confetti = [(cx, cy + 1, c) for cx, cy, c in confetti if cy < 16]

        pyxel.cls(0)
        for tx, ty in trail:
            pyxel.rect(tx, ty, 2, 2, 1)
        for cx, cy, c in confetti:
            pyxel.pset(cx, cy, c)
        pyxel.rect(int(x), int(y), 2, 2, 3 + colour)
        pyxel.pset(int(x), int(y), 2)
        pyxel.render_graphics()
        time.sleep_ms(40)
finally:
    g_sensor.deinit()
    pyxel.destroy()
