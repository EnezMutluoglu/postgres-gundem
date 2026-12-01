import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import app
import feeds
import news_search


class BulletinDateTests(unittest.TestCase):
    def test_source_dates(self):
        cases = (
            (None, ""),
            ("None", ""),
            ("2026-11-31", ""),
            ("2026-12-01 12:30:00", "2026-12-01"),
        )
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(
                    feeds.record("dev", "url", "Title", date=raw)["date"], expected
                )

    def test_stored_undated_proposal_does_not_block_bulletin_or_translations(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.object(app, "DATA", Path(folder)),
        ):
            app.initialize()
            # This spelling was already stored by v1.2.0 on the production panel.
            proposal = dict(
                kind="dev", id="proposal", title="Older proposal", date="None"
            )
            dated = dict(kind="dev", id="new", title="New proposal", date="2026-12-01")
            app.save("commitfest", [proposal, dated])
            app.initialize()
            app.work.clear()
            with patch.object(app, "translate", return_value="Öneri") as translate:
                app.translate_round()
            self.assertEqual(
                [c.args[0] for c in translate.call_args_list],
                ["New proposal", "Older proposal"],
            )
            items = {
                i["id"]: i
                for i in app.app.test_client().get("/api/bulletin").json["items"]
            }
            self.assertEqual(items["proposal"]["date"], "")
            self.assertEqual(items["proposal"]["tr"]["Older proposal"], "Öneri")
            with app.db() as con:
                row = con.execute(
                    "SELECT rowid, data, observed FROM item_history WHERE id='proposal'"
                ).fetchone()
                self.assertEqual(json.loads(row["data"])["date"], "None")
                self.assertEqual(
                    news_search.document(con, row["rowid"], {})["date"],
                    row["observed"][:10],
                )
