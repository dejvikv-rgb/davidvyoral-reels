"""On-screen text in the look @d.vyoral uses on Instagram: heavy serif, lowercase, white with a thin black outline,
centred in the middle of the screen, no emoji. Size, spacing and outline were measured on a screenshot of
his own Reel; the font is the closest free match (an instance of Fraunces, OFL)."""
from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1080, 1920
FONT_FILE = Path(__file__).resolve().parent.parent / "assets" / "fonts" / "ReelSerif.ttf"
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200d]")
PX = 90            # font size
LEADING = 1.1      # line spacing in font sizes
OUTLINE = 0.06     # outline width in font sizes
CENTER_Y = 0.5     # middle of the text block, fraction of the height
MAX_W = 820        # px, keeps clear of Instagram's right-hand buttons


def layout(text: str, px: int = PX) -> list[str]:
    """Lowercase lines without emoji that fit MAX_W; "\\n" forces a break."""
    font, out = ImageFont.truetype(str(FONT_FILE), px), []
    for para in EMOJI.sub("", text).lower().split("\n"):
        cur = ""
        for w in para.split():
            if cur and font.getlength(f"{cur} {w}") > MAX_W:
                out.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        out.append(cur)
    return out


def render(text: str, px: int = PX, center_y: float = CENTER_Y) -> tuple[Image.Image, list[float]]:
    """(full-frame RGBA overlay, normalised [x, y, w, h] box)"""
    font = ImageFont.truetype(str(FONT_FILE), px)
    lines, lead, stroke = layout(text, px), px * LEADING, round(px * OUTLINE)
    top = center_y * H - len(lines) * lead / 2
    outline, fill = Image.new("L", (W, H), 0), Image.new("L", (W, H), 0)
    do, df = ImageDraw.Draw(outline), ImageDraw.Draw(fill)
    for i, ln in enumerate(lines):
        at = (W / 2, top + lead * i + lead * 0.76)
        do.text(at, ln, font=font, fill=255, stroke_width=stroke, stroke_fill=255, anchor="ms")
        df.text(at, ln, font=font, fill=255, anchor="ms")
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    im.putalpha(outline.filter(ImageFilter.GaussianBlur(px * 0.05)).point(lambda v: int(v * 0.4)))
    im.alpha_composite(Image.merge("RGBA", [Image.new("L", (W, H), 0)] * 3 + [outline]))
    im.alpha_composite(Image.merge("RGBA", [Image.new("L", (W, H), 255)] * 3 + [fill]))
    bw = min(MAX_W, max(font.getlength(ln) for ln in lines)) + 2 * stroke
    return im, [round((W - bw) / 2 / W, 4), round(top / H, 4), round(bw / W, 4), round(len(lines) * lead / H, 4)]
