"""Channel-neutral deterministic graphics made only from cited draft claims."""

import io
import re
from datetime import datetime
from textwrap import wrap

from PIL import Image, ImageDraw, ImageFont


def _run_comparison(draw, runs):
    # Keep the exact miles and dates from the two cited claims.
    runs.sort(key=lambda run: datetime.strptime(run[1], "%b %d, %Y"))
    furthest = max(float(distance) for distance, _ in runs)
    draw.text((130, 145), "Two runs", fill="#17352a", font=ImageFont.load_default(size=76))
    for i, (distance, day) in enumerate(runs):
        y = 305 + i * 290
        draw.text((130, y), day, fill="#2f5545", font=ImageFont.load_default(size=42))
        draw.text((130, y + 52), distance + " mi", fill="#17352a", font=ImageFont.load_default(size=88))
        draw.rounded_rectangle((130, y + 178, 950, y + 208), radius=15, fill="#e5ede8")
        width = round(820 * float(distance) / furthest)
        draw.rounded_rectangle((130, y + 178, 130 + width, y + 208), radius=15, fill="#2f5545")


def render_claim_graphic(title, claims):
    claims = [str(claim).strip() for claim in claims if str(claim).strip()]
    if not claims:
        raise ValueError("A graphic needs at least one sourced fact.")
    image = Image.new("RGB", (1080, 1080), "#f4efe5")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=34)
    small = ImageFont.load_default(size=24)
    draw.rounded_rectangle((72, 72, 1008, 1008), radius=36, fill="#ffffff", outline="#2f5545", width=6)
    runs = [match.groups() for claim in claims
            if (match := re.fullmatch(r"Ran (\d+(?:\.\d+)?) miles? on (\w{3} \d{1,2}, \d{4})\.", claim))]
    if len(claims) == len(runs) == 2 and all(float(distance) > 0 for distance, _ in runs):
        _run_comparison(draw, runs)
    else:
        y = 145
        for line in wrap(str(title), 34):
            draw.text((130, y), line, fill="#17352a", font=font)
            y += 52
        y += 34
        for claim in claims[:2]:
            for line in wrap(claim, 46):
                draw.text((130, y), line, fill="#24342d", font=small)
                y += 38
            y += 24
    draw.text((130, 930), "Made in Deeter", fill="#587066", font=small)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()
