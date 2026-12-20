import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bs4 import BeautifulSoup

import app
import feeds


class SecurityTests(unittest.TestCase):
    info = {
        "url": feeds.PG + "/support/security/CVE-2024-4317/",
        "title": "Restrict visibility of statistics",
        "cve": "CVE-2024-4317",
        "bulletin": "",
        "score": 3.1,
        "component": "core server",
    }
    # Version Information from the PostgreSQL 2024-05-09 bulletin, in non-numeric order.
    html = """<div id="pgContentWrap"><h3>Restrict visibility of statistics</h3>
        <p>Existing installations remain vulnerable until they follow the instructions in the release notes.
        Within major versions 14-16, minor versions before PostgreSQL 16.3, 15.7, and 14.12 are affected.</p>
        <ol><li>Apply the fix in each database.</li></ol><h2>Version Information</h2><table><tbody>
        <tr><td>16</td><td>16.3</td><td>2024-05-09</td></tr>
        <tr><td>14</td><td>14.12</td><td>2024-05-09</td></tr>
        <tr><td>15</td><td>15.7</td><td>2024-05-09</td></tr></tbody></table></div>"""

    def read(self, html):
        with patch.object(
            feeds, "page", return_value=BeautifulSoup(html, "html.parser")
        ):
            return feeds.advisory(self.info)

    def test_version_pairs_and_operational_revision(self):
        row = self.read(self.html)
        self.assertEqual(
            {r["major"]: r["fixed"] for r in row["matrix"]},
            {"16": "16.3", "15": "15.7", "14": "14.12"},
        )
        self.assertEqual(row["date"], "2024-05-09")
        self.assertTrue(row["extra"])
        self.assertNotEqual(
            row["guidance_revision"],
            self.read(
                self.html.replace("each database", "each database including template0")
            )["guidance_revision"],
        )

    def test_unrecognized_table_does_not_replace_cached_advisory(self):
        with self.assertRaises(ValueError):
            self.read(self.html.replace("Version Information", ""))

    def test_eol_overrides_stale_supported_flag(self):
        with patch.object(
            feeds,
            "fetch",
            return_value=b'[{"major":"14","latestMinor":"25","supported":true,"eolDate":"2001-01-01","relDate":"2000-01-01"}]',
        ):
            self.assertEqual(
                feeds.versions()["14"],
                dict(
                    latest="14.25", supported=False, eol="2001-01-01", date="2000-01-01"
                ),
            )

    def test_model_must_preserve_patch_number_and_identifier(self):
        with patch.object(
            app,
            "model_text",
            side_effect=["18.2 düzeltildi.", "[[T0]] sürümünde [[T1]] düzeltildi."],
        ):
            self.assertEqual(
                app.translate("18.7 fixes pg_trgm."),
                "18.7 sürümünde pg_trgm düzeltildi.",
            )
        with patch.object(app, "model_text", return_value="18.2"):
            with self.assertRaises(ValueError):
                app.translate("Upgrade to 18.7")


class PersistenceTests(unittest.TestCase):
    def test_old_term_errors_requeued_without_losing_other_translations(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "DATA", Path(tmp)):
            app.initialize()
            with app.db() as con:
                con.executemany(
                    "INSERT INTO texts VALUES(?,?)",
                    [
                        ("Maintenance updates", "Yedekleme güncellemeleri"),
                        ("After maintenance updates", "Bakım güncellemelerinden sonra"),
                        ("Create a backup", "Bir yedek oluşturun"),
                    ],
                )
            app.initialize()
            app.initialize()
            with app.db() as con:
                self.assertEqual(
                    dict(con.execute("SELECT * FROM texts")),
                    {
                        "Maintenance updates": "",
                        "After maintenance updates": "Bakım güncellemelerinden sonra",
                        "Create a backup": "Bir yedek oluşturun",
                    },
                )

    def test_restarts_partial_outage_and_revision(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "DATA", Path(tmp)):
            app.initialize()
            item = feeds.record(
                "release",
                feeds.PG + "/about/news/example/",
                "PostgreSQL 18.7",
                date="2026-11-12",
                notes=[],
            )

            def view():
                return app.app.test_client().get("/api/bulletin").get_json()

            app.save("releases", [item])
            app.source_status("releases")
            first = view()["items"][0]["seq"]
            app.initialize()
            app.save("releases", [item])
            app.source_status("releases", "upstream timeout")
            self.assertEqual(view()["items"][0]["seq"], first)
            src = next(s for s in view()["sources"] if s["key"] == "releases")
            self.assertTrue(src["error"])
            self.assertIsNotNone(src["success"])
            app.save("releases", [dict(item, notes=["Changed update instruction."])])
            self.assertGreater(view()["items"][0]["seq"], first)
            self.assertEqual(len(view()["items"]), 1)
            app.source_status("releases")
            self.assertFalse(
                next(s for s in view()["sources"] if s["key"] == "releases")["error"]
            )


