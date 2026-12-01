import json
import unittest
from unittest.mock import patch

import catalog_feeds as feeds


class FeedTrustTests(unittest.TestCase):
    def setUp(self):
        self.project = {"key": "project:part"}
        self.url = "https://api.github.com/repos/Org/package/releases/latest"
        self.meta_url = feeds.API + "/dist/distribution.json"
        self.owner_url = feeds.API + "/extension/part.json"
        self.meta = {
            "name": "distribution",
            "version": "24",
            "release_status": "stable",
            "resources": {"repository": {"web": "https://github.com/org/package.git"}},
            "provides": {"part": {"version": "4.0"}},
        }
        self.owner = {"extension": "part", "stable": {"dist": "distribution"}}
        self.latest = "https://github.com/Org/package/releases/latest"
        self.tag = "https://github.com/Org/package/releases/tag/v25"
        self.spec = feeds.distrib("distribution")
        self.mirror = "https://mirror.example.org/dist/distribution.json"
        self.registry = feeds.MASTER + "/meta/mirrors.json"
        self.master = feeds.MASTER + "/dist/distribution.json"
        self.child = "/24/META.json"
        self.data = {
            self.meta_url: self.meta,
            self.owner_url: self.owner,
            self.registry: [{"uri": "https://mirror.example.org/"}],
            self.master: {
                "name": "distribution",
                "releases": {"stable": [{"version": "24"}]},
            },
            self.master[:-5] + self.child: self.meta,
        }
        self.data[self.mirror] = self.data[self.master]
        self.data[self.mirror[:-5] + self.child] = self.meta

        def get(url):
            if url not in self.data:
                raise OSError("unavailable")
            return json.dumps(self.data[url]).encode()

        self.get = self.enterContext(patch.object(feeds, "read", side_effect=get))
        self.page = self.enterContext(patch.object(feeds, "read_page"))
        self.page.return_value = self.github_page()

    def github_page(
        self, *, repo="Org/package", url=None, badge="Latest", listing=None
    ):
        url = url or self.tag
        block = (
            '<section aria-label="Releases results">' + listing + "</section>"
            if listing is not None
            else f'<div><h1>Version 25</h1><a href="/{repo}/releases/latest">{badge}</a></div>'
            '<div class="markdown-body" data-test-selector="body-content">Supports PostgreSQL 15 through 18</div>'
        )
        html = (
            f'<html><head><meta property="og:url" content="{url}">'
            f'<meta name="octolytics-dimension-repository_nwo" content="{repo}">'
            '<meta name="selected-link" value="repo_releases"></head>'
            f"<body><main>{block}</main></body></html>"
        )
        return url, html.encode()

    def test_project_uses_registry_owner_current_repo_and_release(self):
        cache = {}
        for proof in (self.meta_url, self.master[:-5] + self.child):
            self.assertIn(
                "GitHub", feeds.verify_candidate(self.project, self.url, proof, cache)
            )
        self.page.assert_called_once_with(self.latest)
        self.meta["resources"] = {"homepage": "https://github.com/org/package"}
        with self.assertRaises(ValueError):
            feeds.verify_candidate(self.project, self.url, self.meta_url, cache)
        self.meta["resources"] = {
            "repository": {"url": "git://github.com/org/package.git"}
        }
        self.owner["stable"]["dist"] = "other"
        with self.assertRaises(ValueError):
            feeds.verify_candidate(self.project, self.url, self.meta_url)
        self.owner["stable"]["dist"] = "distribution"
        self.meta["provides"] = {"different": {}}
        with self.assertRaises(ValueError):
            feeds.verify_candidate(self.project, self.url, self.meta_url)

    def test_identity_failures_never_verify_a_project(self):
        for options in (
            {"url": "https://github.com/Org/other/releases/tag/v25"},
            {"repo": "Org/other"},
            {"url": "https://github.com.evil.example/Org/package/releases/tag/v25"},
            {"url": self.tag + "?x"},
            {"url": self.tag + "/../other"},
            {"badge": "Pre-release"},
        ):
            self.page.return_value = self.github_page(**options)
            with (
                self.subTest(options=options),
                self.assertRaises((OSError, ValueError)),
            ):
                feeds.verify_candidate(self.project, self.url, self.meta_url)
        for proof in (
            self.meta_url + "?unrelated",
            "https://other.example.org/dist/distribution.json",
        ):
            with self.subTest(proof=proof), self.assertRaises(ValueError):
                feeds.verify_candidate(self.project, self.url, proof)
            self.assertNotIn(proof, [c.args[0] for c in self.get.call_args_list])

    def test_empty_releases_is_a_successful_snapshot_but_cannot_approve_a_project(self):
        self.page.return_value = self.github_page(
            url=self.latest.removesuffix("/latest"),
            listing="<div class='blankslate'><h2>There aren’t any releases here</h2></div>",
        )
        with self.assertRaisesRegex(ValueError, "henüz yayımlanmış kararlı sürüm yok"):
            feeds.verify_candidate(self.project, self.url, self.meta_url)
        spec = {**self.project, "name": "part"}
        token, rows = feeds.collect(spec, self.url)
        self.assertEqual((token, rows), (feeds.NO_STABLE_RELEASE, []))
        self.assertEqual(feeds.collect(spec, self.latest, token), (token, None))
        self.page.return_value = self.github_page(
            url=self.latest.removesuffix("/latest"), listing="Oops"
        )
        with self.assertRaises(OSError):
            feeds.collect(spec, self.latest, token)
        self.page.side_effect = OSError("forbidden")
        with self.assertRaises(OSError):
            feeds.collect(spec, self.latest, token)

    def test_collects_owned_releases_even_from_legacy_endpoint_without_rest(self):
        spec = {**self.project, "name": "part"}
        token, rows = feeds.collect(spec, self.url)
        self.assertEqual((rows[0]["project_version"], rows[0]["version"]), ("v25", ""))
        self.assertEqual(rows[0]["source_url"], self.tag)
        self.assertEqual(rows[0]["compatibility"][0]["max_major"], 18)
        self.assertEqual(feeds.collect(spec, self.latest, token), (token, None))
        self.assertNotIn(self.url, [call.args[0] for call in self.get.call_args_list])
        self.assertEqual(
            {call.args[0] for call in self.page.call_args_list}, {self.latest}
        )
        owner = self.owner.pop("stable")
        for status in ("testing", "unstable"):
            self.meta["release_status"] = status
            self.owner[status] = owner
            self.assertEqual(feeds.collect(spec, self.latest), (token, rows))
            with self.assertRaises(ValueError):
                feeds.verify_candidate(self.project, self.latest, self.meta_url)
            del self.owner[status]
        self.owner["unstable"] = owner
        self.meta["resources"]["repository"]["web"] = "https://github.com/Org/other"
        self.assertEqual(
            feeds.collect(spec, self.latest, token), (feeds.PROJECT_MISMATCH, [])
        )
        self.data[self.meta_url] = {}
        with self.assertRaises(ValueError):
            feeds.collect(spec, self.latest, token)

    def test_mirror_proof_covers_child_bytes_and_cached_publisher_token(self):
        cache = {}
        self.assertTrue(
            feeds.verify_candidate(self.spec, self.mirror, self.registry, cache)
        )
        self.assertTrue(feeds.discover(self.spec, cache))
        self.assertEqual(
            [c.args[0] for c in self.get.call_args_list].count(self.registry), 1
        )
        official, _ = feeds.collect(self.spec, self.master)
        del self.data[self.master], self.data[self.meta_url]
        receipt, rows = feeds.collect_verified_mirror(
            self.spec, self.mirror, trusted_token=official
        )
        self.assertEqual(receipt, official)
        self.assertEqual(rows[0]["name"], "part")
        # Same index, modified child's project repository must never reach the catalog.
        self.data[self.mirror[:-5] + self.child] = dict(
            self.meta, resources={"repository": {}}
        )
        with self.assertRaises(OSError):
            feeds.collect_verified_mirror(self.spec, self.mirror, receipt, receipt)
        self.data[self.meta_url] = self.meta
        with self.assertRaises(ValueError):
            feeds.collect_verified_mirror(self.spec, self.mirror, receipt, receipt)
        manual, _ = feeds.collect(self.spec, self.mirror)
        with self.assertRaises(ValueError):
            feeds.collect_verified_mirror(self.spec, self.mirror, trusted_token=manual)
        with self.assertRaises(ValueError):
            feeds.verify_candidate(
                self.spec,
                "https://unlisted.example.org/dist/distribution.json",
                self.registry,
                cache,
            )

    def test_only_pgxn_source_directories_refresh_daily(self):
        seeds = {s["key"]: s for s in feeds.seeds()}
        self.assertEqual(seeds["pgxn-distributions"]["interval"], feeds.DAY)
        self.assertEqual(seeds["pgxn-extensions"]["interval"], feeds.DAY)
        self.assertEqual(self.spec["interval"], feeds.WEEK)

    def test_directory_outage_is_shared_within_one_discovery_run(self):
        cache = {}
        del self.data[self.registry]
        for spec in feeds.seeds()[-2:]:
            with self.assertRaises(OSError):
                feeds.discover(spec, cache)
        self.assertEqual(self.get.call_count, 2)

    def test_repository_url_only_creates_a_safe_project_link(self):
        self.meta["resources"] = {
            "homepage": "https://github.com/Org/unrelated",
            "repository": {"url": "git://github.com/Org/package.git"},
        }
        row = feeds.pgxn_records(self.meta, self.spec, self.meta_url)[0]
        self.assertEqual(row["upstream"], ["https://github.com/org/package"])
        for bad in (
            "https://who@github.com/org/package",
            "git://github.com/org/package?x",
            "git://github.com.example.org/org/package.git",
            "git://github.com/org/..",
        ):
            self.assertIsNone(feeds.github_repository(bad))

    def test_official_document_requires_publisher_link_identity_and_equal_contents(
        self,
    ):
        primary = feeds.PG + "/docs/16/release-16-12.html"
        alt = feeds.PG + "/docs/archive/sixteen/"
        spec = {"key": "core:" + primary, "url": primary}

        def body(note="Rebuild indexes", version="16.12", href=alt):
            return (
                f'<html><head><title>Release notes</title><link rel="canonical" href="{href}"></head>'
                f'<body><div id="docContent"><div class="sect1"><h2>Release {version}</h2>'
                f"<p>{note}</p></div></div></body></html>"
            ).encode()

        with patch.object(
            feeds,
            "read",
            side_effect={primary: body(), alt: body(href=primary)}.__getitem__,
        ):
            self.assertIn("PostgreSQL", feeds.verify_candidate(spec, alt, primary))
            with self.assertRaises(ValueError):
                feeds.verify_candidate(
                    spec, "https://mirror.example.org/docs/archive/sixteen/", primary
                )
        for different in [
            body(version="16.11"),
            body(note="Rebuild tables"),
            body(note='<a href="/other">Rebuild indexes</a>'),
        ]:
            with (
                patch.object(
                    feeds,
                    "read",
                    side_effect={primary: body(), alt: different}.__getitem__,
                ),
                self.assertRaises(ValueError),
            ):
                feeds.verify_candidate(spec, alt, primary)
        with (
            patch.object(feeds, "read", return_value=body(href=primary)),
            self.assertRaises(ValueError),
        ):
            feeds.verify_candidate(spec, alt, primary)
        cve = feeds.PG + "/support/security/CVE-2026-1234/"
        detail = b'<div id="pgContentWrap"><h1>CVE-2026-12345</h1><table></table></div>'
        self.assertFalse(feeds.core_identity(cve, detail, None))
