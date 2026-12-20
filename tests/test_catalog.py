import json
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from flask import Flask, abort

import catalog
import catalog_feeds as feeds
import translation_jobs as tasks


class CatalogTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.filename = Path(directory.name) / "catalog.sqlite"
        with self.db() as c:
            c.executescript(
                "CREATE TABLE items(id TEXT,source TEXT,data TEXT); CREATE TABLE texts(original TEXT PRIMARY KEY,translation TEXT)"
            )
            tasks.setup(c)
            with patch.object(catalog.distro, "sources", return_value=[]):
                catalog.setup(c)
            c.execute("UPDATE catalog_sources SET next_check=9999999999")
        web = Flask(__name__)
        catalog.register(web, self.db)
        self.auth = True

        def verify():
            if not self.auth:
                abort(401)

        catalog.register_admin(web, self.db, verify)
        self.client = web.test_client()

    @contextmanager
    def db(self):
        con = sqlite3.connect(self.filename)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    def add(self, key="pgxn:test", kind="extension"):
        spec = feeds.source(
            key, key, "https://example.org/dist/test.json", kind, name="test"
        )
        with self.db() as c:
            catalog.add_source(c, spec)
        return spec

    def test_project_release_status_is_distinct_from_pgxn_version_and_history(self):
        pgxn = self.add("pgxn:test")
        project = self.add("project:test:24")
        catalog.publish(
            self.db,
            pgxn,
            pgxn["url"],
            None,
            1,
            "pgxn",
            [{"name": "test", "version": "1.0", "extension_kind": "pgxn"}],
        )
        record = {
            "name": "test",
            "project_version": "v2.0",
            "extension_kind": "project",
            "source_url": "https://github.com/demo/test/releases/tag/v2.0",
        }
        catalog.publish(self.db, project, project["url"], None, 2, "one", [record])
        card = self.client.get("/api/catalog?q=test").json["items"][0]
        self.assertEqual(
            (card["version"], card["sources"][0]["project_version"]), ("1.0", "v2.0")
        )
        previous = "one"
        for token in (feeds.NO_STABLE_RELEASE, feeds.PROJECT_MISMATCH):
            catalog.publish(self.db, project, project["url"], previous, 3, token, [])
            previous = token
            sources = self.client.get("/api/admin/catalog/sources").json["sources"]
            source = next(s for s in sources if s["key"] == project["key"])
            self.assertEqual(
                source["no_stable_release"], token == feeds.NO_STABLE_RELEASE
            )
            self.assertEqual(bool(source["error"]), token == feeds.PROJECT_MISMATCH)
            card = self.client.get("/api/catalog?q=test").json["items"][0]
            self.assertEqual(card["version"], "1.0")
            self.assertFalse(any(s.get("project_version") for s in card["sources"]))
        with self.db() as con:
            self.assertEqual(
                con.execute(
                    "SELECT count(*) FROM catalog_facts WHERE key=?", (project["key"],)
                ).fetchone()[0],
                1,
            )

    def test_directory_discovery_metadata_and_local_memory(self):
        directory = b'<a href="abc.json">abc</a><a href="../wrong.json">..</a><a href="abc/">abc</a>'
        self.assertEqual(feeds.parse_directory(directory), ["abc"])
        index = feeds.seeds()[-1]
        catalog.publish(self.db, index, index["url"], None, 50, "v", [{"name": "abc"}])
        spec = feeds.distrib("abc")
        meta = dict(
            name="abc",
            version="3.0",
            prereqs={"runtime": {"requires": {"PostgreSQL": "12.1", "dep": "2.0"}}},
            provides={
                "abc_test": {"abstract": "Tests extensions", "version": "2.1"},
                "abc_two": {"abstract": "Tests extensions"},
            },
            resources={"repository": {"web": "https://github.com/demo/abc"}},
        )
        rows = feeds.pgxn_records(meta, spec, spec["url"])
        catalog.publish(self.db, spec, spec["url"], None, 100, "v1", rows)
        with self.db() as c:
            self.assertEqual(
                c.execute(
                    "SELECT count(*) FROM translation_tasks WHERE ref='Tests extensions'"
                ).fetchone()[0],
                1,
            )
            c.execute(
                "INSERT INTO translation_memory(language,original,translation) VALUES('en','Tests extensions','Eklentileri sınar')"
            )
        result = self.client.get("/api/catalog?q=abc_test").json
        self.assertEqual(result["total"], 1)
        card = result["items"][0]
        self.assertEqual(
            (card["description_tr"], card["version"]), ("Eklentileri sınar", "2.1")
        )
        self.assertEqual(card["compatibility"][0]["relation"], "prerequisite")
        self.assertEqual(card["dependencies"], ["dep 2.0"])
        candidates = self.client.get("/api/admin/catalog/sources").json["candidates"]
        self.assertEqual(len(candidates), 2)
        self.assertEqual(
            {r["url"] for r in candidates}, {"https://github.com/demo/abc/releases/latest"}
        )
        self.auth = False
        self.assertEqual(
            self.client.post(
                "/api/admin/catalog/sources/" + str(candidates[0]["id"]),
                json={"decision": "approve"},
            ).status_code,
            401,
        )
        self.auth = True
        for status in (200, 409):
            self.assertEqual(
                self.client.post(
                    "/api/admin/catalog/sources/" + str(candidates[0]["id"]),
                    json={"decision": "approve"},
                ).status_code,
                status,
            )
        with self.db() as c:
            self.assertEqual(
                c.execute(
                    "SELECT count(*) FROM catalog_sources WHERE key LIKE 'project:%'"
                ).fetchone()[0],
                1,
            )

    def test_rollback_partial_mirror_and_history(self):
        spec = self.add()
        first = {"name": "first", "source_url": spec["url"]}
        catalog.publish(self.db, spec, spec["url"], None, 10, "a", [first])

        def interrupted():
            yield {"name": "broken"}
            raise OSError("connection lost")

        with self.assertRaises(OSError):
            catalog.publish(self.db, spec, spec["url"], "a", 20, "b", interrupted())
        self.assertEqual(
            [r["name"] for r in self.client.get("/api/catalog").json["items"]],
            ["first"],
        )
        catalog.publish(self.db, spec, spec["url"], "a", 30, "c", [{"name": "second"}])
        catalog.publish(self.db, spec, spec["url"], "a", 40, "stale", [first])
        with self.db() as c:
            self.assertEqual(
                c.execute("SELECT count(*) FROM catalog_revisions").fetchone()[0], 2
            )
            self.assertEqual(
                c.execute("SELECT count(*) FROM catalog_changes").fetchone()[0], 3
            )
            self.assertEqual(
                c.execute("SELECT count(*) FROM catalog_facts").fetchone()[0], 2
            )
        self.assertEqual(
            self.client.get("/api/catalog").json["items"][0]["name"], "second"
        )

    def test_daily_discovery_proof_fallback_and_permanent_veto(self):
        spec = feeds.source(
            "test-archive",
            "test",
            "https://archive.example.org/index",
            "packages",
            driver="apt",
            distro="debian",
        )
        url = "https://mirror.example.org/index"
        proof = "https://archive.example.org/mirrors"
        with self.db() as con:
            catalog.add_source(con, spec)
        endpoint = "/api/admin/catalog/sources"
        with (
            patch.object(catalog.distro, "discover", return_value=[(url, proof)]),
            patch.object(
                catalog.distro,
                "verify_mirror",
                return_value="İmza ve kapsam doğrulandı",
            ) as verify,
            patch.object(feeds, "discover", return_value=[]),
            patch.object(catalog.time, "time", return_value=100),
        ):
            self.assertTrue(catalog.discover_daily(self.db))
            self.assertFalse(catalog.discover_daily(self.db))
            self.assertTrue(catalog.verify_one(self.db, {}))
            self.assertFalse(catalog.verify_one(self.db, {}))
            state = self.client.get(endpoint).json["discovery"]
            self.assertEqual(
                (state["automatic"], state["last"], state["next"]), (1, 100, 86500)
            )
            cid = state["recent"][0]["id"]
            verify.assert_called_once()

            def fetch(_spec, address, previous):
                if address != url:
                    raise OSError("primary offline")
                return "t", [{"package": "postgresql-16"}]

            with patch.object(catalog.distro, "collect", side_effect=fetch):
                catalog.refresh_one(self.db, "distro")
            with self.db() as con:
                self.assertEqual(
                    con.execute(
                        "SELECT active_url FROM catalog_sources WHERE key=?",
                        (spec["key"],),
                    ).fetchone()[0],
                    url,
                )
            self.assertEqual(
                self.client.post(
                    endpoint + "/" + str(cid), json={"decision": "reject"}
                ).status_code,
                200,
            )
            catalog.publish(self.db, spec, url, "t", 105, "late", [])
        with (
            patch.object(catalog.time, "time", return_value=90000),
            patch.object(catalog.distro, "discover", return_value=[(url, proof)]),
            patch.object(feeds, "discover", return_value=[]),
        ):
            self.assertTrue(catalog.discover_daily(self.db))
            self.assertFalse(catalog.verify_one(self.db, {}))
        with self.db() as con:
            self.assertEqual(
                tuple(
                    con.execute(
                        "SELECT active_url,token FROM catalog_sources WHERE key=?",
                        (spec["key"],),
                    ).fetchone()
                ),
                (None, "t"),
            )
            self.assertEqual(
                con.execute(
                    "SELECT status FROM catalog_candidates WHERE id=?", (cid,)
                ).fetchone()[0],
                "rejected",
            )

    def test_project_recheck_keeps_record_on_outage_and_withdraws_on_mismatch(self):
        key = "project:abc"
        url = "https://api.github.com/repos/demo/abc/releases/latest"
        with self.db() as con:
            catalog.candidate(con, key, url, "https://api.pgxn.org/dist/abc.json")
        with (
            patch.object(feeds, "verify_candidate", return_value="Proje doğrulandı"),
            patch.object(catalog.time, "time", return_value=100),
        ):
            self.assertTrue(catalog.verify_one(self.db, {}))
        with self.db() as con:
            project = json.loads(
                con.execute(
                    "SELECT spec FROM catalog_sources WHERE key LIKE 'project:%'"
                ).fetchone()[0]
            )
        catalog.publish(self.db, project, project["url"], None, 101, "abc", [{"name": "abc"}])
        with (
            patch.object(
                feeds, "verify_candidate", side_effect=TimeoutError("Zaman aşımı")
            ),
            patch.object(catalog.time, "time", return_value=86600),
        ):
            self.assertTrue(catalog.verify_one(self.db, {}))
        recent = self.client.get("/api/admin/catalog/sources").json["discovery"][
            "recent"
        ]
        self.assertEqual(
            (recent[0]["verified"], recent[0]["issue"]), (100, "Zaman aşımı")
        )
        with (
            patch.object(
                feeds, "verify_candidate", side_effect=ValueError("Sahip değişti")
            ),
            patch.object(catalog.time, "time", return_value=90600),
        ):
            self.assertTrue(catalog.verify_one(self.db, {}))
        with self.db() as con:
            self.assertEqual(
                con.execute(
                    "SELECT status FROM catalog_candidates WHERE key=?", (key,)
                ).fetchone()[0],
                "pending",
            )
            self.assertIsNone(
                con.execute(
                    "SELECT 1 FROM catalog_sources WHERE key=?", (project["key"],)
                ).fetchone()
            )
            self.assertEqual(
                con.execute(
                    "SELECT count(*) FROM catalog_facts WHERE key=?", (project["key"],)
                ).fetchone()[0],
                1,
            )

    def test_admin_decision_during_automatic_verification_wins(self):
        route = "/api/admin/catalog/sources"
        with self.db() as con:
            catalog.candidate(
                con,
                "project:abc",
                "https://api.github.com/repos/demo/abc/releases/latest",
                "https://api.pgxn.org/dist/abc.json",
            )
        cid = self.client.get(route).json["candidates"][0]["id"]

        def reviewer(*args, **kwargs):
            self.assertEqual(
                self.client.post(
                    f"{route}/{cid}", json={"decision": "reject"}
                ).status_code,
                200,
            )
            return "Proje doğrulandı"

        with patch.object(feeds, "verify_candidate", side_effect=reviewer):
            self.assertTrue(catalog.verify_one(self.db, {}))
        self.assertEqual(self.client.get(route).json["discovery"]["automatic"], 0)
        self.assertFalse(catalog.verify_one(self.db, {}))

    def test_legacy_decisions_migrate_without_reopening_rejected_sources(self):
        with self.db() as con:
            con.execute("DROP TABLE catalog_candidates")
            con.execute("""CREATE TABLE catalog_candidates(id INTEGER PRIMARY KEY,key TEXT,url TEXT,
                evidence TEXT,status TEXT DEFAULT 'pending', UNIQUE(key,url))""")
            for cid, status in enumerate(("pending", "approved", "rejected"), 1):
                con.execute(
                    "INSERT INTO catalog_candidates VALUES(?,?,?,?,?)",
                    (
                        cid,
                        "project:ext",
                        f"https://github.com/demo/ext{cid}",
                        "https://api.pgxn.org/dist/ext.json",
                        status,
                    ),
                )
            catalog.setup(con)
            catalog.setup(con)
            self.assertEqual(
                [
                    tuple(r)
                    for r in con.execute(
                        "SELECT id,status,due FROM catalog_candidates ORDER BY id"
                    )
                ],
                [(1, "pending", 0), (2, "approved", 0), (3, "rejected", 0)],
            )

    def test_legacy_project_release_ids_decisions_and_quota_retries_survive_upgrade(
        self,
    ):
        prefix = "https://api.github.com/repos/Demo/"
        evidence = "https://api.pgxn.org/dist/abc.json"
        failed = "HTTP Error 403: rate limit exceeded"
        with self.db() as con:
            for name, status in (
                ("abc", "pending"),
                ("manual", "approved"),
                ("veto", "rejected"),
            ):
                url = prefix + name + "/releases/latest"
                cid = con.execute(
                    """INSERT INTO catalog_candidates(key,url,evidence,status,reason,due)
                       VALUES(?,?,?,?,?,9999999999)""",
                    ("project:" + name, url, evidence, status, failed),
                ).lastrowid
                if status == "approved":
                    spec = feeds.source(
                        "project:manual:" + str(cid),
                        "manual",
                        url,
                        "extension",
                        name=name,
                        approval_id=cid,
                    )
                    catalog.add_source(con, spec)
                    con.execute(
                        "UPDATE catalog_sources SET next_check=9999999999,error=?,active_url=url,token='old' WHERE key=?",
                        (failed, spec["key"]),
                    )
            with patch.object(catalog.distro, "sources", return_value=[]):
                catalog.setup(con)
            self.assertEqual(
                [
                    tuple(r)
                    for r in con.execute(
                        "SELECT status,due FROM catalog_candidates ORDER BY id"
                    )
                ],
                [("pending", -1), ("approved", 9999999999), ("rejected", 9999999999)],
            )
            new_url = "https://github.com/demo/manual/releases/latest"
            row = con.execute(
                "SELECT url,spec,token,active_url,next_check,error FROM catalog_sources WHERE key=?",
                (spec["key"],),
            ).fetchone()
            self.assertEqual(
                (row[0], json.loads(row[1])["url"], *row[2:]),
                (new_url, new_url, "old", None, -1, failed),
            )
            catalog.candidate(
                con,
                "project:veto",
                "https://github.com/demo/veto/releases/latest",
                evidence,
            )
            self.assertEqual(
                con.execute("SELECT count(*) FROM catalog_candidates").fetchone()[0], 3
            )
        with (
            patch.object(
                feeds, "verify_candidate", return_value="Proje doğrulandı"
            ) as check,
            patch.object(catalog.time, "time", return_value=100),
        ):
            self.assertTrue(catalog.verify_one(self.db, {}))
            self.assertEqual(
                check.call_args.args[1], "https://github.com/demo/abc/releases/latest"
            )
            with self.db() as con:
                catalog.candidate(
                    con,
                    "project:later",
                    "https://github.com/demo/later/releases/latest",
                    evidence,
                )
            self.assertFalse(catalog.verify_one(self.db, {}))
        with patch.object(feeds, "collect", return_value=("fresh", [])) as collect:
            self.assertTrue(catalog.refresh_one(self.db, "catalog"))
            self.assertEqual(collect.call_args.args[1:], (new_url, None))
        with self.db() as con:
            self.assertEqual(
                tuple(
                    con.execute(
                        "SELECT active_url,error,token FROM catalog_sources WHERE key=?",
                        (spec["key"],),
                    ).fetchone()
                ),
                (new_url, None, "fresh"),
            )

    def test_duplicate_release_spelling_preserves_veto_and_withdraws_duplicate_source(
        self,
    ):
        key = "project:veto"
        url = "https://github.com/demo/veto/releases/latest"
        evidence = "https://api.pgxn.org/dist/veto.json"
        with self.db() as con:
            blocked = con.execute(
                "INSERT INTO catalog_candidates(key,url,evidence,status) VALUES(?,?,?,'rejected')",
                (
                    key,
                    "https://api.github.com/repos/Demo/Veto/releases/latest",
                    evidence,
                ),
            ).lastrowid
            duplicate = con.execute(
                "INSERT INTO catalog_candidates(key,url,evidence,status) VALUES(?,?,?,'approved')",
                (key, url, evidence),
            ).lastrowid
            source = key + ":" + str(duplicate)
            spec = feeds.source(
                source, "veto", url, "extension", name="veto", approval_id=duplicate
            )
            catalog.add_source(con, spec)
        catalog.publish(self.db, spec, url, None, 100, "v1", [{"name": "veto"}])
        with self.db() as con:
            for _ in range(2):
                catalog.migrate_project_releases(con)
                catalog.candidate(
                    con, key, "https://github.com/DEMO/Veto/releases/latest", evidence
                )
            self.assertEqual(
                [
                    tuple(r)
                    for r in con.execute("SELECT id,url,status FROM catalog_candidates")
                ],
                [(blocked, url, "rejected")],
            )
            self.assertIsNone(
                con.execute(
                    "SELECT key FROM catalog_sources WHERE key=?", (source,)
                ).fetchone()
            )
            self.assertEqual(
                con.execute(
                    "SELECT count(*) FROM catalog_facts WHERE key=?", (source,)
                ).fetchone()[0],
                1,
            )

    def test_missing_approval_and_working_failover(self):
        spec = self.add()
        other = "https://mirror.example.com/dist/test.json"
        proof = "https://example.org/verified/mirrors"
        calls = []

        def get(spec, url, previous):
            calls.append(url)
            if url == other:
                return "abc", [{"name": "mirror-entry"}]
            raise OSError("primary unavailable")

        with (
            patch.object(feeds, "collect", side_effect=get),
            patch.object(feeds, "discover", return_value=[(other, proof)]),
        ):
            self.assertTrue(catalog.refresh_one(self.db))
            self.assertEqual(calls, [spec["url"]])
            cid = self.client.get("/api/admin/catalog/sources").json["candidates"][0][
                "id"
            ]
            self.client.post(
                f"/api/admin/catalog/sources/{cid}", json={"decision": "approve"}
            )
            catalog.refresh_one(self.db)
        with self.db() as c:
            saved = c.execute(
                "SELECT active_url,error,primary_error FROM catalog_sources WHERE key=?",
                (spec["key"],),
            ).fetchone()
            self.assertEqual((saved[0], saved[1]), (other, None))
            self.assertIn("primary unavailable", saved[2])

    def test_arch_target_and_authority_do_not_leak_between_distributions(self):
        spec = self.add("rhel:pgdg", "packages")
        spec.update(distro="rhel", release="9", repo="pgdg", arch="amd64")
        with self.db() as c:
            catalog.add_source(c, spec)
        facts = [
            dict(
                package="postgresql16-test",
                pg="16",
                extensions=["one", "two"],
                version="1:1.2-3",
                source_url=spec["url"],
            ),
            dict(
                package="postgresql16-test",
                distro="rocky",
                pg="16",
                extensions=["one"],
                version="1:1.2-3",
                source_url=spec["url"],
            ),
        ]
        catalog.publish(self.db, spec, spec["url"], None, 100, "v1", facts)
        data = self.client.get("/api/catalog/facts?distro=rocky&arch=x86_64").json
        self.assertEqual(data["total"], 1)
        self.assertEqual(data["items"][0]["distro"], "rocky")
        self.assertEqual(
            self.client.get("/api/catalog/facts?arch=aarch64").json["total"], 0
        )
        self.assertEqual(
            self.client.get("/api/catalog?q=one").json["items"][0]["packages"][0]["pg"],
            "16",
        )

    def test_core_sources_and_release_identity(self):
        url = "https://www.postgresql.org/docs/16/release-16-11.html"
        example = "https://mirror.example.com/docs/16/release-16-11.html"

        def body(v):
            return f'<html><head><title>Release notes</title><link rel="alternate" hreflang="en" href="{example}"></head><body><div id="docContent"><div class="sect1"><h2>E.5. Release {v} #</h2></div></div></body></html>'.encode()

        native = feeds.core_equivalents(url)[0]
        catalog.fetch_core(self.db, url, lambda _: body("16.11"))
        with self.db() as c:
            row = c.execute(
                "SELECT status FROM catalog_candidates WHERE url=?", (example,)
            ).fetchone()
            self.assertEqual(row[0], "pending")

        def offline(_):
            raise OSError("primary offline")

        with patch.object(feeds, "read", return_value=body("16.10")) as alt:
            with self.assertRaises(OSError):
                catalog.fetch_core(self.db, url, offline)
            alt.assert_called_once_with(native)
        with patch.object(feeds, "read", return_value=body("16.11")):
            self.assertEqual(catalog.fetch_core(self.db, url, offline), body("16.11"))

    def test_calendar_and_postgis_source_evidence(self):
        body = b"<h2>Upcoming minor releases</h2><ul><li>February 11th, 2027</li></ul><h2>Next major release</h2><ul><li>May 25th, 2029</li></ul>"
        dates = feeds.roadmap(body)
        self.assertEqual(dates, [{"date": "2027-02-11"}])
        spec = feeds.seeds()[0]
        catalog.publish(self.db, spec, spec["url"], None, 100, "v1", dates)
        self.assertEqual(self.client.get("/api/calendar").json["checked"], 100)
        text = b'<article><h1><a href="/one/">PostGIS 3.7.0</a></h1><p>This version requires GEOS 3.10+, PostgreSQL 14-19, and libgmp. More details.</p></article>'
        project = feeds.postgis(text, "https://postgis.net/news/")[0]
        self.assertEqual(
            (
                project["compatibility"][0]["min_major"],
                project["compatibility"][0]["max_major"],
            ),
            (14, 19),
        )
        self.assertEqual(
            project["dependencies"], ["GEOS 3.10+, PostgreSQL 14-19, and libgmp"]
        )

    def test_unpublished_vex_has_a_distinct_admin_status_and_no_advisory(self):
        spec = catalog.distro.vex_source("CVE-2026-1234")
        with self.db() as c:
            catalog.add_source(c, spec)
        catalog.publish(
            self.db, spec, spec["url"], None, 100, catalog.distro.NO_VEX, None
        )
        row = self.client.get("/api/admin/catalog/sources").get_json()["sources"][0]
        self.assertTrue(row["no_vex"])
        self.assertTrue(row["index_url"].endswith("/index.txt"))
        self.assertIsNone(row["error"])
        with self.db() as c:
            self.assertFalse(c.execute("SELECT 1 FROM catalog_current").fetchone())

    def test_vex_follows_official_and_other_publishers_once(self):
        with self.db() as c:
            c.execute("INSERT INTO items VALUES('CVE-2026-1234','security','{}')")
        specs = [
            self.add("rhel/vex/old", "advisories"),
            self.add("upstream", "advisories"),
        ]
        specs[0]["driver"] = "redhat-vex"
        for spec, cve in zip(specs, ("CVE-2026-1235", "CVE-2026-1236")):
            with self.db() as c:
                catalog.add_source(c, spec)
            catalog.publish(
                self.db,
                spec,
                spec["url"],
                None,
                100,
                "a",
                [{"cve": cve, "package": "x"}],
            )
        for _ in range(2):
            catalog.catalog_security_jobs(self.db)
        with self.db() as c:
            keys = {
                r[0]
                for r in c.execute(
                    "SELECT key FROM catalog_sources WHERE key LIKE 'vex:%'"
                )
            }
        self.assertEqual(keys, {"vex:CVE-2026-1234", "vex:CVE-2026-1236"})

    def test_first_pass_serves_each_publisher_bucket(self):
        cases = [
            ("a1", "debian", "advisories"),
            ("a2", "debian", "advisories"),
            ("b", "rocky", "advisories"),
            ("c", "rocky", "packages"),
        ]
        with self.db() as c:
            for key, distro, kind in cases:
                catalog.add_source(
                    c,
                    feeds.source(
                        key, key, "https://example.org/" + key, kind, distro=distro
                    ),
                )
        calls = []

        def collect(spec, url, previous):
            calls.append(spec["key"])
            return "complete", []

        with patch.object(catalog.distro, "collect", side_effect=collect):
            for _ in range(4):
                catalog.refresh_one(self.db, "distro")
        self.assertEqual(calls, ["a1", "b", "c", "a2"])
