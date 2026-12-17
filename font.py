"""MicroPyxel's built-in font: 3x5 glyphs (lowercase 3x4 with ascenders and
descenders) in a 4x6 cell, matching DEFAULT_FONT_WIDTH/HEIGHT.

The glyphs (builtin.json) were measured on a real mug.
"""

import json
import os

CELL_W = 4
CELL_H = 6


def _load():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "builtin.json")
    with open(path, encoding="utf-8") as fh:
        glyphs = json.load(fh)["glyphs"]
    cells = {}
    for code, g in glyphs.items():
        grid = [["0"] * CELL_W for _ in range(CELL_H)]
        for ry, row in enumerate(g["rows"]):
            for rx, bit in enumerate(row):
                y, x = g["y0"] + ry, g["x0"] + rx
                if bit == "1" and 0 <= y < CELL_H and 0 <= x < CELL_W:
                    grid[y][x] = "1"
        cells[chr(int(code))] = ["".join(r) for r in grid]
    return cells


_CELLS = _load()
_BLANK = ["0" * CELL_W] * CELL_H


def glyph(ch):
    """Rows of bit strings for a character, relative to the text() origin
    (characters the font lacks are blank, as on the mug)."""
    return _CELLS.get(ch, _BLANK)
