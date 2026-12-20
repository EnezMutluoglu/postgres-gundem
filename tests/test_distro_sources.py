import gzip
import hashlib
import io
import json
import os
import shutil
import socket
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import distro_advisories as advisories
import distro_io as net
import distro_packages as packages
import distro_sources as distro


class DistributionSources(unittest.TestCase):
    def setUp(self):
        self.sources = {s["key"]: s for s in distro.sources()}

    def test_six_distros_and_independent_channels(self):
        self.assertEqual(
            {s["distro"] for s in self.sources.values()},
            {"rhel", "rocky", "alma", "fedora", "ubuntu", "debian"},
        )
        for arch in ("amd64", "arm64"):
            self.assertIn(f"pgdg-el/9/{arch}/16", self.sources)
            self.assertIn(f"fedora/44/{arch}/stable/packages", self.sources)
            self.assertIn(f"pgdg-apt/bookworm/{arch}", self.sources)
        self.assertTrue(any(s["pg"] == "22" for s in distro.pg_major_sources("22")))
        self.assertFalse(
            any(
                s
                for s in self.sources.values()
                if s["distro"] == "rhel"
                and s["repo"] == "vendor"
                and s["kind"] == "packages"
            )
        )
        self.assertNotIn("pgdg-fedora/44/arm64/16", self.sources)

    @unittest.skipUnless(shutil.which("gpgv"), "gpgv is installed in the web image")
    def test_real_pgdg_signature_and_mismatched_key(self):
        fixture = Path(__file__).parent / "fixtures/distro/pgdg-16-el9-arm64.xml"
        raw = fixture.read_bytes()
        sig = Path(str(fixture) + ".asc").read_bytes()
        net.verify_signature(raw, "pgdg-arm64", sig)
        for text, ring in [(raw + b"changed", "pgdg-arm64"), (raw, "pgdg-amd64")]:
            with self.assertRaises(ValueError):
                net.verify_signature(text, ring, sig)

    def test_https_connects_to_validated_address_without_resolving_again(self):
        public = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))
        private = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))
        with (
            patch.object(socket, "getaddrinfo", return_value=[public, private]),
            patch.object(socket, "socket") as dial,
            self.assertRaises(ValueError),
        ):
            net.public_socket(("mirror.example", 443), 5)
        dial.assert_not_called()
        sock = Mock()
        with (
            patch.object(socket, "getaddrinfo", return_value=[public]) as resolve,
            patch.object(socket, "socket", return_value=sock),
        ):
            conn = net.PublicHTTPSConnection("mirror.example", timeout=5)
            self.assertIs(conn._create_connection(("mirror.example", 443), 5), sock)
        resolve.assert_called_once()
        sock.connect.assert_called_once_with(public[4])
        self.assertEqual(conn.host, "mirror.example")

    def test_mirror_proof_checks_signed_apt_index_for_exact_arch_without_payloads(self):
        spec = self.sources["ubuntu/22.04/arm64/jammy-security"]
        url = "https://example.org/ubuntu-ports/dists/jammy-security/InRelease"
        body = (
            "Origin: Ubuntu\nSuite: jammy-security\nArchitectures: amd64 arm64\n"
            "Date: Mon, 01 Jan 2024 00:00:00 UTC\nValid-Until: Tue, 01 Jan 2097 00:00:00 UTC\n"
            "SHA256:\n " + "a" * 64 + " 8 main/binary-arm64/Packages.xz\n"
        ).encode()
        with (
            patch.object(
                net, "small", side_effect=lambda u: b"signed" if u == url else b"new"
            ),
            patch.object(net, "verify_signature", return_value=body) as signature,
            patch.object(
                net, "download", side_effect=AssertionError("bulk index requested")
            ),
        ):
            self.assertIn("jammy-security", distro.verify_mirror(spec, url))
            signature.assert_called_once_with(b"signed", "ubuntu")
            for raw in (
                body.replace(b"Packages.xz", b"Contents.gz"),
                body.replace(b"Suite: jammy-security", b"Suite: jammy"),
                body.replace(b"Valid-Until:", b"Removed:"),
            ):
                signature.return_value = raw
                with self.assertRaises(ValueError):
                    distro.verify_mirror(spec, url)

    def test_signed_rpm_scope_requires_independent_publisher_copy_even_after_approval(
        self,
    ):
        spec = self.sources["alma/9/arm64/AppStream/packages"]
        url = "https://example.org/repodata/repomd.xml"
        # A signed but different repo could use exactly the same distribution key.
        raw = (
            Path(__file__).parent / "fixtures/distro/pgdg-16-el9-arm64.xml"
        ).read_bytes()
        bodies = {
            spec["url"]: raw,
            url: raw,
            url + ".asc": b"sig",
            spec["url"] + ".asc": b"sig",
        }

        def read(addr, *args):
            if addr not in bodies:
                raise OSError("offline")
            return bodies[addr]

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, GUNDEM_DATA=td),
            patch.object(net, "verify_signature"),
            patch.object(net, "small", side_effect=read),
        ):
            self.assertIn("imza", distro.verify_mirror(spec, url))
            del bodies[spec["url"]]
            # Last known canonical digest still authenticates a fallback during an outage.
            self.assertIsNotNone(distro.collect(spec, url)[0])
            bodies[url] = raw + b"\n"
            with self.assertRaises(OSError):
                distro.collect(spec, url)
            bodies[spec["url"]] = raw
            with self.assertRaises(ValueError):
                distro.verify_mirror(spec, url)

    def test_fedora_metalink_binds_both_candidate_address_and_sha(self):
        spec = self.sources["fedora/44/amd64/stable/packages"]
        url = "https://example.org/repodata/repomd.xml"
        raw = (
            Path(__file__).parent / "fixtures/distro/pgdg-16-el9-arm64.xml"
        ).read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        for listed, digest, valid in (
            (url, sha, True),
            (url, "0" * 64, False),
            (url + "-old", sha, False),
        ):
            meta = f'<metalink><file name="repomd.xml"><verification><hash type="sha256">{digest}</hash></verification><resources><url>{listed}</url></resources></file></metalink>'.encode()
            with patch.object(
                net,
                "small",
                side_effect=lambda path, *_, proof=meta: raw if path == url else proof,
            ):
                if valid:
                    self.assertIn("Fedora", distro.verify_mirror(spec, url))
                else:
                    with self.assertRaises(ValueError):
                        distro.collect(spec, url)

    def test_directory_cache_shared_between_channels_only_within_sweep(self):
        spec = self.sources["rocky/9/arm64/AppStream/packages"]
        siblingspec = self.sources["rocky/9/arm64/AppStream/advisories"]
        data = b"https://mirror.example/pub/rocky/9/AppStream/aarch64/os/\n"
        with patch.object(net, "small", return_value=data) as fetch:
            cache = {}
            self.assertEqual(
                list(distro.discover(spec, cache)),
                list(distro.discover(siblingspec, cache)),
            )
            list(distro.discover(spec, {}))
            self.assertEqual(fetch.call_count, 2)
        with patch.object(net, "small", side_effect=TimeoutError("offline")) as fetch:
            cache = {}
            for _ in range(2):
                with self.assertRaises(OSError):
                    list(distro.discover(spec, cache))
            fetch.assert_called_once()

    def test_apt_authenticates_suite_and_expiration(self):
        s = self.sources["debian/12/amd64/bookworm"]

        def fake(suite, expiry):
            return (
                "header\n\nOrigin: Debian\nSuite: "
                + suite
                + "\nCodename: "
                + suite
                + "\nDate: Mon, 01 Jan 2024 00:00:00 UTC\nValid-Until: "
                + expiry
                + "\nArchitectures: amd64 arm64\nSHA256:\n "
                + "a" * 64
                + " 45 main/Contents-amd64.gz\n"
            ).encode()

        with patch.object(net, "verify_signature", side_effect=lambda raw, key: raw):
            for raw in [
                fake("trixie", "Tue, 01 Jan 2097 00:00:00 UTC"),
                fake("bookworm", "Tue, 01 Jan 2019 00:00:00 UTC"),
            ]:
                with (
                    patch.object(net, "small", return_value=raw),
                    self.assertRaises(ValueError),
                ):
                    packages.apt_release(s, s["url"])
        ubuntu = dict(s, suite="noble", origin="Ubuntu")
        plain = fake("noble", "Tue, 01 Jan 2097 00:00:00 UTC").replace(
            b"Debian", b"Ubuntu"
        )
        with patch.object(net, "small", return_value=b"unsigned prefix"):
            with (
                patch.object(
                    net,
                    "verify_signature",
                    return_value=plain.replace(
                        b"Suite: noble", b"Suite: noble-security"
                    ),
                ),
                self.assertRaises(ValueError),
            ):
                packages.apt_release(ubuntu, s["url"])
            sha512 = plain.replace(b"SHA256", b"SHA512").replace(b"a" * 64, b"b" * 128)
            with patch.object(net, "verify_signature", return_value=sha512):
                self.assertEqual(
                    packages.apt_release(ubuntu, s["url"])["main/Contents-amd64.gz"],
                    ("b" * 128, 45, "sha512"),
                )

    def test_apt_control_file_evidence_multiple_extensions_cache_and_binnmu(self):
        data = b"usr/share/postgresql/16/extension/one.control database/unrelated\nusr/share/postgresql/16/extension/two.control database/unrelated\nusr/share/postgresql/16/extension/one--1.3.control database/unrelated\nusr/share/doc/extension/foo.control database/other\n"
        binary = b"Package: unrelated\nSource: primary (2:1.3-2)\nVersion: 2:1.3-2+b1\nArchitecture: all\nDescription: Extension bundle\n\nPackage: other\nVersion: 2\nArchitecture: amd64\n\n"
        full = {
            "main/Contents-amd64.gz": ("abc", 5, "sha256"),
            "main/Contents-amd64": ("abc-plain", len(data), "sha512"),
            "main/binary-amd64/Packages.xz": ("def", 10, "sha512"),
        }
        spec = self.sources["debian/12/amd64/bookworm"]
        downloads = []

        @contextmanager
        def fixture(base, ent, plain=None):
            downloads.append(ent[0])
            if "Contents" in ent[0]:
                self.assertEqual(plain, full["main/Contents-amd64"])
            yield io.BytesIO(data if "Contents" in ent[0] else binary)

        with (
            tempfile.TemporaryDirectory() as td,
            patch.dict(os.environ, GUNDEM_DATA=td),
            patch.object(packages, "resource", fixture),
            patch.object(packages, "apt_release", return_value=full),
        ):
            token, found = distro.collect(spec, spec["url"])
            rows = list(found)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["extensions"], ["one", "two"])
            self.assertEqual(
                (rows[0]["source_version"], rows[0]["version"], rows[0]["pg"]),
                ("2:1.3-2", "2:1.3-2+b1", "16"),
            )
            self.assertEqual(distro.collect(spec, spec["url"], token), (token, None))
            full["main/binary-amd64/Packages.xz"] = ("new", 12, "sha512")
            changed, rows = distro.collect(spec, spec["url"], token)
            self.assertNotEqual(changed, token)
            list(rows)
            self.assertEqual(downloads.count("main/Contents-amd64.gz"), 1)
            full["main/Contents-amd64"] = ("changed-plain", len(data), "sha512")
            _, rows = distro.collect(spec, spec["url"], changed)
            list(rows)
            self.assertEqual(downloads.count("main/Contents-amd64.gz"), 2)

    def test_signed_plain_size_and_digest_are_checked_on_complete_stream(self):
        content = b"package ownership\n" * 20000
        compressed = gzip.compress(content)
        sha = hashlib.sha512(content).hexdigest()
        for expected, size in [
            (sha, len(content) + 1),
            (sha, len(content) - 1),
            ("0" * 128, len(content)),
            (sha, (16 << 30) + 1),
        ]:
            with (
                self.assertRaises(ValueError),
                net.unpack(
                    io.BytesIO(compressed),
                    "Contents.gz",
                    limit=16 << 30,
                    plain=(expected, size, "sha512"),
                ) as src,
            ):
                src.read(1)
        with net.unpack(
            io.BytesIO(compressed),
            "Contents.gz",
            limit=16 << 30,
            plain=(sha, len(content), "sha512"),
        ) as src:
            self.assertEqual(src.read(7), b"package")

    def test_strict_network_bounds_and_checksums(self):
        with patch.object(net, "request", return_value=io.BytesIO(b"1234")):
            with (
                self.assertRaises(ValueError),
                net.download("https://example.org", sha="0" * 64, size=4),
            ):
                pass
        with (
            self.assertRaises(ValueError),
            net.unpack(io.BytesIO(b"12345"), "raw", 4) as f,
        ):
            f.read()
        for bad in ["https://bad.example/foo", "../escape", "/pool/any"]:
            with self.assertRaises(ValueError):
                net.relative_name(bad)

    def test_debian_claims_are_scoped_to_source_release_revision(self):
        raw = {
            "custom": {
                "CVE-2026-1234": {
                    "releases": {
                        "bookworm": {"status": "resolved", "fixed_version": "0"},
                        "trixie": {
                            "status": "resolved",
                            "fixed_version": "1:4.2-4+deb13u1",
                        },
                        "sid": {"status": "open"},
                    }
                }
            },
            "unrelated": {
                "CVE-2026-5801": {"releases": {"bookworm": {"status": "open"}}}
            },
        }
        spec = dict(self.sources["debian/security-tracker"], _packages=["custom"])
        rows = list(
            advisories.debian_tracker(io.BytesIO(json.dumps(raw).encode()), spec)
        )
        self.assertEqual(
            [(r["release"], r["status"], r["fixed"], r["package_role"]) for r in rows],
            [
                ("12", "unaffected", "", "source"),
                ("13", "fixed", "1:4.2-4+deb13u1", "source"),
            ],
        )

    def test_ubuntu_advisory_and_entitlement(self):
        xml = b"""<oval_definitions><definitions><definition><metadata><reference source="CVE" ref_id="CVE-2026-1234"/></metadata><criteria>
        <criterion comment="postgresql-16 source package in noble, is affected and has been fixed (note: '16.2-1')."/>
        <criterion comment="postgresql-17 source package in noble, is affected and has been fixed (note: '17.2+esm1')."/>
        <criterion comment="postgresql-18 source package in jammy, is not affected."/>
        </criteria></definition></definitions></oval_definitions>"""
        s = self.sources["ubuntu/oval/noble"]
        rows = list(advisories.ubuntu_cves(io.BytesIO(xml), s))
        self.assertEqual(
            [(r["package"], r["status"]) for r in rows],
            [("postgresql-16", "fixed"), ("postgresql-17", "unknown")],
        )
        with self.assertRaises(ValueError):
            list(advisories.ubuntu_cves(io.BytesIO(b"<html></html>"), s))

    def test_rpm_arch_module_and_advisory_evidence(self):
        spec = self.sources["rocky/9/amd64/AppStream/advisories"]
        xml = b"""<updates><update type="security"><id>RLSA-2026:101</id><references><reference id="CVE-2026-1234"/></references><pkglist>
            <collection><module name="postgresql" stream="16"/><package name="postgresql-server" epoch="1" version="16.4" release="1.el9" arch="x86_64"/>
            <package name="postgresql-server" epoch="0" version="99" release="1.el8" arch="aarch64"/></collection></pkglist></update></updates>"""
        rows = list(advisories.rpm_updates(io.BytesIO(xml), spec, spec["url"]))
        self.assertEqual(
            [
                (r["package"], r["fixed"], r["arch"], r["stream"], r["source_url"])
                for r in rows
            ],
            [
                (
                    "postgresql-server",
                    "1:16.4-1.el9",
                    "amd64",
                    "postgresql:16",
                    spec["url"],
                )
            ],
        )
        raw = b"---\ndocument: modulemd\ndata:\n name: postgresql\n stream: '16'\n artifacts:\n  rpms: ['postgresql-server-1:16.4-1.el9.x86_64']\n"
        self.assertEqual(
            packages.module_streams(io.BytesIO(raw)),
            {"postgresql-server-1:16.4-1.el9.x86_64": "postgresql:16"},
        )

    @patch.object(net, "small")
    def test_vex_absence_requires_valid_index_and_preserves_signed_data(self, small):
        self.addCleanup(distro.vex_index.cache_clear)
        spec = distro.vex_source("CVE-2026-1234")
        url = spec["url"]
        missing = HTTPError(url + ".sha256", 404, "missing", {}, None)
        small.side_effect = [missing, b"2026/cve-2026-1235.json\n"]
        self.assertEqual(distro.collect(spec, url), (distro.NO_VEX, None))
        self.assertEqual(
            distro.collect(spec, url, distro.NO_VEX), (distro.NO_VEX, None)
        )
        small.side_effect = [missing]
        with self.assertRaises(HTTPError):
            distro.collect(spec, url, "old-signed-data")
        distro.vex_index.cache_clear()
        small.side_effect = [missing, b"2026/cve-2026-1234.json\n"]
        with self.assertRaises(HTTPError):
            distro.collect(spec, url, distro.NO_VEX)
        distro.vex_index.cache_clear()
        small.side_effect = [missing, b"<html>not a listing</html>"]
        with self.assertRaises(ValueError):
            distro.collect(spec, url)

    def test_rhel_vex_never_promotes_eus_or_other_products_into_main(self):
        spec = distro.vex_source("CVE-2024-10979")
        fixed = [
            "AppStream-9.5.0.Z.MAIN:postgresql-server-0:15.10-1.module+el9.5.aarch64::postgresql:15",
            "AppStream-9.4.0.Z.EUS:postgresql-server-0:15.10-9.el9.x86_64",
            "AppStream-9.5.0.Z.MAIN:postgresql-server-0:15.10-1.el9.ppc64le",
        ]
        doc = {
            "document": {"tracking": {"status": "final"}},
            "platforms": {"AppStream-9.5.0.Z.MAIN": "9"},
            "vulnerabilities": [
                {"cve": spec["cve"], "product_status": {"fixed": fixed}}
            ],
        }
        rows = list(advisories.redhat_vex(doc, spec, spec["url"]))
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            [rows[0][key] for key in ("release", "fixed", "stream", "arch", "distro")],
            ["9", "15.10-1.module+el9.5", "postgresql:15", "arm64", "rhel"],
        )

    def test_el8_mixed_postgresql_streams_in_one_index(self):
        spec = self.sources["alma/8/amd64/AppStream/packages"]
        record = {"package": "postgresql-contrib", "source_package": "postgresql"}
        rows = [
            row
            for stream in ("9.6", "12", "15", "vendor-preview")
            for row in packages.package_rows(
                dict(record, stream="postgresql:" + stream), {}, spec
            )
        ]
        self.assertEqual(
            [(row["stream"], row["pg"]) for row in rows],
            [("postgresql:15", "15"), ("postgresql:vendor-preview", "")],
        )

    def test_only_official_same_arch_candidates_are_proposed(self):
        spec = self.sources["alma/9/arm64/AppStream/packages"]
        with patch.object(
            net,
            "small",
            return_value=b"http://mirror.example/almalinux/9/AppStream/aarch64/os/\nfile:///tmp/f\n",
        ):
            candidates = list(distro.discover(spec))
        self.assertEqual(
            candidates,
            [
                (
                    "https://mirror.example/almalinux/9/AppStream/aarch64/os/repodata/repomd.xml",
                    spec["mirrorlist"],
                )
            ],
        )

    def test_ubuntu_launchpad_archive_and_ports_are_separate_pending_candidates(self):
        def mirror(base, **fields):
            return dict(
                {
                    "https_base_url": base,
                    "enabled": True,
                    "status": "Official",
                    "content": "Archive",
                    "distribution_link": "https://api.launchpad.net/1.0/ubuntu",
                },
                **fields,
            )

        pages = [
            {
                "entries": [
                    mirror("https://old.example/ubuntu/", enabled=False),
                    mirror("http://clear.example/ubuntu/"),
                    mirror("https://candidate.example/ubuntu/", status="Unofficial"),
                    mirror("https://cred:pass@bad.example/ubuntu/"),
                    mirror("https://iso.example/ubuntu/", content="CD Image"),
                    mirror("https://other.example/ubuntu/", distribution_link="other"),
                    mirror("https://archive.ubuntu.com/ubuntu/"),
                    mirror("https://generic.example/ubuntu/"),
                ],
                "next_collection_link": "https://unrelated.example/page",
            },
            {
                "entries": [
                    mirror("https://generic.example/ubuntu/"),
                    mirror("https://port.example/pub/ubuntu-ports/"),
                    mirror("https://ubuntu-ports.example/"),
                    mirror("https://mixed.example/download/"),
                ]
            },
        ]
        directory = distro.UBUNTU_MIRRORS + "?ws.size=100&ws.start="
        for arch, expect in [
            ("amd64", [("https://generic.example/ubuntu", "0")]),
            (
                "arm64",
                [
                    ("https://port.example/pub/ubuntu-ports", "100"),
                    ("https://ubuntu-ports.example", "100"),
                ],
            ),
        ]:
            s = self.sources[f"ubuntu/22.04/{arch}/jammy-security"]
            with patch.object(
                net, "small", side_effect=[json.dumps(p).encode() for p in pages]
            ) as fetch:
                self.assertEqual(
                    list(distro.discover(s)),
                    [
                        (root + "/dists/jammy-security/InRelease", directory + offset)
                        for root, offset in expect
                    ],
                )
            self.assertEqual(
                [call.args[0] for call in fetch.call_args_list],
                [directory + "0", directory + "100"],
            )
        with patch.object(net, "small") as fetch:
            self.assertEqual(
                list(distro.discover(self.sources["pgdg-apt/jammy/arm64"])), []
            )
            fetch.assert_not_called()
