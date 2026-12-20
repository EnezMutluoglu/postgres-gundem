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
        with patch.object(app, "model_text", return_value="en iyi planı seçer.") as model:
            self.assertEqual(
                app.press_translation("Sur valeur_b , il choisira le meilleur plan.", "fr", guided=True),
                "valeur_b için en iyi planı seçer.",
            )
            self.assertEqual(model.call_args.args[0], "il choisira le meilleur plan.")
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

    def test_archived_commands_logs_and_plans_leave_following_prose(self):
        literals = [
            "ADD COLUMN ..",
            "REINDEX INDEX test_idx ;",
            "CREATE PUBLICATION pubs FOR TABLE ONLY accounts;",
            "CREATE SUBSCRIPTION sub CONNECTION 'dbname=db' PUBLICATION pubs;",
            "synchronous_standby_names = FIRST 2(node1,node2);",
            "postgres =# SHOW default_statistics_target ;",
            "CREATE TABLE foo 2 WITH ( fillfactor = 80 ) AS 3 SELECT * 4 FROM bar ;",
            "QUERY PLAN 2 --------- 3 Seq Scan (cost=0.00..23.00) 4 Execution Time: 1.5 ms",
            "oom-kill:constraint=CONSTRAINT_MEMCG,task=postgres,pid=42,uid=26",
            "pg_dump ^ --format=plain ^ --no-owner ^ --file=\"dump.sql\"",
            'pg_restore -h localhost -p 5432 -U "admin" -d "my_db" "dump.backup"',
            "[local] host=localhost port=5432 dbname=db",
            "-- output.sql DO $$ BEGIN PERFORM 1; END; $$; $ psql -f output.sql",
            "-- demo.sql CONNECT user DEF id = '&1' SELECT 1; QUIT $ sqlplus -S /nolog @demo.sql 20",
            "-- id | created_at -- ----+----- -- 1 | 2025-06-04 00:00:00",
            "table_size | toast_size 8 -----+----- 9 70 GB | 33 GB",
            "WHERE NOT EXISTS (...)",
            "VACUUM ( ANALYZE ) ONLY metrics ;",
        ]
        for literal in literals:
            with self.subTest(literal=literal), patch.object(
                app, "model_text", return_value="Sonucu okuyun."
            ) as model:
                self.assertEqual(
                    app.press_translation(literal + " Read it.", "en", guided=True),
                    literal + " Sonucu okuyun.",
                )
                self.assertEqual([c.args[0] for c in model.call_args_list], ["Read it."])
        self.assertFalse(list(press.literal_spans("Select an option. Use pg_dump carefully.")))
        self.assertEqual(press.PRESS_SENTENCE_END.split("CVE-2026-1234 : A CVE-2026-4567 : B"),
                         ["CVE-2026-1234 : A", "CVE-2026-4567 : B"])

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

    def test_logs_format_output_and_links_keep_exact_literal_boundaries(self):
        for literal in (
            "pg_size_pretty(pg_table_size('t')); pg_size_pretty ═════ 10 MB",
            "LOG: checkpoint starting: shutdown immediate LOG: checkpoint complete: wrote 10 buffers (0.1%); [...]",
            'LOG: background worker "logical replication launcher" (PID 17) exited with exit code 1',
            "('|%1$20s|', 'a', NULL) ) AS t(modele, arg1, arg2)",
            "format modele arg1 arg2 A %1$s B [NULL] [NULL] SELECT a FROM t. »B » SELECT %1$I FROM %2$I.%3$I a t B",
            "https://example.org/doc?q=PostgreSQL#section",
        ):
            with self.subTest(literal=literal), patch.object(app, "translate", return_value="Okuyun.") as model:
                source = literal + " Read it."
                self.assertEqual(app.press_translation(source, "en"), literal + " Okuyun.")
                model.assert_called_once_with("Read it.", guided=False)
                self.assertTrue(app.review_checks(source, "Okuyun.", "en"))
        text = "suivi de près par : PostgreSQL 18.4, 17.10, and 16.14 Released!"
        self.assertEqual(app.press_translation(text, "fr", guided=True),
                         "Hemen ardından PostgreSQL 18.4, 17.10 ve 16.14 yayımlandı!")

    def test_sql_and_truncated_psql_header_bypass_the_model(self):
        query = (
            "SELECT ts, temp, lag(temp) OVER (ORDER BY ts) AS prev_respect, "
            "lag(temp) IGNORE NULLS OVER (ORDER BY ts) AS prev_ignore FROM readings;"
        )
        header = "ts | temp | prev_respect | prev_ignore"
        raw = query + " " + header
        with patch.object(app, "model_text", return_value="Sonucu okuyun.") as model:
            self.assertEqual(app.press_translation(raw, "und"), raw)
            self.assertEqual(app.translate(raw), raw)
            model.assert_not_called()
            self.assertEqual(
                app.press_translation("Read the result. " + raw, "en"),
                "Sonucu okuyun. " + raw,
            )
            self.assertEqual(
                [call.args[0] for call in model.call_args_list], ["Read the result."]
            )
        self.assertEqual(app.review_checks(raw, raw, "en"), [])
        self.assertTrue(app.review_checks(raw, raw.replace("IGNORE", "RESPECT"), "en"))
        self.assertTrue(app.review_checks("Read the result. " + raw, raw, "en"))

    def test_quoted_sql_fences_functions_and_following_prose(self):
        for sql in [
            "SELECT 'x; y. z', 3.5 FROM readings;",
            "UPDATE \"table name\" SET msg = 'isn''t; done';",
            "WITH c AS (SELECT 1) SELECT * FROM c;",
            "CREATE FUNCTION f() RETURNS text AS $tag$ BEGIN RETURN 'a; b'; END; $tag$ LANGUAGE plpgsql;",
            "DELETE FROM records WHERE id = 5 /* a; b */;",
            "SELECT 1 -- ;\n FROM readings;",
            "```sql\nSELECT id FROM readings\n```",
            "`SELECT * FROM readings`",
            "CREATE TABLE table_name PARTITION OF parent_table [ ( ) ] FOR VALUES partition_bound_spec",
            "ERROR: cannot execute INSERT in a read-only transaction (SQLSTATE 25006)",
        ]:
            with (
                self.subTest(sql=sql),
                patch.object(app, "model_text", return_value="Örneği okuyun.") as model,
            ):
                self.assertEqual(
                    app.press_translation(
                        sql + " Read the example.", "en", guided=True
                    ),
                    sql + " Örneği okuyun.",
                )
                self.assertEqual(
                    [call.args[0] for call in model.call_args_list],
                    ["Read the example."],
                )
        for prose in [
            "Select the database from the menu; check it.",
            "Update your database; then verify it.",
            "The SELECT statement is useful. Read this;",
            "SELECT 'broken; Read it.",
            "Emit DROP TABLE before prepare output, then check the logs; keep a copy.",
            "ALTER TABLE Behavior on Partitioned Tables in PostgreSQL is important; check it.",
        ]:
            self.assertEqual(list(press.literal_spans(prose)), [])

    def test_article_paragraphs_preserve_code_and_offsets(self):
        sql = "SELECT 'a  b; c' AS label,\n  count(*) FROM samples;"
        raw = (
            "<p>Read <b>this</b> first.</p><pre><code>"
            + sql
            + "</code></pre><p>Then check it.</p>"
        )
        body = press.text(raw)
        self.assertEqual(body, "Read this first.\n\n" + sql + "\n\nThen check it.")
        chunks = [body[i : i + n] for i, n in press.body_chunks(body, 22)]
        self.assertEqual("".join(chunks), body)
        self.assertIn(sql, [c.strip() for c in chunks])
        self.assertEqual(
            [c.strip() for c in chunks if c.strip()],
            ["Read this first.", sql, "Then check it."],
        )
        long = "SELECT '" + "x" * 800 + "' FROM readings;"
        self.assertEqual(press.excerpt("See this. " + long), "See this.")
        self.assertEqual(press.excerpt(long), "")
        self.assertEqual(list(press.body_chunks(long)), [(0, len(long))])

    def test_archived_byline_stays_with_its_title(self):
        self.assertEqual(
            app.normalize_terms("COPY LATEST POSTS", "KOPY EN SON YAYILAR"),
            "COPY SON YAZILAR",
        )
        with patch.object(app, "model_text", side_effect=["Yeni özellikler", "İndeksler"]) as model:
            self.assertEqual(
                app.press_translation("New features By Ada Stone Indexes By Sara Cole", "en", guided=True),
                "Yeni özellikler (Ada Stone) İndeksler (Sara Cole)",
            )
            self.assertEqual([c.args[0] for c in model.call_args_list], ["New features", "Indexes"])

    def test_sentence_boundaries_preserve_abbreviations_and_release_items(self):
        text = "Use e.g. PostgreSQL 17.4. “Try it.” Try again."
        self.assertEqual(
            press.PRESS_SENTENCE_END.split(text),
            ["Use e.g. PostgreSQL 17.4.", "“Try it.”", "Try again."],
        )
        items = "#2623 , Add a field #2850 , Preserve precision"
        self.assertEqual(
            press.PRESS_SENTENCE_END.split(items),
            ["#2623 , Add a field", "#2850 , Preserve precision"],
        )
        self.assertTrue(
            app.identifiers_preserved(
                r"pg_qualstats_index\_advisor()", "pg_qualstats_index_advisor()"
            )
        )
        self.assertFalse(
            app.identifiers_preserved(
                r"pg_qualstats_index\_advisor()", "pg_qualstats_advisor()"
            )
        )
        self.assertTrue(
            app.safe_instruction(
                "More often than not, it works.", "Genellikle çalışır."
            )
        )
        self.assertFalse(
            app.safe_instruction(
                "More often than not, do not restart.", "Genellikle yeniden başlatın."
            )
        )
        self.assertTrue(
            app.reasons_supported(
                "We recommend upgrading to benefit from the latest features.",
                "Yeni özelliklerden yararlanmak için yükseltmenizi öneririz.",
            )
        )
        self.assertFalse(
            app.reasons_supported(
                "We recommend upgrading to benefit from the latest features.",
                "Veri kaybını önlemek için yükseltin.",
            )
        )

    def test_html_code_is_saved_even_for_unfamiliar_syntax(self):
        code = "unknown_tool --flag\n  data 'with  spaces'"
        html = "<p>First.</p><pre><code>" + code + "</code></pre><p>Second.</p>"
        with app.db() as con:
            for _ in range(2):
                press.store(
                    con,
                    "https://example.org/html",
                    "example.org",
                    "en",
                    "Title",
                    html,
                    html,
                    "",
                    "feed",
                    1,
                    1,
                )
            original, excerpt = con.execute(
                "SELECT original,excerpt FROM press_revisions"
            ).fetchone()
            self.assertEqual(excerpt, "First.\n\nSecond.")
            chunks = con.execute(
                "SELECT pos,length,part_kind,translation FROM press_parts ORDER BY pos"
            ).fetchall()
            self.assertEqual(
                "".join(original[i : i + n] for i, n, _, _ in chunks), original
            )
            self.assertEqual(
                [(k, v) for _, _, k, v in chunks],
                [("prose", None), ("literal", code), ("prose", None)],
            )
            self.assertEqual(press.pending_translations(con)["parts"], 2)

    def test_literal_parts_skip_queue_and_translation_memory(self):
        sql = "SELECT id FROM events; "
        with app.db() as con:
            press.store(
                con,
                "https://example.org/part",
                "example.org",
                "en",
                "Title",
                "Summary",
                "First. " + sql + "Second.",
                "",
                "feed",
                1,
                1,
            )
            self.assertEqual(press.pending_translations(con)["parts"], 2)
            con.execute("DELETE FROM news_dirty")
        self.assertTrue(press.translate_fragment(app.db, self.fail, 100, None, None))
        with app.db() as con:
            self.assertEqual(press.pending_translations(con)["parts"], 2)
            self.assertEqual(
                con.execute(
                    "SELECT translation FROM press_parts WHERE pos=7"
                ).fetchone()[0],
                sql.strip(),
            )
            self.assertIsNotNone(con.execute("SELECT 1 FROM news_dirty").fetchone())
            self.assertIsNone(
                con.execute(
                    "SELECT 1 FROM translation_memory WHERE original=?", (sql.strip(),)
                ).fetchone()
            )

    def test_old_offsets_crossing_sql_keep_translated_neighbours(self):
        prefix = "Read the example. SELECT id, "
        suffix = "temp FROM readings; Check the result."
        with app.db() as con:
            press.store(
                con,
                "https://example.org/test",
                "example.org",
                "en",
                "Title",
                "Summary",
                prefix + suffix,
                "",
                "feed",
                1,
                1,
            )
            rev = con.execute("SELECT id FROM press_revisions").fetchone()[0]
            con.execute("INSERT INTO press_chunked VALUES(?)", (rev,))
            con.executemany(
                "INSERT INTO press_parts(revision,pos,length,translation) VALUES(?,?,?,?)",
                [
                    (rev, 0, len(prefix), "Örneği okuyun. SELECT id,"),
                    (rev, len(prefix), len(suffix), None),
                ],
            )
            con.execute(
                "INSERT INTO translation_tasks VALUES('body',?,?,3,'failed',0,'Hata',10)",
                (str(rev), len(prefix)),
            )
        seen = []

        def retry(text, lang):
            seen.append(text)
            return "Sonucu kontrol edin."

        self.assertEqual(
            press.translate_fragment(app.db, self.fail, 100, retry, None), "done"
        )
        self.assertEqual(seen, ["Check the result."])
        with app.db() as con:
            self.assertEqual(
                [
                    tuple(r)
                    for r in con.execute(
                        "SELECT pos,translation FROM press_parts ORDER BY pos"
                    )
                ],
                [
                    (0, "Örneği okuyun. SELECT id,"),
                    (len(prefix), "temp FROM readings; Sonucu kontrol edin."),
                ],
            )
            self.assertIsNone(
                con.execute(
                    "SELECT 1 FROM translation_tasks WHERE kind='body'"
                ).fetchone()
            )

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
