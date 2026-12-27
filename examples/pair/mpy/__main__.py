# Two mugs: tap one, and the other lights up in that mug's colour and counts the pokes.
# Each tap goes up to the Bot as a report ({"poke": colour, "n": count}); the Bot
# (or, in mugsim, examples/relay.py) pushes it to the other mug, whose
# mpy_message.onMessage callback gets it. A double tap picks another colour.
import json
import time

import micropyxel as pyxel
import mpy_button
import mpy_message
import mpyvm_event

COLOURS = (0xFF4D6D, 0xFFB02E, 0x3DDC84, 0x4FB7FF, 0xB57BFF)
pyxel.init(start_audio=False)
pyxel.set_palette([0x000000, 0x1C1F26, 0xFFFFFF] + list(COLOURS), 0)
DIM, WHITE, FIRST = 1, 2, 3

inbox = []


def on_message(*args):
    # The callback gets the pushed text; keep it short, act on it in the loop.
    text = args[-1] if args else ""
    inbox.append(text.decode() if isinstance(text, bytes) else str(text))


mpy_message.onMessage(on_message)
mine, sent, got, glow, glow_col = 0, 0, 0, 0.0, 0
mpy_button.clear()
try:
    while True:
        event = mpy_button.get()
        while event:
            if event == "click":
                sent += 1
                mpyvm_event.report(mpyvm_event.INFO, 0, json.dumps({"poke": mine, "n": sent}))
            elif event == "double":
                mine = (mine + 1) % len(COLOURS)
            event = mpy_button.get()
        while inbox:
            try:
                msg = json.loads(inbox.pop(0))
            except ValueError:
                continue
            if isinstance(msg, dict) and "poke" in msg:
                got += 1
                glow, glow_col = 1.0, int(msg["poke"]) % len(COLOURS)

        pyxel.cls(0)
        if glow > 0:                                   # the other mug's poke, fading
            r = int(15 * glow)
            pyxel.circ(16, 8, r, FIRST + glow_col)
            glow -= 0.04
        pyxel.rectb(0, 0, 32, 16, FIRST + mine)        # this mug's colour, round the edge
        pyxel.text(3, 5, "%d" % got, WHITE)            # pokes received
        pyxel.text(30 - 4 * len(str(sent)), 5, "%d" % sent, DIM + 1 if sent else DIM)
        pyxel.render_graphics()
        time.sleep_ms(40)
finally:
    pyxel.destroy()
