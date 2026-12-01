from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
import tempfile
import unittest
from unittest.mock import patch

import app
import dba_review
from flask import Flask, abort, request
import translation_jobs as jobs
import upgrade_reports


class UpgradeReviewTest(unittest.TestCase):
    def setUp(self):
        data = tempfile.TemporaryDirectory()
        self.addCleanup(data.cleanup)
        bind = patch.object(app, "DATA", Path(data.name))
        bind.start()
        self.addCleanup(bind.stop)
        app.initialize()
        self.client = app.app.test_client()

    def notice(self, fixed, **extra):
        return dict(
            id="CVE-test",
            kind="security",
            title="A public advisory",
            url="https://www.postgresql.org/",
            matrix=[dict(major="16", fixed=fixed)],
            component="core server",
            **extra,
        )

    def test_read_baseline_ignores_editorial_and_reopens_real_changes(self):
        app.save("security", [self.notice("16.10", notes=["Apply the update."])])
        app.save(
            "security",
            [
                self.notice(
                    "16.10", notes=["Apply the update!"], summary="Edited summary"
                )
            ],
        )
        item = self.client.get("/api/bulletin").json["items"][0]
        self.assertEqual((item["alert_seq"], item["seq"]), (1, 2))
        app.save(
            "security",
            [
                self.notice(
                    "16.11",
                    notes=["Do not apply this update."],
                    scope=["Only on the standby."],
                )
            ],
        )
        app.initialize()
        item = self.client.get("/api/bulletin").json["items"][0]
        self.assertEqual((item["alert_seq"], item["seq"]), (3, 3))
        diff = self.client.get("/api/duyuru-farki?id=CVE-test&since=2").json
        self.assertEqual(
            [row["field"] for row in diff["changes"]], ["matrix", "scope", "notes"]
        )
        self.assertIn("16.10", diff["changes"][0]["before"][0])

    def test_numeric_range_cves_and_missing_notes(self):
        self.assertEqual(
            upgrade_reports.source_condition("If using PostgreSQL 16.10, rebuild the index."),
            "If using PostgreSQL 16.10",
        )
        app.state(
            "versions",
            {
                "16": {"latest": "16.12"},
                "17": {"latest": "17.2"},
                "18": {"latest": "18.0"},
            },
        )
        for v in ("16.10", "16.12", "18.0"):
            app.save(
                "maintenance",
                [
                    dict(
                        id="bakim:" + v,
                        title="Release " + v,
                        kind="maintenance",
                        version=v,
                        series=v[:2],
                        url="https://www.postgresql.org/docs/" + v,
                        scope=["Only if installed."],
                        incompatibilities=[0] if v == "18.0" else [],
                        notes=["A fix."],
                        verbatim=[],
                    )
                ],
            )
        app.save("security", [self.notice("16.10")])
        r = self.client.get("/api/gecis?from=16.9&to=16.12").json
        self.assertEqual(r["missing"], ["16.11"])
        self.assertEqual([v["version"] for v in r["versions"]], ["16.10", "16.12"])
        self.assertEqual([i["id"] for i in r["cves"]], ["CVE-test"])
        self.assertEqual(
            self.client.get("/api/gecis?from=16.10&to=16.12").json["cves"], []
        )
        r = self.client.get("/api/gecis?from=16&to=18").json
        self.assertEqual(r["missing"], ["17.0"])
        self.assertEqual(r["versions"][0]["sections"][0]["kind"], "incompatibility")
        self.assertEqual(
            self.client.get("/api/gecis?from=16&to=16.99").status_code, 400
        )

    def test_human_approval_wins_a_racing_worker_and_survives_boot(self):
        testing = Flask("review")

        def verify():
            if request.headers.get("X-Test-Admin") != "yes":
                abort(401)

        dba_review.register(testing, app.db, verify, app.review_checks)
        client = testing.test_client()
        route = "/api/admin/ceviri-inceleme"
        auth = {"X-Test-Admin": "yes"}
        text = "Take a full backup before applying the maintenance update to PostgreSQL 16.11."
        human = "PostgreSQL 16.11 bakım güncellemesini uygulamadan önce tam yedek alın."
        with app.db() as c:
            c.execute(
                "INSERT INTO translation_tasks VALUES('official',?,0,3,'failed',0,'Hata',0)",
                (text,),
            )
        self.assertEqual(client.get(route).status_code, 401)
        item = client.get(route, headers=auth).json["items"][0]
        self.assertIsNone(item["candidate"])
        form = {k: item[k] for k in ("kind", "ref", "part", "token")}
        form["translation"] = "Kaynak terimleri eksik."
        rejected = client.post(route, headers=auth, json=form)
        self.assertEqual(rejected.status_code, 422)
        self.assertTrue(any("16.11" in s for s in rejected.json["checks"]))
        started, release = Event(), Event()

        def produce(attempt):
            started.set()
            release.wait(4)
            return "Eski öneri"

        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(
                jobs.run,
                app.db,
                "official",
                text,
                0,
                text,
                "en",
                produce,
                lambda c, v: c.execute(
                    "INSERT OR REPLACE INTO texts VALUES(?,?)", (text, v)
                ),
            )
            self.assertTrue(started.wait(3))
            try:
                form.update(translation=human, reason="Teknik terimleri kontrol ettim.")
                self.assertEqual(
                    client.post(route, headers=auth, json=form).status_code, 200
                )
            finally:
                release.set()
            self.assertEqual(future.result(), "done")
        app.initialize()
        with app.db() as c:
            self.assertEqual(
                c.execute(
                    "SELECT translation FROM texts WHERE original=?", (text,)
                ).fetchone()[0],
                human,
            )
            self.assertEqual(
                c.execute(
                    "SELECT translation FROM translation_memory WHERE original=?",
                    (text,),
                ).fetchone()[0],
                human,
            )
            self.assertEqual(
                c.execute("SELECT count(*) FROM translation_reviews").fetchone()[0], 1
            )
        self.assertEqual(client.post(route, headers=auth, json=form).status_code, 409)

    def test_failed_model_proposal_keeps_its_own_source_segment(self):
        def produce(_):
            jobs.candidate("Second sentence.", "İkinci cümle 99.")
            raise ValueError("Terim farklı")

        source = "First sentence. Second sentence."
        with app.db() as c:
            c.execute(
                "INSERT INTO translation_tasks VALUES('official',?,0,2,'retry',0,'',0)",
                (source,),
            )
        self.assertEqual(
            jobs.run(
                app.db, "official", source, 0, source, "en", produce, lambda *args: None
            ),
            "failed",
        )
        with app.db() as c:
            row = c.execute(dba_review._FIELDS).fetchone()
            item = dba_review.entry(row, app.review_checks)
            self.assertEqual(item["candidate_source"], "Second sentence.")
            self.assertEqual(item["candidate"], "İkinci cümle 99.")
