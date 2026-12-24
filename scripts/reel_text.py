"""On-screen text in the style of @d.vyoral's own Reels: lowercase heavy soft serif, white with
a black outline and a soft shadow, colour emoji, centred in the middle of the screen."""
from __future__ import annotations

import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

W, H = 1080, 1920
FONT_FILE = Path(__file__).resolve().parent.parent / "assets" / "fonts" / "ReelSerif-Black.ttf"
EMOJI_FILES = [Path("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf")]
EMOJI = re.compile("([\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF][\uFE0F\U0001F3FB-\U0001F3FF]*"
                   "(?:\u200d[\U0001F000-\U0001FAFF\u2600-\u27BF]\uFE0F?)*)")
PX = 86            # font size
LEADING = 1.17     # line spacing in font sizes
OUTLINE = 0.115    # outline width in font sizes
CENTER_Y = 0.45    # middle of the text block, fraction of the height
MAX_W = 820        # px, keeps clear of Instagram's right-hand buttons


def _emoji_font():
    p = next((p for p in EMOJI_FILES if p.exists()), None)
    return ImageFont.truetype(str(p), 109) if p else None


def _parts(line: str) -> list[str]:
    return [p for p in EMOJI.split(line) if p]


def _width(line: str, font, px: int) -> float:
    return sum(px * 1.12 if EMOJI.fullmatch(p) else font.getlength(p) for p in _parts(line))


def layout(text: str, px: int = PX) -> list[str]:
    """Lowercase lines that fit MAX_W; "\\n" forces a break."""
    font, out = ImageFont.truetype(str(FONT_FILE), px), []
    for para in text.lower().split("\n"):
        cur = ""
        for w in para.split():
            if cur and _width(f"{cur} {w}", font, px) > MAX_W:
                out.append(cur)
                cur = w
            else:
                cur = f"{cur} {w}".strip()
        out.append(cur)
    return out


def render(text: str, px: int = PX, center_y: float = CENTER_Y) -> tuple[Image.Image, list[float]]:
    """(full-frame RGBA overlay, normalised [x, y, w, h] box)"""
    font, efont = ImageFont.truetype(str(FONT_FILE), px), _emoji_font()
    lines, lead, stroke = layout(text, px), px * LEADING, round(px * OUTLINE)
    if efont is None:
        lines = [" ".join(EMOJI.sub("", ln).split()) for ln in lines]
    top = center_y * H - len(lines) * lead / 2
    outline, fill = Image.new("L", (W, H), 0), Image.new("L", (W, H), 0)
    do, df = ImageDraw.Draw(outline), ImageDraw.Draw(fill)
    emoji, widest = [], 0.0
    for i, ln in enumerate(lines):
        w = _width(ln, font, px)
        widest = max(widest, w)
        x, base = (W - w) / 2, top + lead * i + lead * 0.74
        for p in _parts(ln):
            if EMOJI.fullmatch(p):
                g = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
                ImageDraw.Draw(g).text((10, 10), p, font=efont, embedded_color=True)
                g = g.crop(g.getbbox()).resize((round(px * 1.06), round(px * 1.06)), Image.LANCZOS)
                emoji.append((g, (round(x + px * 0.03), round(base - px * 0.84))))
                x += px * 1.12
            else:
                do.text((x, base), p, font=font, fill=255, stroke_width=stroke, stroke_fill=255, anchor="ls")
                df.text((x, base), p, font=font, fill=255, anchor="ls")
                x += font.getlength(p)
    solid = outline.copy()
    for g, at in emoji:
        solid.paste(255, at, g.getchannel("A"))
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    im.putalpha(solid.filter(ImageFilter.GaussianBlur(px * 0.1)).point(lambda v: int(v * 0.55)))
    im.alpha_composite(Image.merge("RGBA", [Image.new("L", (W, H), 0)] * 3 + [outline]))
    im.alpha_composite(Image.merge("RGBA", [Image.new("L", (W, H), 255)] * 3 + [fill]))
    for g, at in emoji:
        im.alpha_composite(g, at)
    bw = min(MAX_W, widest) + 2 * stroke
    return im, [round((W - bw) / 2 / W, 4), round(top / H, 4), round(bw / W, 4), round(len(lines) * lead / H, 4)]
