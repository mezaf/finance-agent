"""
tests/intent_evals/frontend_helpers.py — Shared helpers for inspecting modular frontend assets.

INT-007 split the monolithic web_app/frontend_static/index.html into index.html,
styles.css, and js/*.js. These helpers let intent evals inspect the full combined
bundle and run `node --check` on every JS file and inline <script> block.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path


def load_frontend_bundle(repo_root: Path) -> dict:
    static_dir = repo_root / "web_app" / "frontend_static"
    index_path = static_dir / "index.html"
    css_path = static_dir / "styles.css"
    js_dir = static_dir / "js"

    html = index_path.read_text(encoding="utf-8")
    css = css_path.read_text(encoding="utf-8") if css_path.is_file() else ""
    js_paths = sorted(js_dir.glob("*.js")) if js_dir.is_dir() else []
    js_files = {p: p.read_text(encoding="utf-8") for p in js_paths}

    combined = "\n".join([html, css, *js_files.values()])
    return {
        "static_dir": static_dir,
        "index_path": index_path,
        "css_path": css_path,
        "html": html,
        "css": css,
        "js_files": js_files,
        "js_text": "\n".join(js_files.values()),
        "combined": combined,
    }


def assert_frontend_js_valid(
    test_case: unittest.TestCase, repo_root: Path
) -> tuple[dict, int]:
    """
    Validate all js/*.js files and all inline <script> blocks in index.html.
    JSON <script type="application/json"> blocks are validated with json.loads().
    Returns (bundle, checked_js_count).
    """
    bundle = load_frontend_bundle(repo_root)
    js_checked = 0
    inline_js_parts: list[str] = []

    for js_path, _body in bundle["js_files"].items():
        proc = subprocess.run(
            ["node", "--check", str(js_path)],
            capture_output=True,
            text=True,
        )
        test_case.assertEqual(
            proc.returncode,
            0,
            f"node --check failed on {js_path.name}:\n{proc.stderr}",
        )
        js_checked += 1

    scripts = re.findall(r"<script([^>]*)>(.*?)</script>", bundle["html"], re.S | re.I)
    for attrs, body in scripts:
        attrs_lower = attrs.lower()
        if "src=" in attrs_lower:
            continue
        if "application/json" in attrs_lower:
            json.loads(body)
            continue
        inline_js_parts.append(body)
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".js", encoding="utf-8", delete=False
        ) as tmp_js:
            tmp_js.write(body)
            tmp_js_path = tmp_js.name
        try:
            proc = subprocess.run(
                ["node", "--check", tmp_js_path],
                capture_output=True,
                text=True,
            )
            test_case.assertEqual(
                proc.returncode,
                0,
                f"node --check failed on inline script:\n{proc.stderr}",
            )
            js_checked += 1
        finally:
            if os.path.exists(tmp_js_path):
                os.remove(tmp_js_path)

    test_case.assertGreaterEqual(js_checked, 1)
    bundle["inline_js_text"] = "\n".join(inline_js_parts)
    bundle["all_js"] = "\n".join([bundle["js_text"], bundle["inline_js_text"]])
    return bundle, js_checked
