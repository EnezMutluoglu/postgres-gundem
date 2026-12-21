import json
import unittest
from unittest.mock import patch

import service_feeds as feeds


class ServiceFeedTests(unittest.TestCase):
    def setUp(self):
        self.match = {
            "vulnerable": True,
            "criteria": "cpe:2.3:a:etcd:etcd:*:*:*:*:*:*:*:*",
            "versionStartIncluding": "3.5.0",
            "versionEndExcluding": "3.5.28",
        }
        self.node = {"operator": "OR", "cpeMatch": [self.match]}
        self.metric = {"baseScore": 7, "vectorString": "CVSS:4.0/AV:N/AC:L/PR:L/UI:N"}
        self.cve = {
            "id": "CVE-2026-1234",
            "published": "2026-07-14T00:00:00.000",
            "vulnStatus": "Analyzed",
            "descriptions": [
                {"lang": "en", "value": "An authentication issue in etcd."}
            ],
            "metrics": {
                "cvssMetricV40": [{"type": "Primary", "cvssData": self.metric}]
            },
            "configurations": [{"nodes": [self.node]}],
        }

    def test_gitlab_ce_cpe_requires_community_and_rejects_conflicting_edition(self):
        self.match["criteria"] = "cpe:2.3:a:gitlab:gitlab:*:*:*:*:community:*:*:*"
        self.cve["descriptions"][0]["value"] = "An issue in GitLab."
        self.assertEqual(
            feeds.advisory("GitLab CE", self.cve)["matrix"][0]["fixed"], ""
        )
        for edition in ("enterprise", "*"):
            with patch.dict(
                self.match,
                criteria=self.match["criteria"].replace("community", edition),
            ):
                self.assertIsNone(feeds.advisory("GitLab CE", self.cve))
        for wording in (
            "GitLab EE",
            "GitLab Enterprise Edition",
            "GitLab EE. GitLab CE is not affected.",
        ):
            self.cve["descriptions"][0]["value"] = "An issue in " + wording
            self.assertIsNone(feeds.advisory("GitLab CE", self.cve))

    @patch("service_feeds.distro_io.small")
    def test_gitlab_ce_cna_before_cpe_enrichment_and_separate_branch_fixes(self, read):
        url = "https://docs.gitlab.com/releases/patches/patch-release-gitlab-19-5-6-released/"
        product = {
            "vendor": "GitLab",
            "product": "GitLab",
            "defaultStatus": "unaffected",
            "versions": [
                {"version": start, "lessThan": end, "status": "affected"}
                for start, end in [
                    ("9.3", "19.3.9"),
                    ("19.4", "19.4.8"),
                    ("19.5", "19.5.6"),
                ]
            ],
        }
        self.cve.update(
            id="CVE-2026-18241",
            configurations=[],
            sourceIdentifier="cve@gitlab.com",
            affected=[{"source": "cve@gitlab.com", "affectedData": [product]}],
            references=[
                {"url": url.replace("gitlab.com", "gitlab.com.example")},
                {"url": url},
            ],
            descriptions=[{"lang": "en", "value": "An issue in GitLab CE/EE."}],
        )
        read.return_value = json.dumps(
            {
                "format": "NVD_CVE",
                "version": "2.0",
                "startIndex": 0,
                "totalResults": 1,
                "vulnerabilities": [{"cve": self.cve}],
            }
        )
        (notice,) = feeds.collect("GitLab CE")
        read.assert_called_once_with(feeds.API + "gitlab&resultsPerPage=500")
        self.assertEqual(notice["fix_url"], url)
        self.assertEqual(
            [r["fixed"] for r in notice["matrix"]], ["19.3.9", "19.4.8", "19.5.6"]
        )
        read.side_effect = [TimeoutError(), read.return_value]
        with patch("service_feeds.time.sleep") as sleep:
            self.assertEqual(feeds.collect("GitLab CE"), [notice])
            sleep.assert_called_once_with(6)
        self.cve["descriptions"][0]["value"] = "An issue in GitLab."
        self.assertIsNone(feeds.advisory("GitLab CE", self.cve))
        self.match["criteria"] = "cpe:2.3:a:gitlab:gitlab:*:*:*:*:community:*:*:*"
        self.cve["configurations"] = [{"nodes": [self.node]}]
        for product_name in ("GitLab Runner", "GitLab EE", "GitLab Shell"):
            product["product"] = product_name
            self.assertIsNone(feeds.advisory("GitLab CE", self.cve))

    def test_numeric_bounds_and_independent_fix_evidence(self):
        row = feeds.advisory("etcd", self.cve)
        self.assertEqual((row["pr"], row["score"], row["date"]), ("L", 7, "2026-07-14"))
        self.assertEqual(row["matrix"][0]["affected"], "≥ 3.5.0 ve < 3.5.28")
        self.assertEqual(row["matrix"][0]["fixed"], "")
        self.cve["descriptions"][0]["value"] += (
            " Versions 3.4.42, 3.5.28, and 3.6.9 contain a patch."
        )
        self.assertEqual(
            feeds.advisory("etcd", self.cve)["matrix"][0]["fixed"], "3.5.28"
        )
        self.match.pop("versionEndExcluding")
        self.match.update(versionEndIncluding="3.5.28")
        self.assertEqual(feeds.advisory("etcd", self.cve)["matrix"][0]["fixed"], "")

    def test_excludes_low_invalid_disputed_and_ambiguous_entries(self):
        for override in [
            {"vulnStatus": "Rejected"},
            {"vulnStatus": "Withdrawn"},
            {"cveTags": [{"tags": ["disputed"]}]},
            {"metrics": {}},
            {"configurations": [{"operator": "AND", "nodes": [self.node]}]},
        ]:
            self.assertIsNone(feeds.advisory("etcd", self.cve | override))
        for match in [
            {"vulnerable": False},
            {"criteria": "cpe:2.3:a:other:etcd:*:*:*:*:*:*:*:*"},
            {"criteria": "cpe:2.3:a:etcd:etcd_proxy:*:*:*:*:*:*:*:*"},
            {"versionStartIncluding": "not-a-version"},
            {"versionStartIncluding": "3.6.1"},
            {"versionEndIncluding": "3.5.28"},
        ]:
            with patch.dict(self.match, match):
                self.assertIsNone(feeds.advisory("etcd", self.cve))
        for score in (6.9, 11):
            self.metric["baseScore"] = score
            self.assertIsNone(feeds.advisory("etcd", self.cve))

    def test_reviewed_vendor_fixes_respect_product_revision_and_withdrawal(self):
        self.match.update(criteria="cpe:2.3:a:haproxy:haproxy:*:*:*:*:*:*:*:*")
        self.match.pop("versionStartIncluding")
        self.match["versionEndExcluding"] = "2.8.2"
        self.cve.update(id="CVE-2023-45539", lastModified="2026-06-17T06:28:48.303")
        notice = feeds.advisory("HAProxy", self.cve)
        fixes = {r["versionStartIncluding"]: r["fixed"] for r in notice["matrix"]}
        self.assertEqual(fixes["2.4.0"], "2.4.24")
        self.assertEqual(fixes["2.5.0"], "")
        self.assertTrue(notice["fix_url"].startswith("https://www.haproxy.com/"))
        self.assertIsNone(feeds.advisory("etcd", self.cve))
        self.cve["lastModified"] = "2026-12-01T00:00:00.000"
        self.assertNotIn("fix_url", feeds.advisory("HAProxy", self.cve))
        self.cve["vulnStatus"] = "Rejected"
        self.assertIsNone(feeds.advisory("HAProxy", self.cve))

    def test_etcd_verified_fix_requires_matching_boundary(self):
        self.cve["id"] = "CVE-2018-16886"
        self.assertNotIn("fix_url", feeds.advisory("etcd", self.cve))
        self.match.update(versionStartIncluding="3.3.0", versionEndExcluding="3.3.11")
        self.assertEqual(
            feeds.advisory("etcd", self.cve)["matrix"][0]["fixed"], "3.3.11"
        )

    def test_reviewed_branches_preserve_introduction_and_unpatched_series(self):
        self.match.update(criteria="cpe:2.3:a:haproxy:haproxy:*:*:*:*:*:*:*:*")
        self.cve.update(id="CVE-2023-25950", lastModified="2026-06-17T05:42:20.617")
        rows = feeds.advisory("HAProxy", self.cve)["matrix"]
        self.assertEqual(rows[0]["versionStartIncluding"], "2.6.1")
        self.assertEqual([r["fixed"] for r in rows], ["2.6.8", "2.7.1"])
        self.cve.update(id="CVE-2026-55203", lastModified="2026-10-26T00:10:00.150")
        rows = feeds.advisory("HAProxy", self.cve)["matrix"]
        self.assertEqual(rows[-2]["versionEndExcluding"], "3.3.11")
        self.assertEqual(rows[-1]["fixed"], "3.4.1")
        self.assertTrue(all(r.get("unsupported") for r in rows if not r["fixed"]))

    def test_etcd_reviewed_advisory_explains_wider_range_until_nvd_changes(self):
        self.cve.update(id="CVE-2018-1098", lastModified="2026-06-17T01:50:28.537")
        self.match.pop("versionStartIncluding")
        self.match.pop("versionEndExcluding")
        self.match["versionEndIncluding"] = "3.3.1"
        notice = feeds.advisory("etcd", self.cve)
        self.assertEqual(notice["matrix"][0]["fixed"], "3.4.0")
        self.assertIn("3.3.1", notice["fix_note"])
        self.cve["lastModified"] = "updated"
        self.assertEqual(feeds.advisory("etcd", self.cve)["matrix"][0]["fixed"], "")

    def test_unenriched_advisory_needs_a_verified_cna_product_and_version(self):
        product = {
            "vendor": "n/a",
            "product": "PgBouncer",
            "defaultStatus": "unaffected",
            "versions": [{"status": "affected", "version": "0", "lessThan": "1.26.2"}],
        }
        self.cve.update(
            configurations=[],
            sourceIdentifier=feeds.PGBOUNCER_CNA,
            affected=[{"source": feeds.PGBOUNCER_CNA, "affectedData": [product]}],
        )
        row = feeds.advisory("PgBouncer", self.cve)
        self.assertEqual(row["matrix"][0]["fixed"], "1.26.2")
        self.assertIsNone(feeds.advisory("etcd", self.cve))
        self.cve["sourceIdentifier"] = self.cve["affected"][0]["source"] = "unknown"
        self.assertIsNone(feeds.advisory("PgBouncer", self.cve))
        product.update(
            vendor="etcd-io",
            product="etcd",
            versions=[{"status": "affected", "version": ">= 3.7.0-alpha.0, < 3.7.1"}],
        )
        self.assertEqual(
            feeds.advisory("etcd", self.cve)["matrix"][0]["affected"],
            "≥ 3.7.0 ve < 3.7.1",
        )
        self.match.pop("versionStartIncluding")
        self.match["versionEndExcluding"] = "3.7.1"
        self.cve["configurations"] = [{"nodes": [self.node]}]
        row = feeds.advisory("etcd", self.cve)
        self.assertEqual(row["matrix"][0]["versionStartIncluding"], "3.7.0")

    @patch("service_feeds.distro_io.small")
    def test_pgbouncer_uses_explicit_fixes_and_survives_changelog_outage(self, read):
        self.match.pop("versionStartIncluding")
        self.match.pop("versionEndExcluding")
        self.match.update(
            criteria="cpe:2.3:a:pgbouncer:pgbouncer:*:*:*:*:*:*:*:*",
            versionEndIncluding="1.25.2",
        )
        page = json.dumps(
            {
                "format": "NVD_CVE",
                "version": "2.0",
                "totalResults": 2,
                "startIndex": 0,
                "vulnerabilities": [
                    {"cve": self.cve | {"id": "CVE-2026-19888"}},
                    {"cve": self.cve | {"id": "CVE-2026-6668"}},
                ],
            }
        ).encode()
        read.side_effect = [
            page,
            b"""
            <p><strong>2026-09-23 - PgBouncer 1.26.0 - Title</strong></p>
            <ul><li>Security<ul>
              <li>Fix CVE-2026-19888: This bug has existed since SCRAM support was added in PgBouncer 1.11.0.</li>
              <li>Fix CVE-2026-6668: Details.</li>
            </ul></li></ul>
            <p><strong>2026-10-14 - PgBouncer 1.26.1 - Title</strong></p>
            <ul><li>Fix CVE-2026-107348: See also CVE-2026-6668.</li></ul>
        """,
        ]
        first, second = feeds.collect("PgBouncer")
        self.assertEqual(first["fix_url"], feeds.PGBOUNCER_LOG)
        self.assertEqual(first["matrix"][0]["affected"], "≥ 1.11.0 ve ≤ 1.25.2")
        self.assertEqual(second["matrix"][0]["fixed"], "1.26.0")
        read.side_effect = [page, OSError()]
        with self.assertLogs(level="WARNING"):
            first, second = feeds.collect("PgBouncer")
        self.assertNotIn("fix_url", first)
        self.assertEqual(second["matrix"][0]["fixed"], "")

    @patch("service_feeds.distro_io.small")
    def test_older_pgbouncer_security_references_are_release_scoped(self, read):
        read.return_value = b"""
            <p><strong>2021-11-11 - PgBouncer 1.16.1 - Title</strong></p>
            <p>This is a minor release with a security fix.</p>
            <ul><li>Fix SSL handling. (CVE-2021-3935)</li></ul>
            <p><strong>2015-09-03 - PgBouncer 1.6.1 - Title</strong></p>
            <ul><li>[SECURITY] Correct auth_user. <a>CVE-2015-6817</a></li></ul>
        """
        rows = {
            "CVE-2021-3935": {"matrix": [{"versionEndExcluding": "1.16.1"}]},
            "CVE-2015-6817": {"matrix": [{"version": "1.6"}]},
        }
        feeds.pgbouncer_fixes(rows)
        self.assertEqual(rows["CVE-2021-3935"]["matrix"][0]["fixed"], "1.16.1")
        self.assertEqual(rows["CVE-2015-6817"]["matrix"][0]["fixed"], "1.6.1")

    @patch("service_feeds.time.sleep")
    @patch("service_feeds.distro_io.small")
    def test_complete_pagination_and_bad_response(self, read, sleep):
        page = {
            "format": "NVD_CVE",
            "version": "2.0",
            "totalResults": 2,
            "startIndex": 0,
            "vulnerabilities": [{"cve": self.cve}],
        }
        read.side_effect = [json.dumps(page), json.dumps(page | {"startIndex": 1})]
        self.assertEqual(len(feeds.collect("etcd")), 1)
        read.assert_called_with(feeds.API + "etcd&startIndex=1")
        sleep.assert_called_once_with(6)
        read.side_effect = [json.dumps(page | {"vulnerabilities": []})]
        with self.assertRaises(ValueError):
            feeds.collect("etcd")
        with self.assertRaises(ValueError):
            feeds.collect("etcd&startIndex=10")
