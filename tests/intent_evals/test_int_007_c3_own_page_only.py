"""INT-007 c3 — only the app's own page can use it, and source PDFs need their exact name."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from db import db
from web_app import app as app_module
from web_app import processor

ROOT = Path(__file__).resolve().parents[2]
OTHER = "https://evil.example"


class OwnPageOnlyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.uploads = Path(tmp.name) / "uploads"
        (self.uploads / "processed").mkdir(parents=True)
        path = str(Path(tmp.name) / "t.db")
        with db.fresh_connection(path) as conn:
            db.init_db(conn)
        for patch in (
            mock.patch.object(db, "DB_PATH", path),
            mock.patch.object(processor, "UPLOAD_FOLDER", self.uploads),
            mock.patch.object(processor, "PROCESSED_FOLDER", self.uploads / "processed"),
            mock.patch.object(processor, "ROOT_DIR", Path(tmp.name)),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.client = app_module.app.test_client()

    def upload(self, **headers):
        return self.client.post(
            "/api/upload", data={"file": (io.BytesIO(b"%PDF-1.4 x"), "a.pdf")}, headers=headers
        )

    def test_c3_1_only_known_host_names(self):
        for host in ("evil.example", "localhost.evil.example", "evil.example:5000"):
            for url in ("/api/net_worth", "/"):
                self.assertEqual(
                    self.client.get(url, headers={"Host": host}).status_code, 400, (host, url)
                )
        for host in ("localhost:5000", "127.0.0.1:5000", "localhost"):
            self.assertEqual(
                self.client.get("/api/net_worth", headers={"Host": host}).status_code, 200, host
            )

    def test_c3_1_allowed_hosts_setting(self):
        code = "import json; from web_app.app import app; print(json.dumps(app.config['TRUSTED_HOSTS']))"
        env = {
            **os.environ, "FLASK_HOST": "0.0.0.0", "ALLOWED_HOSTS": "a.example, b.example",
            "FINANCE_DB_PATH": str(self.uploads / "s.db"), "UPLOAD_FOLDER": str(self.uploads),
        }
        output = subprocess.run(
            [sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=True
        ).stdout
        self.assertEqual(
            json.loads(output.strip().splitlines()[-1]),
            ["127.0.0.1", "localhost", "a.example", "b.example"],
        )

    def test_c3_2_other_websites_are_refused_before_anything_happens(self):
        for headers in (
            {"Origin": OTHER}, {"Origin": "null"}, {"Sec-Fetch-Site": "cross-site"},
            {"Origin": "http://localhost.evil.example"}, {"Origin": "http://localhost:80@evil.example"},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(self.upload(**headers).status_code, 403)
                clean = self.client.post(
                    "/api/duplicates/clean", data="x", content_type="text/plain", headers=headers
                )
                self.assertEqual(clean.status_code, 403)
                self.assertEqual(self.client.get("/api/net_worth", headers=headers).status_code, 403)
        self.assertEqual([p for p in self.uploads.rglob("*") if p.is_file()], [])

    def test_c3_3_the_own_page_works(self):
        for headers in (
            {}, {"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"},
            {"Host": "127.0.0.1:5000", "Origin": "http://127.0.0.1:5000"}, {"Sec-Fetch-Site": "none"},
        ):
            self.assertEqual(self.upload(**headers).status_code, 200, headers)
        # A private network name, once allowed, is also the app's own page
        with mock.patch.dict(app_module.app.config, {"TRUSTED_HOSTS": ["pc.example"]}):
            own = {"Host": "pc.example", "Origin": "https://pc.example"}
            self.assertEqual(self.upload(**own).status_code, 200)

    def test_c3_4_source_pdfs_need_their_exact_name(self):
        stored = self.uploads / "processed" / "0a1b-22_Resumen [nov].pdf"
        stored.write_bytes(b"%PDF-1.4 mine")
        (self.uploads / "notes.txt").write_text("x")

        def get(name):
            return self.client.get("/api/source_pdf", query_string={"name": name})

        for name in ("*.pdf", "?.pdf", "[a-z].pdf", "**", "*", "Resumen*.pdf", ".pdf", "notes.txt",
                     "[nov].pdf", "../../etc/passwd", ".."):
            self.assertEqual(get(name).status_code, 404, name)
        for name in ("Resumen [nov].pdf", stored.name):
            with get(name) as response:
                self.assertEqual((response.status_code, response.data), (200, b"%PDF-1.4 mine"), name)

    def test_c3_4_an_exact_name_wins_over_one_with_an_upload_id(self):
        (self.uploads / "2026_Resumen.pdf").write_bytes(b"%PDF-1.4 other")
        (self.uploads / "processed" / "Resumen.pdf").write_bytes(b"%PDF-1.4 exact")
        with self.client.get("/api/source_pdf?name=Resumen.pdf") as response:
            self.assertEqual(response.data, b"%PDF-1.4 exact")

    def test_c3_5_no_page_can_frame_the_app(self):
        for url, headers in (("/", {}), ("/api/net_worth", {}), ("/api/net_worth", {"Origin": OTHER})):
            with self.client.get(url, headers=headers) as response:
                self.assertEqual(response.headers["X-Frame-Options"], "DENY", url)
                self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])


if __name__ == "__main__":
    unittest.main()
