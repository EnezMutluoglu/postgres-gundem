import io
import json
import os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import tempfile
import unittest
from unittest.mock import Mock, patch

import app
import community
import translation_jobs as tasks


class TranslationQueueTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        data = patch.object(app, "DATA", Path(directory.name))
        data.start()
        self.addCleanup(data.stop)
        app.initialize()

    def test_final_gemma_attempt_changes_prompt_and_resets_afterwards(self):
        prompts = []

        def respond(req, **kwargs):
            prompts.append(json.loads(req.data)["prompt"])
            return io.BytesIO(b'{"content":"Kontrol edin."}')

        with (
            patch.dict(os.environ, GUNDEM_TRANSLATOR="gemma"),
            patch.object(app, "urlopen", side_effect=respond),
        ):
            for attempt in (2, 3):
                with tasks.deadline(20, attempt):
                    app.translate("Check it.", guided=True)
            app.translate("Check it.", guided=True)
        self.assertNotEqual(prompts[0], prompts[1])
        self.assertEqual(prompts[0], prompts[2])

    def test_legacy_part_migration_preserves_offsets_and_translations(self):
        import sqlite3

        with sqlite3.connect(":memory:") as con:
            con.execute("""CREATE TABLE press_parts(revision INTEGER, pos INTEGER, length INTEGER,
                           translation TEXT, retry INTEGER DEFAULT 0, PRIMARY KEY(revision,pos))""")
            con.execute("INSERT INTO press_parts VALUES(3,5,19,'Eski metin',0)")
            community.setup(con)
            community.setup(con)
            self.assertEqual(
                con.execute("SELECT * FROM press_parts").fetchall(),
                [(3, 5, 19, "Eski metin", 0, "legacy")],
            )

    def test_recovery_retries_old_failures_once_without_resetting_attempts(self):
        with app.db() as con:
            con.execute("DELETE FROM state WHERE key='translation_recovery_v156'")
            con.execute(
                "INSERT INTO translation_tasks VALUES('body','2',7,3,'failed',9999,'Hata',50)"
            )
            tasks.sync_editorial(con, {})
            self.assertEqual(
                tuple(
                    con.execute(
                        "SELECT attempts,status,due FROM translation_tasks"
                    ).fetchone()
                ),
                (3, "failed", 0),
            )
            con.execute("UPDATE translation_tasks SET due=8888")
            tasks.sync_editorial(con, {})
            self.assertEqual(
                con.execute("SELECT due FROM translation_tasks").fetchone()[0], 8888
            )

    def test_split_translation_keeps_instruction_alignment_after_restart(self):
        source = "Use memory to size the index. Do not restart."
        first = "İndeksi boyutlandırmak için belleği kullanın. Boyutu ölçün."
        with patch.object(app, "model_text", side_effect=[first, "Yeniden başlatmayın."]):
            result = app.translate(source, guided=True)
        self.assertEqual(result, first + "\nYeniden başlatmayın.")
        self.assertTrue(app.reasons_supported(source, result))
        self.assertFalse(app.reasons_supported(source, first + "\nDenemek için yeniden başlatmayın."))
        self.assertFalse(app.safe_instruction(source, first + "\nYeniden başlatın."))
        with app.db() as con:
            con.execute("INSERT INTO texts VALUES(?,?)", (source, result))
        app.initialize()
        with app.db() as con:
            self.assertEqual(con.execute("SELECT translation FROM texts WHERE original=?", (source,)).fetchone()[0], result)

    def test_rejected_combined_translation_records_the_entire_candidate(self):
        source = "Use PostgreSQL 18. Check it."
        result = "PostgreSQL 17 kullanın. Kontrol edin."
        with app.db() as con:
            con.execute("INSERT INTO translation_tasks VALUES('official',?,0,3,'failed',0,'',0)", (source,))
        with patch.object(app, "translate", return_value=result):
            app.translate_round()
        with app.db() as con:
            row = con.execute("SELECT source,candidate FROM translation_candidates").fetchone()
            self.assertEqual(tuple(row), (source, result))

    def test_context_retry_only_advances_related_failures_once(self):
        with app.db() as con:
            con.execute("DELETE FROM state WHERE key='translation_recovery_v155'")
            for part, candidate in enumerate(("[[T0]", "Diğer")):
                con.execute(
                    "INSERT INTO translation_tasks VALUES('body','2',?,4,'failed',9999,'Hata',50)",
                    (part,),
                )
                con.execute(
                    "INSERT INTO translation_candidates VALUES('body','2',?,'demo',?)",
                    (part, candidate),
                )
            tasks.sync_editorial(con, {})
            self.assertEqual(
                [r[0] for r in con.execute("SELECT due FROM translation_tasks ORDER BY part")],
                [0, 9999],
            )
            con.execute("UPDATE translation_tasks SET due=1111")
            tasks.sync_editorial(con, {})
            self.assertEqual(con.execute("SELECT min(due) FROM translation_tasks").fetchone()[0], 1111)

    def test_unsplit_and_partly_translated_articles_count_once(self):
        with app.db() as con:
            body = "A full sentence. " * 80
            for lang in ("en", "tr"):
                community.store(
                    con,
                    f"https://example.org/{lang}",
                    "example.org",
                    lang,
                    "Title",
                    "Short",
                    body,
                    "",
                    "feed",
                    1,
                    1,
                )
            revision, original = con.execute(
                "SELECT id,original FROM press_revisions WHERE lang='en'"
            ).fetchone()
            parts = list(community.body_chunks(original))
            self.assertGreater(len(parts), 1)
            self.assertEqual(
                community.pending_translations(con),
                {"titles": 1, "excerpts": 1, "parts": len(parts)},
            )
            con.execute("INSERT INTO press_chunked VALUES(?)", (revision,))
            con.executemany(
                "INSERT INTO press_parts(revision,pos,length) VALUES(?,?,?)",
                [(revision, pos, n) for pos, n in parts],
            )
            con.execute("UPDATE press_parts SET translation='Tamam' WHERE pos=0")
            con.execute(
                "INSERT INTO translation_tasks VALUES('press',?,0,3,'failed',0,'',1)",
                (str(revision),),
            )
            self.assertEqual(
                community.pending_translations(con),
                {"titles": 0, "excerpts": 1, "parts": len(parts) - 1},
            )

    def test_recovery_migration_schedules_failed_once_and_keeps_verified_text(self):
        with app.db() as con:
            con.execute("DELETE FROM state WHERE key='translation_recovery_v121'")
            con.execute(
                "INSERT INTO texts VALUES('Verified text', 'Doğrulanmış metin')"
            )
            con.executemany(
                "INSERT INTO translation_tasks VALUES(?,?,?,?,?,?,?,?)",
                [
                    ("body", "1", 0, 3, "failed", 1234, "Hata", 100),
                    ("official", "Source", 0, 3, "failed", 1234, "Hata", 100),
                    ("press", "2", 1, 1, "retry", 345, "Geçici", 120),
                ],
            )
            tasks.sync_editorial(con, {"Source": "Kaynak"})
            self.assertEqual(
                dict(con.execute("SELECT original,translation FROM texts")),
                {
                    "Source": "Kaynak",
                    "Verified text": "Doğrulanmış metin",
                },
            )
            self.assertEqual(
                [
                    tuple(r)
                    for r in con.execute(
                        "SELECT kind,attempts,status,due,detail FROM translation_tasks ORDER BY kind"
                    )
                ],
                [
                    ("body", 3, "failed", 0, "Hata"),
                    ("press", 1, "retry", 345, "Geçici"),
                ],
            )
            con.execute("UPDATE translation_tasks SET due=9999 WHERE kind='body'")
        app.initialize()
        with app.db() as con:
            self.assertEqual(
                con.execute(
                    "SELECT due FROM translation_tasks WHERE kind='body'"
                ).fetchone()[0],
                9999,
            )

    def test_existing_database_gets_new_editorial_text_but_keeps_admin_review(self):
        with app.db() as con:
            con.execute("INSERT INTO texts VALUES('New notice', 'Eski çeviri')")
            con.execute(
                "INSERT INTO translation_memory VALUES('en','Reviewed','Onaylı',123)"
            )
            con.execute("""INSERT INTO translation_reviews VALUES
                        (1,'en','Reviewed','','Onaylı','','[]',123)""")
            tasks.sync_editorial(
                con, {"New notice": "Yeni duyuru", "Reviewed": "Başka"}
            )
            translations = dict(
                con.execute("SELECT original,translation FROM translation_memory")
            )
            self.assertEqual(translations["Reviewed"], "Onaylı")
            self.assertEqual(translations["New notice"], "Yeni duyuru")
            self.assertEqual(
                con.execute(
                    "SELECT translation FROM texts WHERE original='New notice'"
                ).fetchone()[0],
                "Yeni duyuru",
            )

    def test_legacy_empty_translation_bad_input_and_restart(self):
        bad, good = "First sample.", "Next sample."
        app.save("notes", [dict(id="x", kind="dev", title=bad, summary=good)])
        with app.db() as con:
            con.execute("INSERT INTO texts VALUES(?, '')", (bad,))

        def translate(text, *, guided):
            if text == bad:
                raise ValueError("Çeviri doğrulanamadı")
            return "Sonraki örnek."

        with patch.object(app, "translate", side_effect=translate) as model:
            for _ in range(3):
                app.initialize()
                with app.db() as con:
                    con.execute("UPDATE translation_tasks SET due=0")
                app.work.clear()
                app.translate_round()
            app.translate_round()
            self.assertEqual(model.call_count, 4)
            self.assertTrue(model.call_args.kwargs["guided"])
        result = app.app.test_client().get("/api/bulletin").json["items"][0]
        self.assertEqual(result["original_only"], [bad])
        self.assertEqual(result["tr"][good], "Sonraki örnek.")
        with app.db() as con:
            self.assertEqual(app.pending_count(con), 0)
            self.assertEqual(
                tuple(
                    con.execute(
                        "SELECT attempts,status FROM translation_tasks"
                    ).fetchone()
                ),
                (3, "failed"),
            )

    def test_model_outage_and_interrupted_last_attempt(self):
        key = (app.db, "official", "Metin", 0, "Metin", "en")
        commit = Mock()
        fail = Mock(side_effect=ConnectionRefusedError())
        for _ in range(4):
            self.assertEqual(
                tasks.run(*key, fail, commit, health=lambda: False), "offline"
            )
            with app.db() as con:
                self.assertEqual(
                    con.execute("SELECT attempts FROM translation_tasks").fetchone()[0],
                    0,
                )
                con.execute("UPDATE translation_tasks SET due=0")
        with app.db() as con:
            con.execute(
                "UPDATE translation_tasks SET attempts=3,status='working',due=9999999999"
            )
        app.initialize()
        self.assertEqual(
            tasks.run(*key, lambda attempt: f"Sonuç {attempt}", commit), "done"
        )
        self.assertEqual(commit.call_args.args[1], "Sonuç 3")
        with app.db() as con:
            self.assertIsNone(con.execute("SELECT 1 FROM translation_tasks").fetchone())

    def test_external_fields_recover_independently_and_body_keeps_advancing(self):
        with app.db() as con:
            community.store(
                con,
                "https://example.org/pg",
                "example.org",
                "en",
                "Database news",
                "Short summary",
                "A " * 310 + "End of article.",
                "",
                "feed",
                1,
                1,
            )
            con.execute("UPDATE press_revisions SET retry=9999999999, error='legacy'")

        def translate(text, language):
            if text.startswith(("Short", "A A")):
                raise ValueError("Doğrulanamadı")
            return "Veritabanı haberi" if text.startswith("Database") else "Son bölüm"

        for _ in range(3):
            with app.db() as con:
                con.execute("UPDATE translation_tasks SET due=0")
            while community.translate_one(app.db, translate):
                pass
        with app.db() as con:
            entry = con.execute(
                "SELECT title_tr,excerpt_tr FROM press_revisions"
            ).fetchone()
            self.assertEqual(tuple(entry), ("Veritabanı haberi", None))
            self.assertEqual(
                {r[0] for r in con.execute("SELECT status FROM translation_tasks")},
                {"failed"},
            )
            self.assertTrue(
                con.execute(
                    "SELECT 1 FROM press_parts WHERE translation='Son bölüm'"
                ).fetchone()
            )
        client = app.app.test_client()
        article = client.get("/api/dis-basin").json["items"][0]
        self.assertEqual(
            (article["original_only"], article["excerpt"]), (1, "Short summary")
        )
        self.assertIn(b"End of article", client.get("/arsiv/oku/-1").data)

    def test_weekly_retry_only_when_due_and_success_survives_restart(self):
        source = "News item for the weekly check."
        app.save("notes", [dict(kind="dev", title=source, id="weekly")])
        app.work.clear()
        ts = 1700000000
        with patch.object(
            app, "translate", side_effect=ValueError("Terim doğrulanamadı")
        ) as model:
            for delay in (0, *tasks.RETRY_DELAYS):
                ts += delay
                with patch("time.time", return_value=ts):
                    app.translate_round()
            due = ts + tasks.RECHECK
            with app.db() as con:
                row = con.execute(
                    "SELECT status,attempts,checked_at,due,detail FROM translation_tasks"
                ).fetchone()
                self.assertEqual(
                    tuple(row), ("failed", 3, ts, due, "Terim doğrulanamadı")
                )
            app.initialize()
            with patch("time.time", return_value=due - 1):
                app.translate_round()
            self.assertEqual(model.call_count, 3)
        with (
            patch("time.time", return_value=due),
            patch.object(app, "translate", return_value="Haftalık haber.") as model,
        ):
            app.translate_round()
            app.initialize()
            app.translate_round()
            model.assert_called_once_with(source, guided=True)
        with app.db() as con:
            self.assertFalse(con.execute("SELECT 1 FROM translation_tasks").fetchone())
            self.assertEqual(
                tuple(
                    con.execute(
                        "SELECT translation,saved_at FROM translation_memory WHERE original=?",
                        (source,),
                    ).fetchone()
                ),
                ("Haftalık haber.", due),
            )

    def test_existing_translations_reused_across_articles_and_revisions(self):
        def put(url, lang, title, summary):
            with app.db() as con:
                community.store(
                    con,
                    url,
                    "example.org",
                    lang,
                    title,
                    summary,
                    summary,
                    "",
                    "feed",
                    1,
                    1,
                )

        put("https://example.org/a", "fr", "Titre", "Résumé")
        with app.db() as con:
            # Mimic data written before the translation memory existed.
            con.execute(
                "UPDATE press_revisions SET title_tr='Başlık', excerpt_tr='Özet'"
            )
            con.execute("INSERT INTO texts VALUES('First announcement','İlk duyuru')")
            con.execute("DELETE FROM state WHERE key='translation_memory_imported'")
        app.initialize()
        put("https://example.org/a", "fr", "Titre", "Changement")
        put("https://example.org/b", "fr", "Titre", "Résumé")
        put("https://example.org/c", "en-US", "First announcement", "")
        put("https://example.org/d", "de", "Titre", "")
        model = Mock(
            side_effect=lambda source, lang: {
                ("Changement", "fr"): "Değişiklik",
                ("Titre", "de"): "Almanca başlık",
            }[(source, lang)]
        )
        while community.translate_one(app.db, model):
            pass
        self.assertCountEqual(
            [c.args for c in model.call_args_list],
            [("Changement", "fr"), ("Titre", "de")],
        )
        app.initialize()
        self.assertFalse(community.translate_one(app.db, model))
        with app.db() as con:
            rows = con.execute(
                "SELECT title_tr,excerpt_tr FROM press_revisions ORDER BY id"
            ).fetchall()
            self.assertEqual(
                [tuple(r) for r in rows],
                [
                    ("Başlık", "Özet"),
                    ("Başlık", "Değişiklik"),
                    ("Başlık", "Özet"),
                    ("İlk duyuru", None),
                    ("Almanca başlık", None),
                ],
            )

    def test_concurrent_identical_text_has_one_model_request(self):
        start = Barrier(2)
        model = Mock(return_value="Kalıcı çeviri")
        commit = Mock()

        def translate(ref):
            start.wait(timeout=3)
            return tasks.run(
                app.db, "press", ref, 0, "Shared text", "en", model, commit
            )

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(translate, (1, 2))), ["done", "done"])
        model.assert_called_once_with(1)
        self.assertEqual(commit.call_count, 2)

    def test_superseded_official_revision_retains_its_translation_job(self):
        app.save("notes", [dict(kind="dev", id="revised", title="Previous title")])
        app.save("notes", [dict(kind="dev", id="revised", title="Updated title")])
        app.initialize()
        app.work.clear()
        with patch.object(
            app,
            "translate",
            side_effect=lambda source, guided: {
                "Previous title": "Önceki başlık",
                "Updated title": "Yeni başlık",
            }[source],
        ) as model:
            app.translate_round()
            app.translate_round()
            self.assertEqual(model.call_count, 2)
        with app.db() as con:
            self.assertEqual(
                dict(con.execute("SELECT original,translation FROM texts")),
                {"Previous title": "Önceki başlık", "Updated title": "Yeni başlık"},
            )
