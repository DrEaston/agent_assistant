"""Studio #226: every build-timeline label is the same readable size."""

import unittest
from pathlib import Path


class Studio226Tests(unittest.TestCase):
    def test_studio_226_labels_share_one_high_contrast_style(self):
        root = Path(__file__).resolve().parents[1]
        css = (root / "core/ui/static/dieter.css").read_text()
        js = (root / "core/ui/static/dieter-timeline.js").read_text()

        self.assertIn(".timeline-label { fill: #fff; stroke: #111827;", css)
        self.assertIn("font-size: 12px", css)
        self.assertNotIn(".timeline-marker-label { fill:", css)
        self.assertIn('class: "timeline-label timeline-bar-label"', js)
        self.assertIn('class: "timeline-label timeline-marker-label"', js)

    def test_studio_226_narrow_bars_keep_labels_from_overlapping_neighbors(self):
        root = Path(__file__).resolve().parents[1]
        js = (root / "core/ui/static/dieter-timeline.js").read_text()

        self.assertIn("if (width >= labelWidth)", js)
        self.assertNotIn("bx + width + 4", js)


if __name__ == "__main__":
    unittest.main()
