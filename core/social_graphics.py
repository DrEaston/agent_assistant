"""Channel-neutral deterministic graphics made only from cited draft claims."""

import io
from textwrap import wrap

from PIL import Image, ImageDraw, ImageFont


def render_claim_graphic(title, claims):
    claims = [str(claim).strip() for claim in claims if str(claim).strip()]
    if not claims:
        raise ValueError("A graphic needs at least one sourced fact.")
    image = Image.new("RGB", (1080, 1080), "#f4efe5")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=34)
    small = ImageFont.load_default(size=24)
    draw.rounded_rectangle((72, 72, 1008, 1008), radius=36, fill="#ffffff", outline="#2f5545", width=6)
    y = 145
    for line in wrap(str(title), 34):
        draw.text((130, y), line, fill="#17352a", font=font)
        y += 52
    y += 34
    for claim in claims[:2]:
        for n, line in enumerate(wrap(claim, 46)):
            draw.text((150 if n else 130, y), ("• " if n == 0 else "") + line, fill="#24342d", font=small)
            y += 38
        y += 24
    draw.text((130, 930), "Made in Dieter · sources attached", fill="#587066", font=small)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()