class TerminologyTests(unittest.TestCase):
    def test_sql_and_options_survive_retry_without_licensing_negated_actions(self):
        source = "Keep NOT NULL and -if-not-exists."
        bad = "NULL ve -if-not-exists korunsun."
        self.assertFalse(app.safe_instruction(source, bad))
        self.assertTrue(
            any("NOT NULL" in s for s in app.review_checks(source, bad, "en"))
        )
        with patch.object(
            app, "model_text", side_effect=[bad, "[[T0]] ve [[T1]] korunsun."]
        ) as model:
            self.assertEqual(
                app.translate(source), "NOT NULL ve -if-not-exists korunsun."
            )
            self.assertEqual(model.call_args.args[0], "Keep [[T0]] and [[T1]].")
        self.assertFalse(app.identifiers_preserved(source, "NOT NULL ve -if-exists"))
        self.assertFalse(
            app.safe_instruction(
                "Do not run this with -if-not-exists.", "-if-not-exists ile çalıştırın."
            )
        )
        self.assertFalse(
            app.safe_instruction("Use IF NOT EXISTS.", "IF EXISTS kullanın.")
        )

    def test_requirement_purpose_and_invented_precautions(self):
        self.assertTrue(
            app.safe_instruction(
                "Monitoring is not the same as analysis.", "İzleme analizden farklıdır."
            )
        )
        self.assertFalse(
            app.safe_instruction(
                "Do not restart with a different version.",
                "Farklı sürümle yeniden başlatın.",
            )
        )
        self.assertTrue(
            app.reasons_supported(
                "Use the option so LTO can optimize calls.",
                "LTO’nun çağrıları iyileştirebilmesi için bu seçeneği kullanın.",
            )
        )
        source = "To use the extension GDAL 3+ is required."
        self.assertTrue(
            app.reasons_supported(
                source, "Eklentiyi kullanmak için GDAL 3 veya üzeri gerekir."
            )
        )
        self.assertFalse(
            app.reasons_supported(source, "Veri kaybını önlemek için GDAL 3 gerekir.")
        )

    def test_sql_negation_is_preserved_as_syntax(self):
        samples = [
            (
                "BUG #17545: Incorrect selectivity for IS NOT DISTINCT FROM and NULLs",
                "IS NOT DISTINCT FROM ve NULL değerlerinde hatalı seçicilik",
            ),
            (
                "Incorrect selectivity estimates for NOT on nullable boolean columns",
                "NULL kabul eden boolean sütunlarında NOT işleci için yanlış seçicilik tahminleri",
            ),
            (
                "In pg_upgrade, check for inconsistent inherited not-null constraints",
                "pg_upgrade ile kalıtılmış NOT NULL kısıtları arasındaki tutarsızlıkları denetleyin.",
            ),
            (
                "Fix concurrent delete handling in MERGE ... WHEN NOT MATCHED BY SOURCE",
                "MERGE ... WHEN NOT MATCHED BY SOURCE koşulunda eşzamanlı silme düzeltildi.",
            ),
        ]
        for source, target in samples:
            with self.subTest(source=source):
                self.assertTrue(app.safe_instruction(source, target))
                self.assertFalse(
                    app.safe_instruction(source, target.replace("NOT ", ""))
                )
        self.assertFalse(
            app.safe_instruction(
                "Do not restart the server.", "Çalışmayan sunucuyu yeniden başlatın."
            )
        )
        self.assertFalse(
            app.safe_instruction(
                "Do not run this NOT IN query.", "Bu NOT IN sorgusunu çalıştırın."
            )
        )

    def test_maintenance_negatives_and_diagnostics(self):
        for source, target in [
            (
                "The documented limits were not enforced.",
                "Belgelerdeki sınırlar uygulanmadı.",
            ),
            ("The intended warning was not issued.", "Beklenen uyarı verilmemişti."),
            (
                "Report relations not in the subscription.",
                "Abonelikte olmayan ilişkileri raporlayın.",
            ),
            ("Avoid unnecessary work.", "Gereksiz işi önleyin."),
            (
                "Use rename() not link() to rename files.",
                "Dosyaları yeniden adlandırmak için link() yerine rename() kullanın.",
            ),
            (
                "This fix avoids a “could not copy node” error.",
                "Bu düzeltme “could not copy node” hatasını önler.",
            ),
            (
                "Version 17.1 is affected. Version 18.1 is unaffected.",
                "17.1 sürümü etkilenir. 18.1 sürümü etkilenmez.",
            ),
            (
                "The reader might never resume.",
                "Okuyucu hiçbir zaman devam etmeyebilir.",
            ),
            ("The key is NOT ENFORCED.", "Anahtar NOT ENFORCED durumundadır."),
        ]:
            with self.subTest(source=source):
                self.assertTrue(app.safe_instruction(source, target))
        self.assertEqual(
            app.translate("PostgreSQL 17 is unaffected."),
            "PostgreSQL 17 bu sorundan etkilenmez.",
        )
        self.assertFalse(
            app.safe_instruction(
                "PostgreSQL 17 is unaffected.", "PostgreSQL 17 etkilenmeyebilir."
            )
        )

    def test_product_names_version_direction_and_localized_threshold(self):
        cases = [
            ("30 000 rows", "30.000 satır", True),
            ("post-1970 Europe/Kyiv", "1970 sonrası Europe/Kyiv", True),
            ("post-1970 Europe/Kyiv", "1971 sonrası Europe/Kyiv", False),
            ("post-1970 Europe/Kyiv", "1970 sonrası Avrupa/Kiev", False),
            ("PostgeSQL 19", "PostgreSQL 19", True),
            ("PostgeSQL 19", "PostgreSQL 18", False),
            ("log_checkpoints = on", "log_checkpoints = off", False),
            ("200\u202f000 tables", "200000 tablo", True),
            ("100000x faster", "100.000 kat daha hızlı", True),
            ("112.7x faster", "112.7 kat daha hızlı", True),
            ("496k clones", "496.000 klon", True),
            ("496k clones", "496 klon", False),
            ("30 000 rows", "30.001 satır", False),
            ("30 000 rows", "satır", False),
            ("30 000 rows", "30.000 ve 30.000 satır", False),
            ("Postgres 17.4, 30000 rows", "Postgres 17.5, 30.000 satır", False),
            ("CVE-2026-12345", "CVE-2026-12346", False),
            ("Install FDWs", "FDW’leri kurun", True),
            ("Install FDWs", "Kurun", False),
            (
                "Postgres 17 uses 14,653 labels.",
                "PostgreSQL 17, 14.653 etiket kullanır.",
                True,
            ),
            (
                "Postgres 17 uses 14,653 labels.",
                "PostgreSQL 18, 14.653 etiket kullanır.",
                False,
            ),
            (
                "Postgres 17 uses 14,653 labels.",
                "PostgreSQL 17, 14.635 etiket kullanır.",
                False,
            ),
            (
                "Upgrade PostgreSQL from 17.1 to 17.2.",
                "PostgreSQL 17.2 sürümünden 17.1 sürümüne yükseltin.",
                False,
            ),
            ("Postgres and SQL Server", "SQL Server ve PostgreSQL", True),
            ("Postgres and SQL Server", "SQL sunucusu ve PostgreSQL", False),
            ("PostgreSQL 19 adds pg_trgm.", "PostgreSQL 19 yenilik sunar.", False),
        ]
        for original, translation, ok in cases:
            with self.subTest(original=original, translation=translation):
                self.assertEqual(
                    app.identifiers_preserved(original, translation)
                    and app.versions_preserved(original, translation),
                    ok,
                )
        self.assertEqual(app.glossary_for("Run SET TRANSACTION ISOLATION LEVEL."), [])
        self.assertEqual(app.glossary_for("See docs/reviews/patches/check.md"), [])
        self.assertTrue(app.glossary_for("Install these patches."))
        self.assertTrue(app.glossary_for("Check the isolation level."))

    def test_function_names_and_set_operators_are_not_instructions(self):
        self.assertTrue(app.reasons_supported("check() ran.", "check() denemek için çalıştı."))
        self.assertFalse(app.reasons_supported("Check it.", "Denemek için kontrol edin."))
        self.assertTrue(app.safe_instruction("Merge AND-NOT results.", "AND-NOT sonuçlarını birleştirin."))
        self.assertFalse(app.safe_instruction("Merge AND-NOT results.", "AND sonuçlarını birleştirin."))
        self.assertFalse(app.safe_instruction("Do not restart AND-NOT.", "AND-NOT işlemini yeniden başlatın."))
        source = "Use ORDER BY <=> ... LIMIT. Then check."
        for boundary in (app.SENTENCE_BREAK, app.community.PRESS_SENTENCE_END):
            self.assertEqual(boundary.split(source), ["Use ORDER BY <=> ... LIMIT.", "Then check."])

    def test_parallel_build_is_not_a_cooling_fan(self):
        terms = app.glossary_for("Let it fan out.")
        self.assertFalse(app.terms_preserved(terms, "Fanını çalıştırın."))
        self.assertTrue(app.terms_preserved(terms, "İşi paralel olarak yürütün."))

    def test_negative_phrases_do_not_override_prohibited_actions(self):
        self.assertTrue(app.reasons_supported(
            "set of PostgreSQL functions to manage blocks in memory",
            "Bellekteki blokları yönetmek için PostgreSQL işlevleri",
        ))
        self.assertFalse(app.reasons_supported(
            "Set the limit.", "Veri kaybını önlemek için sınırı ayarlayın."
        ))
        self.assertEqual(
            app.normalize_terms("Use superuser privileges.", "Sistem yöneticisi (superuser) yetkisi kullanın."),
            "Süper kullanıcı yetkisi kullanın.",
        )
        self.assertTrue(app.safe_instruction("You do not need it.", "Buna gerek yok."))
        self.assertTrue(app.safe_instruction(
            "It does not necessarily scale.", "Ölçeklenmeyebilir."
        ))
        self.assertFalse(app.safe_instruction(
            "You do not need it. Do not restart.", "Buna gerek yok. Yeniden başlatın."
        ))
        self.assertFalse(app.safe_instruction("Use NULLS NOT DISTINCT.", "NULLS DISTINCT kullanın."))
        self.assertTrue(app.reasons_supported(
            "Use SQL to determine the version.", "Sürümü belirlemek için SQL kullanın."
        ))
        self.assertFalse(app.reasons_supported(
            "Use SQL to determine the version.", "Güvenlik amacıyla SQL kullanın."
        ))

    def test_retry_must_keep_every_literal_once(self):
        with patch.object(app, "model_text", return_value="[[T0], [[T1] sürümünü destekler."):
            self.assertEqual(
                app.masked_translation("Citus 14 supports Postgres 18."),
                "Citus 14, Postgres 18 sürümünü destekler.",
            )
        with patch.object(app, "model_text", return_value="[[T0]] ve [[T1]]") as model:
            self.assertEqual(app.masked_translation("Citus 14.0 and Postgres 18"), "Citus 14.0 ve Postgres 18")
            self.assertEqual(model.call_args.args[0], "[[T0]] and [[T1]]")
        with patch.object(app, "model_text", return_value="[[T0]'da arayın."):
            self.assertEqual(app.masked_translation("Search in value_b."), "value_b'da arayın.")
        for raw in ("[[T0]] kaydı", "[[T0]] [[T0]] [[T1]]", "[[T0]] [[T1]] [[T22]]",
                    "[[T0] [[T1] [[T2]", "[[T0] [[T0]", "[[T0] [[T1]extra"):
            with (
                patch.object(app, "model_text", return_value=raw),
                self.assertRaises(ValueError),
            ):
                app.masked_translation("PostgreSQL 17.1 WAL")
        with patch.object(app, "model_text", return_value="[[ T0 ]] [[T 1]]"):
            self.assertEqual(
                app.masked_translation("PostgreSQL 17.1 WAL"), "PostgreSQL 17.1 WAL"
            )

    def test_descriptive_security_terms_cannot_justify_a_command(self):
        self.assertTrue(app.reasons_supported(
            "New capabilities for identity and network security.",
            "Kimlik ve ağ güvenliği için yeni özellikler.",
        ))
        self.assertTrue(app.reasons_supported(
            "Given the security relevance of this release, we made an exception.",
            "Bu sürümün güvenlik açısından önemi nedeniyle istisna yaptık.",
        ))
        self.assertFalse(app.reasons_supported(
            "Given the security relevance of this release, we made an exception.",
            "Bu sürümün güvenlik açısından önemine rağmen istisna yaptık.",
        ))
        self.assertFalse(app.reasons_supported(
            "Install the network security update.", "Ağ güvenliği için güncellemeyi kurun."
        ))
        self.assertFalse(app.reasons_supported(
            "New features for network security. Restart the service.",
            "Yeni ağ güvenliği özellikleri. Ağ güvenliği için hizmeti yeniden başlatın.",
        ))
        self.assertFalse(app.reasons_supported(
            "Install this security-relevant fix.", "Güvenlik açısından yamayı kurun."
        ))

    def test_security_measure_prefix_follows_the_source(self):
        source = "Take a full backup before applying the maintenance update."
        action = "Bakım güncellemesini uygulama öncesinde tam bir yedek alın."
        for prefix in (
            "Güvenlik önlemleri olarak",
            "Güvenlik tedbirleri olarak",
            "Bir güvenlik önlemi olarak",
        ):
            raw = f"{prefix}, {action[0].lower()}{action[1:]}"
            with (
                self.subTest(prefix=prefix),
                patch.object(app, "model_text", return_value=raw),
            ):
                self.assertFalse(app.reasons_supported(source, raw))
                self.assertEqual(app.translate(source), action)
                explicit = "As a security measure, " + source.lower()
                self.assertEqual(app.translate(explicit), raw)

    def test_known_mistranslation_preserves_suffixes_and_distinct_backup_updates(self):
        with patch.object(
            app,
            "model_text",
            return_value="Yedekleme güncellemesinden sonra ana sunucuda çalışır.",
        ) as model:
            self.assertEqual(
                app.translate(
                    "It runs on the primary server after the maintenance update."
                ),
                "Bakım güncellemesinden sonra birincil sunucuda çalışır.",
            )
            model.assert_called_once()
        other = "Yedekleme güncellemesi ana sunucuda çalışır."
        with patch.object(app, "model_text", return_value=other):
            self.assertEqual(
                app.translate("The backup update runs on the main server."), other
            )

    def test_glossary_retry_keeps_real_backup_and_inflected_terms(self):
        source = "The primary server needs a backup before maintenance updates."
        good = (
            "Birincil sunucunun bakım güncellemelerinden önce bir yedeğe ihtiyacı var."
        )
        with patch.object(
            app,
            "model_text",
            side_effect=[
                "Birincil sunucunun yedekleme güncellemelerinden önce bir yedeğe ihtiyacı var.",
                good,
            ],
        ) as model:
            self.assertEqual(app.translate(source), good)
            model.assert_called_with(source, explicit_terms=True)
        with (
            patch.object(app, "model_text", return_value="Yedekleme güncellemesi"),
            self.assertRaisesRegex(ValueError, "sözlük"),
        ):
            app.translate(source)

    def test_maintenance_correction_also_preserves_wal_and_version_on_retry(self):
        with patch.object(
            app,
            "model_text",
            side_effect=[
                "Yedekleme güncellemesi gerekli.",
                "Bakım güncellemesi [[T0]] sürümünde [[T1]] kayıtlarını etkiler.",
            ],
        ):
            self.assertEqual(
                app.translate("The maintenance update in 18.7 affects WAL records."),
                "Bakım güncellemesi 18.7 sürümünde WAL kayıtlarını etkiler.",
            )


