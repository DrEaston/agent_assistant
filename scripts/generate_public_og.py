"""Run python scripts/generate_public_og.py after changing the public Trainer SVG.

The checked-in card uses Segoe UI Bold. Pass another bold sans-serif TTF as
the first argument to render on systems without that font.
"""

import sys
from pathlib import Path
from xml.etree import ElementTree as ET

import pymupdf
from PIL import Image, ImageDraw, ImageFont

ASSETS = Path(__file__).resolve().parents[1] / "core/ui/static/public-site"
WHITE = "#f4f5f7"
SCALE = 2


def scaled(*values):
    return tuple(round(v * SCALE) for v in values)


def glow(image, center, radius, color):
    # Pillow's gradient reaches 255 at the corners, 180 at the sides.
    mask = Image.radial_gradient("L").point(lambda v: 255 * max(0, 1 - v / 180) ** 2)
    mask = mask.resize(scaled(2 * radius, 2 * radius), Image.Resampling.BICUBIC)
    image.paste(color, scaled(center[0] - radius, center[1] - radius), mask)


def route_layer():
    # Let the SVG renderer handle every subpath, stroke and marker. Only
    # replace the page's background with the wider social card's backdrop.
    svg = ET.parse(ASSETS / "trainer-route.svg").getroot()
    svg.remove(svg.find("{*}rect"))
    with pymupdf.open(stream=ET.tostring(svg), filetype="svg") as doc:
        zoom = SCALE * 302 / doc[0].rect.height
        pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=True)
        return Image.frombytes("RGBa", (pix.width, pix.height), pix.samples).convert("RGBA")


def render(font_path):
    image = Image.new("RGB", scaled(1200, 630), "#101319")
    glow(image, (380, 65), 490, "#12354a")
    glow(image, (870, 310), 475, "#35244e")
    glow(image, (455, 660), 360, "#39251e")
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(scaled(10, 10, 1190, 620), 24 * SCALE, outline="#303743", width=SCALE)

    def label(x, y, text, size, color=WHITE):
        font = ImageFont.truetype(font_path, size * SCALE)
        left, top, right, bottom = draw.textbbox((0, 0), text, font=font)
        # Leave 30 px of breathing room inside a centered 630 px square.
        if x * SCALE - (right - left) / 2 < 315 * SCALE or x * SCALE + (right - left) / 2 > 885 * SCALE:
            raise ValueError(f"{text} exceeds the safe area")
        draw.text((x * SCALE - (left + right) / 2, y * SCALE - (top + bottom) / 2),
                  text, font=font, fill=color)
        return (right - left) / SCALE

    width = label(588, 69, "DEETER", 64)
    dot = 588 + width / 2 + 14
    draw.ellipse(scaled(dot - 7, 77, dot + 7, 91), fill="#c6fa64")

    panel = Image.new("RGB", scaled(490, 310), "#0b0f16")
    glow(panel, (130, 210), 265, "#103044")
    glow(panel, (350, 65), 240, "#331831")
    route = route_layer()
    panel.paste(route, ((panel.width - route.width) // 2, (panel.height - route.height) // 2), route)
    mask = Image.new("L", panel.size)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, panel.width - 1, panel.height - 1), 28 * SCALE, fill=255)
    image.paste(panel, scaled(355, 125), mask)
    draw.rounded_rectangle(scaled(355, 125, 845, 435), 28 * SCALE, outline="#405065", width=SCALE)

    label(600, 488, "It's all in the deets.", 48)
    for x, name, bg, border, ink in (
        (435, "Trainer", "#102738", "#267ca3", "#62d5ff"),
        (600, "Kitchen", "#332219", "#99552d", "#ffac71"),
        (765, "Studio", "#261d39", "#7452a4", "#c6a2ff"),
    ):
        draw.rounded_rectangle(scaled(x - 75, 542, x + 75, 592), 25 * SCALE,
                               fill=bg, outline=border, width=SCALE)
        label(x, 567, name, 25, ink)
    return image.resize((1200, 630), Image.Resampling.LANCZOS)


if __name__ == "__main__":
    render(sys.argv[1] if len(sys.argv) > 1 else "segoeuib.ttf").save(ASSETS / "og-deeter.png")
