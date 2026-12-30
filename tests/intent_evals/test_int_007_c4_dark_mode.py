"""INT-007 c4 — dark mode at night, with a manual choice, readable in both themes."""

import json
import re
import subprocess
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parents[2] / "web_app" / "frontend_static"
HTML = (STATIC / "index.html").read_text(encoding="utf-8")
CSS = (STATIC / "styles.css").read_text(encoding="utf-8")
JS = {p.name: p.read_text(encoding="utf-8") for p in sorted((STATIC / "js").glob("*.js"))}
THEME_SCRIPT = next(s for s in re.findall(r"<script>(.*?)</script>", HTML, re.S) if "applyTheme" in s)


def palette(selector):
    block = CSS.split(selector + " {", 1)[1].split("}", 1)[0]
    return dict(re.findall(r"(--[\w-]+): ([^;]+);", block))


LIGHT = palette(":root")
DARK = {**LIGHT, **palette(':root[data-theme="dark"]')}


def contrast(first, second):
    def luminance(color):
        parts = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        parts = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

    low, high = sorted((luminance(first), luminance(second)))
    return (high + 0.05) / (low + 0.05)


def themes_at(hours, saved=None, storage_works=True):
    """Run the page's own theme script with a fake clock; return the theme at each hour."""
    code = f"""
      let hour = {hours[0]};
      globalThis.Date = class {{ getHours() {{ return hour; }} }};
      globalThis.document = {{ documentElement: {{ dataset: {{}} }} }};
      Object.defineProperty(globalThis, 'localStorage', {{ configurable: true, value: {{ getItem() {{
        if (!{json.dumps(storage_works)}) throw new Error('blocked');
        return {json.dumps(saved)};
      }} }} }});
      {THEME_SCRIPT}
      const seen = [];
      for (hour of {json.dumps(hours)}) {{ applyTheme(); seen.push(document.documentElement.dataset.theme); }}
      console.log(JSON.stringify(seen));
    """
    return json.loads(subprocess.run(
        ["node", "-e", code], capture_output=True, text=True, check=True).stdout)


class DarkModeTest(unittest.TestCase):
    def test_c4_1_auto_is_dark_at_night_only(self):
        hours = [18, 19, 23, 0, 6, 7, 12]
        expected = ["light", "dark", "dark", "dark", "dark", "light", "light"]
        self.assertEqual(themes_at(hours), expected)
        self.assertEqual(themes_at(hours, saved="something else"), expected)
        self.assertEqual(themes_at(hours, storage_works=False), expected)

    def test_c4_1_an_open_page_changes_by_itself(self):
        self.assertIn("setInterval(refreshTheme", JS["app.js"])
        self.assertIn("'visibilitychange', refreshTheme", JS["app.js"])

    def test_c4_2_a_manual_choice_wins_over_the_hour(self):
        self.assertEqual(themes_at([12, 23], saved="dark"), ["dark", "dark"])
        self.assertEqual(themes_at([12, 23], saved="light"), ["light", "light"])
        for mode in ("auto", "light", "dark"):
            self.assertIn(f"setThemeMode('{mode}')", HTML)

    def test_c4_3_the_theme_is_set_before_the_page_is_painted(self):
        self.assertLess(HTML.index("applyTheme();"), HTML.index('href="/styles.css"'))

    def test_c4_4_text_is_readable_in_dark_mode(self):
        backgrounds = ("bg", "surface", "subtle", "neutral-tint", "secondary-tint")
        for text in ("text-primary", "text-secondary", "primary", "secondary", "warning", "danger"):
            for back in backgrounds:
                ratio = contrast(DARK[f"--color-{text}"], DARK[f"--color-{back}"])
                self.assertGreaterEqual(ratio, 4.5, (text, back))
        for tone in ("warning", "danger", "success"):
            ratio = contrast(DARK[f"--color-{tone}-ink"], DARK[f"--color-{tone}-tint"])
            self.assertGreaterEqual(ratio, 4.5, tone)
        for name, color in DARK.items():
            if name.startswith("--fill-"):
                self.assertGreaterEqual(contrast(DARK["--color-on-fill"], color), 4.5, name)
            if name.startswith("--chart-"):
                self.assertGreaterEqual(contrast(color, DARK["--color-surface"]), 3, name)
                # Labels inside slices use the page background color
                self.assertGreaterEqual(contrast(color, DARK["--color-bg"]), 4.5, name)

    def test_c4_4_no_color_escapes_the_theme(self):
        own = palette(':root[data-theme="dark"]')
        for name, value in LIGHT.items():
            if value.startswith("#") and name != "--color-on-fill":
                self.assertIn(name, own, f"{name} has no dark value")
        for name, text in {**JS, "index.html": HTML}.items():
            self.assertEqual(re.findall(r"#[0-9A-Fa-f]{6}\b", text), [], name)
        for name, text in {**JS, "index.html": HTML, "styles.css": CSS}.items():
            unknown = set(re.findall(r"var\((--[\w-]+)", text)) - set(LIGHT)
            self.assertEqual(unknown, set(), name)

    def test_c4_4_slice_labels_are_dark_on_light_slices(self):
        slices = re.findall(r"type: '(pie|sunburst)',\n +\.\.\.sliceStyle\('(\w+)'\),", JS["charts.js"])
        self.assertEqual(slices, [("pie", "pie")] * 3 + [("sunburst", "sunburst")] * 3)

    def test_c4_5_charts_follow_the_theme(self):
        code = "\n".join(JS.values())
        self.assertEqual(len(re.findall(
            r"Plotly\.react\('\w+', themedColors\(traces\), themedColors\(layout\),", code)), 5)
        redraw = JS["charts.js"].split("function redrawChartsForTheme", 1)[1].split("\n}", 1)[0]
        for chart in re.findall(r"Plotly\.react\('(\w+)'", code):
            self.assertIn(f"'{chart}'", redraw)


if __name__ == "__main__":
    unittest.main()
