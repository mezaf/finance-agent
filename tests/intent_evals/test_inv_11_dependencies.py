"""
tests/intent_evals/test_inv_11_dependencies.py — Independent Verification of INV-11.

Enforces INV-11 (Pinned Dependencies & Reproducible Builds):
  - All Python dependencies in requirements.txt and web_app/requirements.txt use
    exact `==<version>` pinning with no duplicates and valid `-r` includes.
  - web_app/requirements.txt stays synced with root requirements.txt.
  - All external CDN <script src="https://..."> tags in web_app/frontend_static/index.html
    pin explicit semantic versions and never use @latest or unversioned URLs.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
ROOT_REQUIREMENTS = REPO_ROOT / "requirements.txt"
WEB_APP_REQUIREMENTS = REPO_ROOT / "web_app" / "requirements.txt"
INDEX_HTML = REPO_ROOT / "web_app" / "frontend_static" / "index.html"

EXACT_PIN_RE = re.compile(r"^[A-Za-z0-9_.-]+==[0-9][A-Za-z0-9._+-]*$")
INCLUDE_RE = re.compile(r"^(?:-r|--requirement)(?:\s+|=)(.+)$")
SEMVER_IN_URL_RE = re.compile(r"(?:^|[/@\-_v])(\d+\.\d+\.\d+)(?:[./?#]|$)")
FORBIDDEN_CDN_RE = re.compile(r"(?:@latest\b|/latest(?:/|$))", re.IGNORECASE)
EXTERNAL_SCRIPT_SRC_RE = re.compile(
    r"""<script\b[^>]*\bsrc\s*=\s*["'](https?://[^"']+)["']""",
    re.IGNORECASE,
)


def _normalize_pkg_name(name: str) -> str:
    """Normalize package name per PEP 503 for duplicate detection."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _parse_requirements_file(
    req_path: Path, _visited: set[Path] | None = None
) -> tuple[list[tuple[Path, int, str]], list[Path], list[str]]:
    """
    Parse a requirements file recursively following `-r` includes.

    Returns:
      - entries: list of (source_path, line_number, cleaned_spec)
      - includes: list of resolved included file paths
      - errors: list of structural/include errors (e.g. missing included file)
    """
    resolved = req_path.resolve()
    visited = set() if _visited is None else _visited
    if resolved in visited:
        return [], [], [f"Circular -r include detected: {req_path}"]
    visited.add(resolved)

    entries: list[tuple[Path, int, str]] = []
    includes: list[Path] = []
    errors: list[str] = []

    if not resolved.is_file():
        return [], [], [f"Requirements file does not exist: {req_path}"]

    for lineno, raw_line in enumerate(
        resolved.read_text(encoding="utf-8").splitlines(), start=1
    ):
        # Strip inline comments and surrounding whitespace
        line = raw_line.split("#", 1)[0].strip()
        if not line:
            continue

        inc_match = INCLUDE_RE.match(line)
        if inc_match:
            target_rel = inc_match.group(1).strip()
            target_path = (resolved.parent / target_rel).resolve()
            includes.append(target_path)
            if not target_path.is_file():
                errors.append(
                    f"{req_path}:{lineno}: included file does not exist: {target_rel}"
                )
            else:
                sub_entries, sub_includes, sub_errors = _parse_requirements_file(
                    target_path, visited
                )
                entries.extend(sub_entries)
                includes.extend(sub_includes)
                errors.extend(sub_errors)
            continue

        entries.append((resolved, lineno, line))

    return entries, includes, errors


def _validate_exact_pins(
    entries: list[tuple[Path, int, str]],
) -> tuple[dict[str, str], list[str]]:
    """
    Validate that every entry matches exact `==` pinning and has no duplicates.

    Returns (pkg_to_version, violations).
    """
    seen: dict[str, tuple[Path, int, str]] = {}
    pinned: dict[str, str] = {}
    violations: list[str] = []

    for src_path, lineno, spec in entries:
        if "*" in spec or not EXACT_PIN_RE.match(spec):
            violations.append(
                f"{src_path.name}:{lineno}: '{spec}' is not strictly pinned with exact ==<version>"
            )
            continue

        pkg_name, version = spec.split("==", 1)
        norm_name = _normalize_pkg_name(pkg_name)
        if norm_name in seen:
            prev_path, prev_line, prev_spec = seen[norm_name]
            violations.append(
                f"{src_path.name}:{lineno}: duplicate package '{spec}' "
                f"(already declared at {prev_path.name}:{prev_line} as '{prev_spec}')"
            )
        else:
            seen[norm_name] = (src_path, lineno, spec)
            pinned[norm_name] = version

    return pinned, violations


