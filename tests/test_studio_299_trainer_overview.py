import re
import unittest
from pathlib import Path


TEMPLATE = Path("apps/trainer/templates/trainer_overview.html")


class Studio299TrainerOverviewTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = TEMPLATE.read_text(encoding="utf-8")

    def test_run_overview_renders_fitness_and_runs_before_week_and_speed(self):
        rendered_order = [
            "{{ aerobic_fitness_section }}",
            "{{ recent_runs_section if recent_runs_section is defined }}",
            "{{ this_week_section }}",
            '{% call ui.section("Speed") %}',
        ]
        positions = [self.template.index(marker) for marker in rendered_order]
        self.assertEqual(positions, sorted(positions))

    def test_guidance_and_recovery_are_closed_disclosures_lower_on_page(self):
        guidance = re.search(
            r'<details class="card stack">\s*<summary><strong>Training guidance</strong>'
            r'.*?</details>\s*{% endif %}\s*{% endset %}',
            self.template,
            re.DOTALL,
        )
        recovery = re.search(
            r'<details class="card stack" id="recovery">\s*'
            r'<summary><strong>How you\'ve felt</strong>.*?</details>',
            self.template,
            re.DOTALL,
        )
        self.assertIsNotNone(guidance)
        self.assertIsNotNone(recovery)
        self.assertNotIn(" open", guidance.group(0))
        self.assertNotIn(" open", recovery.group(0))
        self.assertGreater(self.template.index("{{ guidance_section }}"),
                           self.template.index('{% call ui.section("Speed") %}'))
        self.assertGreater(self.template.index("{{ recovery_section }}"),
                           self.template.index("{{ guidance_section }}"))


if __name__ == "__main__":
    unittest.main()
