"""One private, browser-playable comparison from already scored frames."""
from pathlib import Path
from tempfile import NamedTemporaryFile

from core.chat.lab_recipes import RULES
from core.chat.lab_scoring import ADAPT_ARMS, HYBRID_ARMS, TRAINED
from scripts.calcium_bakeoff.metrics import percentile
from scripts.research_artifacts import outside_git

FILENAME = "comparison.png"
FRAMES = 180
EDGE = 224


def _panel(frame):
    from PIL import Image

    if hasattr(frame, "shape"):
        image = Image.fromarray(frame.astype("float32", copy=False))
    else:
        image = Image.new("F", (len(frame[0]), len(frame)))
        image.putdata([v for row in frame for v in row])
    image.thumbnail((EDGE, EDGE), Image.Resampling.BOX)
    return image


def render(movies, model, first, label):
    """Use one fixed raw intensity range across time and methods, before resizing."""
    from PIL import Image, ImageDraw, ImageFont

    raw = movies["Raw"][:FRAMES]
    sample = [float(v) for frame in raw[::max(1, len(raw) // 12)]
              for row in frame[::max(1, len(frame) // 64)]
              for v in row[::max(1, len(row) // 64)]]
    low, high = percentile(sample, .005), percentile(sample, .995)
    if high == low:
        low, high = min(sample), max(sample)
    gain = 255 / (high - low or 1)
    font = ImageFont.load_default(size=15)
    width, height = _panel(raw[0]).size
    column = max(width, 200)
    header = Image.new("L", (3 * column + 8, 46 + height), 12)
    draw = ImageDraw.Draw(header)
    names = ("Raw", model, "Mean4")
    for i, name in enumerate(names):
        draw.text((i * (column + 4) + column // 2, 13), name, font=font, anchor="mm", fill=255)
    draw.text((header.width // 2, 34), label, font=font, anchor="mm", fill=190)
    for index in range(len(raw)):
        canvas = header.copy()
        ImageDraw.Draw(canvas).text((column // 2, 34), f"Frame {first + index}", font=font,
                                    anchor="mm", fill=190)
        for i, name in enumerate(names):
            panel = _panel(movies[name][index]).point(lambda v: (v - low) * gain).convert("L")
            canvas.paste(panel, (i * (column + 4) + column // 2 - width // 2, 46))
        yield canvas


class Comparison:
    """Keep only the best trained entry across a sweep. Never retain full predictions."""
    def __init__(self):
        self.rank = None
        self.frames = []

    def consider(self, movies, card, first, label):
        metric = RULES["calcium"]["metric"]
        # Flat traces can have undefined gain. Prefer any measured gain over a fallback.
        scores = {}
        for name in (*TRAINED, *ADAPT_ARMS, *HYBRID_ARMS):
            row = card.get(name, {})
            if metric in row:
                scores[name] = (True, row[metric])
            elif "mse" in row:
                scores[name] = (False, -row["mse"])
        if not scores:
            return
        name = max(scores, key=scores.get)
        if self.rank is None or scores[name] > self.rank:
            if not scores[name][0]:
                label += " / lowest MSE"
            self.frames = list(render(movies, name, first, label))
            self.rank = scores[name]

    def save(self, out):
        if not self.frames:
            return
        target = outside_git(out) / FILENAME
        with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            tmp = Path(stream.name)
        try:
            self.frames[0].save(tmp, format="PNG", save_all=True, append_images=self.frames[1:],
                                duration=80, loop=0, compress_level=3)
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)
