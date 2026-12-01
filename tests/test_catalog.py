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
