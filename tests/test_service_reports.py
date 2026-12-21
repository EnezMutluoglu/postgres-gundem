import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup

import app
import feeds
import service_feeds
import service_reports


class ServiceReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        location = patch.object(app, "DATA", Path(temp.name))
        location.start()
        self.addCleanup(location.stop)
        app.initialize()
        self.client = app.app.test_client()

    def test_section_links_are_consistent_on_all_pages(self):
        sections = ["/", "/dis-basin", "/cve", "/profiller", "/ayarlar"]
        tools = ["/profiller", "/katalog", "/gecis", "/bakim"]
        for path in sections + tools[1:] + ["/arama"]:
            with self.subTest(path=path), self.client.get(path) as response:
                doc = BeautifulSoup(response.data, "html.parser")
                nav = doc.select_one("header nav")
                self.assertEqual([a["href"] for a in nav.select("a")], sections)
                self.assertEqual(len(nav.select("[aria-current]")), 1)
                if path in tools:
                    self.assertEqual(
                        [a["href"] for a in doc.select("nav.tools-nav a")], tools
                    )

    def test_postgres_versions_and_access_conditions_survive_upgrade(self):
        html = """<table><tbody><tr>
        <td><a href="/support/security/CVE-2026-10000/">CVE-2026-10000</a></td>
        <td>17, 16</td><td>17.4, 16.9</td>
        <td>core server<a>7.0</a><span class="cvssvector">AV:N/AC:L/PR:H/UI:N</span></td>
        <td>Example warning</td></tr></tbody></table>"""
        detail = """<div id="pgContentWrap"><h2>Version Information</h2><table><tbody>
        <tr><td>17</td><td>17.4</td><td>2026-01-01</td></tr>
        <tr><td>16</td><td>16.9</td><td>2026-01-01</td></tr></tbody></table></div>"""
        with patch.object(
            feeds,
            "page",
            side_effect=[BeautifulSoup(s, "html.parser") for s in (html, detail)],
        ):
            row = feeds.advisory(feeds.security_index()[0])
        app.save(
            "security",
            [
                row,
                row | {"id": "CVE-2026-10001", "score": 6.9},
                row | {"id": "CVE-2026-10002", "score": None},
            ],
        )
        app.state("versions", {"16": {"latest": "16.10", "supported": True}})
        with app.db() as con:
            con.execute("INSERT INTO texts VALUES('Example warning','Örnek uyarı')")
        app.initialize()
        report = self.client.get("/api/cve").json
        self.assertEqual(len(report["items"]), 1)
        item = report["items"][0]
        self.assertEqual(
            (item["service"], item["pr"], item["tr"]),
            ("PostgreSQL", "H", "Örnek uyarı"),
        )
        self.assertEqual(item["matrix"], row["matrix"])
        self.assertEqual(report["versions"]["16"]["latest"], "16.10")
        app.state("security_ids", ["CVE-2026-10001"])
        self.assertEqual(self.client.get("/api/cve").json["items"], [])
        self.assertEqual(len(self.client.get("/api/bulletin").json["items"]), 3)
        with self.client.get("/cve") as page:
            self.assertIn("CVE mailleri", page.get_data(as_text=True))

    @patch("service_reports.time.sleep")
    @patch("service_feeds.collect")
    def test_service_snapshot_is_atomic_and_isolated(self, collect, sleep):
        row = {
            "id": "CVE-2026-10010",
            "title": "New login issue",
            "score": 9.0,
            "url": "https://nvd.nist.gov/vuln/detail/CVE-2026-10010",
            "matrix": [{"version": "1.2.3", "affected": "1.2.3", "fixed": ""}],
        }
        collect.side_effect = lambda name: (
            [row] if name in ("etcd", "PgBouncer", "GitLab CE") else []
        )
        service_reports.refresh(app.db, app.queue_official, app.source_status)
        app.initialize()
        report = self.client.get("/api/cve").json
        self.assertEqual(
            {s["name"] for s in report["services"]},
            {"PostgreSQL", *service_feeds.PRODUCTS},
        )
        self.assertEqual(
            {i["service"] for i in report["items"]}, {"etcd", "PgBouncer", "GitLab CE"}
        )
        self.assertEqual(self.client.get("/api/bulletin").json["items"], [])
        with app.db() as con:
            self.assertEqual(app.pending_count(con), 1)
            self.assertEqual(
                con.execute(
                    "SELECT count(*) FROM translation_tasks WHERE ref=?",
                    (row["title"],),
                ).fetchone()[0],
                1,
            )

        # A failed refresh must not clear the last success or hide another service's withdrawal.
        def retry(name):
            if name == "PgBouncer":
                raise OSError("offline")
            return []

        collect.side_effect = retry
        with self.assertLogs(level="ERROR"):
            service_reports.refresh(app.db, app.queue_official, app.source_status)
        report = self.client.get("/api/cve").json
        self.assertEqual([i["service"] for i in report["items"]], ["PgBouncer"])
        status = next(s for s in report["services"] if s["name"] == "PgBouncer")
        self.assertTrue(status["success"])
        self.assertTrue(status["error"])