class TestINV11PinnedDependencies(unittest.TestCase):
    """INV-11: Exact Python version pins, synced web_app requirements, and pinned CDN URLs."""

    def test_root_requirements_strictly_pinned_and_unique(self):
        self.assertTrue(ROOT_REQUIREMENTS.is_file(), "Root requirements.txt must exist")

        entries, _, parse_errors = _parse_requirements_file(ROOT_REQUIREMENTS)
        self.assertEqual(parse_errors, [], f"Include/parse errors: {parse_errors}")
        self.assertGreater(len(entries), 0, "requirements.txt must not be empty")

        pinned, violations = _validate_exact_pins(entries)
        self.assertEqual(
            violations,
            [],
            "INV-11 violations in requirements.txt:\n" + "\n".join(violations),
        )
        self.assertEqual(len(pinned), len(entries))

    def test_web_app_requirements_synced_with_root(self):
        self.assertTrue(
            WEB_APP_REQUIREMENTS.is_file(), "web_app/requirements.txt must exist"
        )

        root_entries, _, root_errors = _parse_requirements_file(ROOT_REQUIREMENTS)
        self.assertEqual(root_errors, [])
        root_pins, root_violations = _validate_exact_pins(root_entries)
        self.assertEqual(root_violations, [])

        web_entries, web_includes, web_errors = _parse_requirements_file(
            WEB_APP_REQUIREMENTS
        )
        self.assertEqual(web_errors, [], f"Include/parse errors: {web_errors}")
        self.assertGreater(len(web_entries), 0, "web_app/requirements.txt resolved empty")

        web_pins, web_violations = _validate_exact_pins(web_entries)
        self.assertEqual(
            web_violations,
            [],
            "INV-11 violations in web_app/requirements.txt:\n" + "\n".join(web_violations),
        )

        includes_root = ROOT_REQUIREMENTS.resolve() in web_includes
        if not includes_root:
            # If not using `-r ../requirements.txt`, every overlapping package must match root exactly
            mismatches = [
                f"{pkg}: web_app=={ver} vs root=={root_pins[pkg]}"
                for pkg, ver in web_pins.items()
                if pkg in root_pins and root_pins[pkg] != ver
            ]
            self.assertEqual(
                mismatches,
                [],
                "web_app/requirements.txt version drift vs root requirements.txt:\n"
                + "\n".join(mismatches),
            )
        else:
            self.assertEqual(web_pins, root_pins)

    def test_validator_rejects_unpinned_ranges_wildcards_and_duplicates(self):
        bad_specs = [
            "Flask",
            "Flask>=3.0.0",
            "Flask<=3.1.3",
            "Flask~=3.1",
            "Flask!=3.1.0",
            "Flask==3.1.*",
            "Flask==*",
        ]
        for bad in bad_specs:
            _, violations = _validate_exact_pins([(ROOT_REQUIREMENTS, 1, bad)])
            self.assertEqual(
                len(violations),
                1,
                f"Validator failed to reject unpinned/non-exact spec: {bad}",
            )

        _, dup_violations = _validate_exact_pins(
            [
                (ROOT_REQUIREMENTS, 1, "Flask==3.1.3"),
                (ROOT_REQUIREMENTS, 2, "flask==3.1.3"),
            ]
        )
        self.assertEqual(len(dup_violations), 1)

    def test_frontend_external_cdn_scripts_pin_exact_semver(self):
        self.assertTrue(INDEX_HTML.is_file(), "web_app/frontend_static/index.html must exist")
        html = INDEX_HTML.read_text(encoding="utf-8")

        urls = EXTERNAL_SCRIPT_SRC_RE.findall(html)
        self.assertGreater(
            len(urls),
            0,
            "Expected at least one external CDN <script src='https://...'> in index.html",
        )

        for url in urls:
            self.assertIsNone(
                FORBIDDEN_CDN_RE.search(url),
                f"INV-11 violation: external CDN script uses @latest or /latest/: {url}",
            )
            self.assertIsNotNone(
                SEMVER_IN_URL_RE.search(url),
                f"INV-11 violation: external CDN script is missing an explicit X.Y.Z version pin: {url}",
            )


if __name__ == "__main__":
    unittest.main()