class RationaleTests(unittest.TestCase):
    instruction = "Take a full backup before applying the maintenance update."
    action = "Bakım güncellemesini uygulamadan önce tam yedek alın."
    extra = "Güvenlik amaçlı, bakım güncellemesini uygulamadan önce tam yedek alın."

    def test_detached_motive_removed_only_when_unsupported(self):
        with patch.object(app, "model_text", return_value=self.extra):
            self.assertEqual(app.translate(self.instruction), self.action)
            self.assertEqual(
                app.translate(
                    "For security reasons, take a full backup before applying the maintenance update."
                ),
                self.extra,
            )
        with patch.object(
            app, "model_text", return_value="Güvenlik amaçlı, pg_upgrade çalıştırın."
        ):
            self.assertEqual(app.translate("Run pg_upgrade."), "pg_upgrade çalıştırın.")

    def test_security_update_and_another_reason_do_not_authorize_a_security_motive(
        self,
    ):
        en = "Apply the security update to improve performance."
        bad = "Güvenlik güncellemesini güvenlik gerekçesiyle uygulayın."
        good = "Performansı iyileştirmek için güvenlik güncellemesini uygulayın."
        with patch.object(app, "model_text", side_effect=[bad, good]):
            self.assertEqual(app.translate(en), good)
        with (
            patch.object(app, "model_text", return_value=bad),
            self.assertRaisesRegex(ValueError, "gerekçe"),
        ):
            app.translate(en)
        self.assertFalse(
            app.reasons_supported(
                en, "Veri kaybını önlemek için güvenlik güncellemesini uygulayın."
            )
        )
        self.assertFalse(
            app.reasons_supported(
                "Restart the service. For security reasons, stop the backup.",
                "Güvenlik nedeniyle hizmeti yeniden başlatın. Yedeklemeyi durdurun.",
            )
        )

    def test_retry_without_glossary_preserves_true_reason(self):
        en = "For security reasons, restart the service."
        good = "Güvenlik nedeniyle hizmeti yeniden başlatın."
        with patch.object(
            app, "model_text", side_effect=["Hizmeti yeniden başlatın.", good]
        ):
            self.assertEqual(app.translate(en), good)
        with (
            patch.object(
                app,
                "model_text",
                return_value="Veri kaybını önlemek için hizmeti yeniden başlatın.",
            ),
            self.assertRaises(ValueError),
        ):
            app.translate("Restart the service.")

    def test_upgrade_requeues_existing_unsupported_motive(self):
        explained = "For security reasons, take a full backup before applying the maintenance update."
        with tempfile.TemporaryDirectory() as tmp, patch.object(app, "DATA", Path(tmp)):
            app.initialize()
            with app.db() as con:
                con.executemany(
                    "INSERT INTO texts VALUES(?,?)",
                    [
                        (self.instruction, self.extra),
                        (explained, self.extra),
                    ],
                )
            app.initialize()
            with app.db() as con:
                self.assertEqual(
                    dict(con.execute("SELECT * FROM texts")),
                    {
                        self.instruction: "",
                        explained: self.extra,
                    },
                )

    def test_extra_explanatory_sentence_and_negated_reason(self):
        self.assertFalse(
            app.reasons_supported(
                "Take a full backup.", "Tam yedek alın. Bu işlem verilerinizi korur."
            )
        )
        self.assertTrue(
            app.reasons_supported(
                "To avoid data loss, take a full backup.",
                "Veri kaybını önlemek için tam yedek alın.",
            )
        )
        self.assertFalse(
            app.reasons_supported(
                "Restart for compatibility, not for security reasons.",
                "Güvenlik nedeniyle yeniden başlatın.",
            )
        )


if __name__ == "__main__":
    unittest.main()
