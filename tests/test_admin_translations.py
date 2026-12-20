import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import Flask
from werkzeug.security import generate_password_hash

import admin
import app
import community


class AdminTranslations(unittest.TestCase):
    def test_authenticated_translation_memory_search(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "DATA", Path(tmp)):
            app.initialize()
            config = app.DATA / "admin.json"
            auth = {"secret": "test", "password": generate_password_hash("test")}
            config.write_text(json.dumps(auth))
            web = Flask("translations")
            web.config["PREFERRED_URL_SCHEME"] = "https"
            with patch.dict(os.environ, GUNDEM_ADMIN=str(config)):
                admin.register(web, app.DATA, "", app.db, app.pending_count)
            client = web.test_client()
            route = "/api/admin/ceviriler"
            self.assertEqual(client.get(route).status_code, 401)
            token = client.get("/api/admin/session").json["csrf"]
            login = client.post(
                "/api/admin/login",
                json={"password": "test"},
                headers={"X-CSRF-Token": token},
            )
            self.assertEqual(login.status_code, 200)
            with app.db() as con:
                community.store(
                    con,
                    "https://example.org/a",
                    "example.org",
                    "fr",
                    "Titre",
                    "Résumé",
                    "Contenu",
                    "",
                    "feed",
                    1,
                    1,
                )
            pairs = {"Titre": "Başlık", "Résumé": "Özet", "Contenu": "İçerik"}
            with app.db() as con:
                con.execute(
                    "INSERT INTO translation_tasks VALUES('official','Old revision',0,0,'queued',0,'',NULL)"
                )
            status = client.get("/api/admin/status").json
            self.assertEqual(status["pending"], 1)
            self.assertEqual(
                status["press_pending"], {"titles": 1, "excerpts": 1, "parts": 1}
            )
            self.assertEqual(status["total_pending"], 4)
            with app.db() as con:
                con.executemany(
                    "INSERT INTO translation_tasks VALUES('official',?,0,3,'failed',?,'Hata',1)",
                    [("Ready", 0), ("Later", 9999999999)],
                )
            status = client.get("/api/admin/status").json
            self.assertEqual(status["original_only"], 2)
            self.assertEqual(status["retry_ready"], 1)
            while community.translate_one(app.db, lambda text, lang: pairs[text]):
                pass
            self.assertEqual(client.get("/api/admin/status").json["total_pending"], 1)
            first = client.get(route).json
            second = client.get(route + "?page=2").json
            self.assertGreater(first["pages"], 1)
            self.assertNotIn(first["items"][0], second["items"])
            french = {
                r["original"]: r["translation"]
                for r in first["items"]
                if r["language"] == "fr"
            }
            self.assertEqual(french, pairs)
            match = client.get(route, query_string={"q": "ICERIK"}).json
            self.assertIn("Contenu", [r["original"] for r in match["items"]])
            source, tr = next(iter(app.EDITORIAL.items()))
            official = client.get(route, query_string={"q": source[:180]}).json
            self.assertIn(tr, [r["translation"] for r in official["items"]])
            self.assertEqual(client.get(route + "?q=" + "x" * 181).status_code, 400)
