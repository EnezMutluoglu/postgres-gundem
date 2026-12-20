import gzip
import importlib.util
from pathlib import Path
import sqlite3
import os
import tempfile
import unittest
from unittest.mock import patch
from contextlib import closing

import app
import community as press
from archive import archive

spec = importlib.util.spec_from_file_location(
    "transfer", Path(__file__).resolve().parents[1] / "deploy/container/arsiv-tasi.py"
)
mover = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mover)


class PressTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        p = patch.object(app, "DATA", self.base)
        p.start()
        self.addCleanup(p.stop)
        app.initialize()

    def put(self, body, ts=10):
        raw = f"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>PostgreSQL 19 est sorti</title><link href="https://blog.dalibo.com/p?utm_source=rss"/><published>2026-11-19T08:00:00Z</published><summary>{body}</summary></entry></feed>""".encode()
        with app.db() as c:
            press.parse_feed(
                c,
                raw,
                "fr",
                "Dalibo",
                "blog.dalibo.com",
                "https://blog.dalibo.com/feed.xml",
                ts,
            )

    def test_append_only_history_pagination_translation_and_backup(self):
        self.put("Premier texte.")
        self.put("Premier texte.")
        self.put("Deuxième texte.", 20)
        self.assertTrue(
            press.translate_one(
                app.db,
                lambda t, language: "Yeni başlık" if "PostgreSQL" in t else "Yeni özet",
            )
        )
        client = app.app.test_client()
        data = client.get("/api/dis-basin?dil=fr").json
        self.assertEqual(
            (data["total"], data["items"][0]["versions"], data["items"][0]["title_tr"]),
            (1, 2, "Yeni başlık"),
        )
        old = client.get("/api/dis-basin/1/gecmis").json
        self.assertEqual(old[0]["excerpt"], "Premier texte.")
        self.assertEqual(client.get("/api/dis-basin?kaynak=yok").json["total"], 0)
        with app.db() as c:
            press.parse_feed(
                c,
                b"<rss><channel/></rss>",
                "fr",
                "Dalibo",
                "blog.dalibo.com",
                "feed",
                30,
            )
        archive(self.base, "2026-11")
        restored = self.base / "restored.sqlite"
        restored.write_bytes(
            gzip.decompress((self.base / "arsiv/gundem-2026-11.sqlite.gz").read_bytes())
        )
        with closing(sqlite3.connect(restored)) as c:
            self.assertEqual(
                c.execute("select count(*) from press_revisions").fetchone()[0], 2
            )
        with app.db() as c:
            self.assertEqual(
                c.execute("select url from press_articles").fetchone()[0],
                "https://blog.dalibo.com/p",
            )

    def test_discovery_requires_independent_provenance_and_keeps_unknown_candidates(
        self,
    ):
        raw = b'<rss><channel><item><title>Postgres 19 - Foo</title><link>https://news.google.com/rss/articles/123</link><source url="https://foo.example">Foo</source></item></channel></rss>'
        with app.db() as c:
            press.parse_feed(c, raw, "en", "", "", press.SEARCH, 5, True)
            self.assertEqual(
                c.execute("select count(*) from press_articles").fetchone()[0], 0
            )
            press.directory(
                c,
                press.INTL,
                b'<div id="pgContentWrap"><table><tr><td><a href="https://foo.example">Foo</a></td></tr></table></div>',
                6,
            )
            press.parse_feed(c, raw, "en", "", "", press.SEARCH, 7, True)
            self.assertEqual(
                c.execute("select count(*) from press_articles").fetchone()[0], 1
            )
        with self.assertRaises(ValueError):
            press.network_url("https://foo.example/rss")

    def test_weekly_restart_and_failure_retry(self):
        calls = []

        def fetch(url):
            calls.append(url)
            if url == "b" and calls.count(url) == 1:
                raise OSError("offline")
            return b"ok"

        tasks = [(u, u, lambda c, b, t: None) for u in ("a", "b")]
        with patch.object(press, "jobs", return_value=tasks):
            for t in (5, 10, 3606, press.WEEK + 6):
                press.scan(app.db, fetch, lambda: t)
        self.assertEqual(calls, ["a", "b", "b", "a"])

    def test_official_revisions_are_archived(self):
        app.save("notes", [{"id": "n", "kind": "dev", "title": "First"}])
        app.save("notes", [{"id": "n", "kind": "dev", "title": "Next"}])
        app.initialize()
        with app.db() as c:
            self.assertEqual(
                c.execute("select count(*) from item_history").fetchone()[0], 2
            )

    def test_publisher_discovery_daily_while_articles_remain_weekly(self):
        calls = []
        jobs = [
            (key, key, lambda c, b, t: None)
            for key in (press.DIRECTORY, press.INTL, press.PLANET)
        ]
        with patch.object(press, "jobs", return_value=jobs):
            for ts in (5, 65, 86406):
                press.scan(app.db, lambda url: calls.append(url) or b"", lambda: ts)
        self.assertEqual(
            calls,
            [press.DIRECTORY, press.INTL, press.PLANET, press.DIRECTORY, press.INTL],
        )

    def test_multilingual_version_check(self):
        with patch.object(
            app, "model_text", return_value="PostgreSQL 17.2 yayımlandı."
        ):
            with self.assertRaises(ValueError):
                app.press_translation("PostgreSQL 17.1 est disponible.", "fr")
        self.assertEqual(
            app.press_translation("Bakım sürümü yayımlandı.", "tr"),
            "Bakım sürümü yayımlandı.",
        )

    def test_product_release_and_reordered_french_terms(self):
        title = "PostGIS Tiger Geocoder 2025.2"
        with patch.object(
            app, "model_text", side_effect=AssertionError("unexpected model call")
        ):
            self.assertEqual(app.press_translation(title, "en"), title)
        source = "La version 3.3 de PostgreSQL Anonymizer est disponible !"
        with patch.object(
            app, "model_text", return_value="PostgreSQL Anonymizer 3.3 yayımlandı!"
        ):
            self.assertEqual(
                app.press_translation(source, "fr"),
                "PostgreSQL Anonymizer 3.3 yayımlandı!",
            )
        with patch.object(app, "model_text", return_value="PostgreSQL 3.4 gerekiyor."):
            with self.assertRaises(ValueError):
                app.press_translation(source, "fr", guided=True)

    def test_asian_title_from_an_english_feed(self):
        title = "AWS Transform の SQL Server から PostgreSQL へのスキーマ検証"
        translated = "AWS Transform ile SQL Server'dan PostgreSQL'e şema doğrulama"
        with patch.object(app, "model_text", return_value=translated) as model:
            self.assertEqual(app.press_translation(title, "en"), translated)
            self.assertEqual(model.call_args.kwargs["source_lang"], "ja")
        self.assertEqual(
            press.article_language("AWS 및 PostgreSQL로 데이터베이스 전환", "en"), "ko"
        )
        self.assertEqual(
            press.article_language(
                "Working with a JavaScript string containing 東京.", "en"
            ),
            "en",
        )

    def test_topic_and_managed_service_meaning_in_live_headlines(self):
        with patch.object(
            app, "model_text", side_effect=AssertionError("unexpected model call")
        ):
            self.assertEqual(
                app.press_translation("The numbers of Postgres 19", "en"),
                "Sayılarla PostgreSQL 19",
            )
        source = "Postgres Gerenciado: O que o Lakebase realmente resolve por você"
        with patch.object(
            app, "model_text", return_value="Lakebase gerçekte sizin için neyi çözüyor?"
        ) as model:
            self.assertEqual(
                app.press_translation(source, "pt"),
                "Yönetilen PostgreSQL: Lakebase gerçekte sizin için neyi çözüyor?",
            )
            self.assertEqual(
                model.call_args.args[0], "O que o Lakebase realmente resolve por você"
            )

    def test_turkish_prose_among_product_names(self):
        source = "CloudNativePG 1.28 provides Quorum-Based Failover and WAL support."
        tr = "CloudNativePG 1.28, Quorum-Based Failover ve WAL desteği sunar."
        with patch.object(app, "translate", return_value=tr):
            self.assertEqual(app.press_translation(source, "en"), tr)
        with patch.object(
            app, "translate", return_value=source.replace("provides", "includes")
        ):
            with self.assertRaises(ValueError):
                app.press_translation(source, "en")

    def test_mixed_plan_sql_and_prose_from_archived_chunks(self):
        plan = (
            "rows=405.00 loops=990) Index Cond: (customer_id = 42) Index Searches: 990 "
            "Buffers: shared hit=3960 -> Bitmap Index Scan on orders_good_idx "
            "(cost=0.00..26.55 rows=2525 width=0) Execution Time: 405.646 ms"
        )
        sql = "CREATE TABLE events ( id bigint, payload jsonb ); SELECT create_distributed_table('events','id');"
        with patch.object(app, "translate", return_value="Planı inceleyin.") as model:
            self.assertEqual(app.press_translation(plan, "en", guided=True), plan)
            self.assertEqual(
                app.press_translation(plan + " Read the plan.", "en", guided=True),
                plan + " Planı inceleyin.",
            )
            self.assertEqual(
                app.press_translation(sql + " Read the plan.", "en", guided=True),
                sql + " Planı inceleyin.",
            )
            self.assertEqual(
                [c.args[0] for c in model.call_args_list], ["Read the plan."] * 2
            )
        roster = (
            "Speakers: Bruce Momjian Vicky Vergara Volunteers: José Alfredo Rodríguez"
        )
        self.assertEqual(
            app.press_translation(roster, "en", guided=True),
            "Konuşmacılar: Bruce Momjian Vicky Vergara Gönüllüler: José Alfredo Rodríguez",
        )
        self.assertIsNone(
            app.translated_roster("Speakers: database engineers and their guests")
        )

    def test_psql_results_and_null_predicates_are_not_translated_as_prose(self):
        table = (
            "ts | temp | prev_temp | running_sum ----+------+-----------+------------- "
            "1 | 20 | | 20 2 | | 20 | 20 3 | 22 | | 42"
        )
        for literal in [
            table,
            "readings; " + table,
            "d.product_id IS NULL;",
            "foo IS NOT NULL;",
        ]:
            with patch.object(app, "translate", return_value="Sonucu okuyun.") as model:
                self.assertEqual(
                    app.press_translation(
                        literal + " Read the result.", "en", guided=True
                    ),
                    literal + " Sonucu okuyun.",
                )
                model.assert_called_once_with("Read the result.", guided=True)
        with patch.object(app, "model_text", return_value="NULL kullanın."):
            with self.assertRaises(ValueError):
                app.press_translation("Utilisez NOT NULL.", "fr", guided=True)

    def test_reviewed_sentence_reused_within_an_archived_chunk(self):
        source = "The unofficial subtitle of this post could be: why NOT NULL constraints are serious business."
        with patch.object(app, "model_text", return_value="Örneği okuyun.") as model:
            result = app.press_translation(
                "Read the example. " + source, "en", guided=True
            )
        self.assertIn("gayriresmî", result)
        self.assertIn("NOT NULL", result)
        self.assertEqual(model.call_count, 1)

    def test_body_sentence_boundaries_and_in_place_guided_retry(self):
        for source, limit in [
            ("First. Second sentence. Last two.", 18),
            ("これは記事。別の記事です。", 6),
            ("x" * 70, 12),
        ]:
            chunks = list(press.body_chunks(source, limit))
            self.assertEqual("".join(source[p : p + n] for p, n in chunks), source)
            self.assertTrue(all(0 < n <= limit for _, n in chunks))
        self.assertEqual(next(press.body_chunks("First. Second sentence.", 17)), (0, 7))
        sentences = {
            "La version 3.3 est prête.": "3.3 sürümü hazır.",
            "PostgreSQL utilise WAL.": "PostgreSQL, WAL kullanır.",
        }
        with patch.object(
            app, "model_text", side_effect=lambda s, **kw: sentences[s]
        ) as model:
            self.assertEqual(
                app.press_translation(" ".join(sentences), "fr", guided=True),
                "3.3 sürümü hazır. PostgreSQL, WAL kullanır.",
            )
            self.assertEqual(model.call_count, 2)
        source = "De 17.1 à 17.2."
        with patch.object(
            app, "model_text", return_value="17.2 sürümünden 17.1 sürümüne."
        ):
            with self.assertRaises(ValueError):
                app.press_translation(source, "fr")

    @unittest.skipUnless(os.name == "posix", "Linux disk aracı")
    def test_archive_transfer_respects_existing_copy(self):
        self.put("Premier texte.")
        archive(self.base, "2026-11")
        target = self.base / "hedef"
        target.mkdir()
        source = self.base / "arsiv"
        mover.transfer(source, target)
        name = "gundem-2026-11.sqlite.gz"
        self.assertEqual(mover.digest(source / name), mover.digest(target / name))
        (target / name).write_bytes(b"incorrect")
        with self.assertRaises(ValueError):
            mover.transfer(source, target)
        self.assertTrue((source / name).exists())
        other = Path("/dev/shm")
        if other.is_dir() and other.stat().st_dev != source.stat().st_dev:
            with tempfile.TemporaryDirectory(dir=other) as disk:
                mover.transfer(source, Path(disk), move=True)
                self.assertFalse((source / name).exists())
                self.assertTrue((Path(disk) / name).exists())
                archive(self.base, "2026-11")
                self.assertFalse((source / name).exists())
