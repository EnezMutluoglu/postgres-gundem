"""Distribution sources for profile matching. All network work happens in collect/discover."""

import hashlib
import io
import json
import re
import time
import xml.etree.ElementTree as ET
from functools import lru_cache
from urllib.error import HTTPError
from urllib.parse import urljoin, urlsplit

import ijson
from bs4 import BeautifulSoup

import distro_advisories as advisories
import distro_io as net
from distro_packages import collect_apt, collect_rpm


HOUR = 3600
DEBIAN = {"bookworm": "12", "trixie": "13"}
UBUNTU = {"jammy": "22.04", "noble": "24.04", "resolute": "26.04", "stonking": "26.10"}
FEDORA = ("43", "44", "45")
EL = ("8", "9", "10")
PG = tuple(str(n) for n in range(15, 20))
ARCH = {"amd64": "x86_64", "arm64": "aarch64"}
PGDG_RPM = "https://download.postgresql.org/pub/repos/yum/"
UBUNTU_MIRRORS = "https://api.launchpad.net/1.0/ubuntu/archive_mirrors"


def source(
    driver,
    key,
    publisher,
    url,
    kind,
    distro,
    release="",
    arch="",
    repo="vendor",
    **fields,
):
    return {
        "driver": driver,
        "key": key,
        "publisher": publisher,
        "url": url,
        "kind": kind,
        "distro": distro,
        "release": release,
        "arch": arch,
        "repo": repo,
        "label": " · ".join(
            x for x in (publisher, distro, release, arch, key.split("/")[-1]) if x
        ),
        "interval": HOUR,
        "alternates": [],
        **fields,
    }


def apt_sources():
    for distro, suites in (("debian", DEBIAN), ("ubuntu", UBUNTU)):
        for suite, release in suites.items():
            for arch in ARCH:
                if not (suite == "stonking" and arch == "arm64"):
                    yield source(
                        "apt",
                        f"pgdg-apt/{suite}/{arch}",
                        "PGDG",
                        f"https://apt.postgresql.org/pub/repos/apt/dists/{suite}-pgdg/InRelease",
                        "packages",
                        distro,
                        release,
                        arch,
                        "pgdg",
                        suite=suite + "-pgdg",
                        origin="apt.postgresql.org",
                        keyring="pgdg-apt",
                        components=("main",),
                    )
                for pocket in (suite, suite + "-updates", suite + "-security"):
                    if distro == "debian":
                        path = (
                            "debian-security"
                            if pocket.endswith("-security")
                            else "debian"
                        )
                        base = "https://deb.debian.org/" + path
                        alternatives = (
                            ["https://security.debian.org/debian-security"]
                            if path == "debian-security"
                            else ["https://ftp.debian.org/debian"]
                        )
                        components, ring = (
                            ("main", "contrib", "non-free", "non-free-firmware"),
                            "debian",
                        )
                    else:
                        if arch == "arm64":
                            base = "https://ports.ubuntu.com/ubuntu-ports"
                        elif pocket.endswith("-security"):
                            base = "https://security.ubuntu.com/ubuntu"
                        else:
                            base = "https://archive.ubuntu.com/ubuntu"
                        alternatives = (
                            ["https://archive.ubuntu.com/ubuntu"]
                            if base.startswith("https://security.")
                            else []
                        )
                        components, ring = (
                            ("main", "universe", "restricted", "multiverse"),
                            "ubuntu",
                        )
                    suffix = "/dists/" + pocket + "/InRelease"
                    yield source(
                        "apt",
                        f"{distro}/{release}/{arch}/{pocket}",
                        distro.title(),
                        base + suffix,
                        "packages",
                        distro,
                        release,
                        arch,
                        suite=pocket,
                        keyring=ring,
                        origin=distro.title(),
                        components=components,
                        alternates=[a + suffix for a in alternatives],
                    )


def rpm_sources(majors=PG):
    for arch, native in ARCH.items():
        for release in EL:
            for pg in ("common", *majors):
                path = f"{pg}/redhat/rhel-{release}-{native}/repodata/repomd.xml"
                yield source(
                    "rpm",
                    f"pgdg-el/{release}/{arch}/{pg}",
                    "PGDG",
                    PGDG_RPM + path,
                    "packages",
                    "rhel",
                    release,
                    arch,
                    "pgdg",
                    keyring="pgdg-" + arch,
                    pg=pg if pg.isdecimal() else "",
                    distros=["rhel", "rocky", "alma"],
                    alternates=["https://ftp.postgresql.org/pub/repos/yum/" + path],
                )
            for section in ("AppStream", "BaseOS"):
                for distro, publisher, origin in (
                    ("alma", "AlmaLinux", "https://repo.almalinux.org/almalinux/"),
                    ("rocky", "Rocky Linux", "https://dl.rockylinux.org/pub/rocky/"),
                ):
                    path = f"{release}/{section}/{native}/os/repodata/repomd.xml"
                    mirrorlist = (
                        f"https://mirrors.rockylinux.org/mirrorlist?arch={native}&repo={section}-{release}"
                        if distro == "rocky"
                        else f"https://mirrors.almalinux.org/mirrorlist/{release}/{section.lower()}?arch={native}"
                    )
                    for kind in ("packages", "advisories"):
                        yield source(
                            "rpm",
                            f"{distro}/{release}/{arch}/{section}/{kind}",
                            publisher,
                            origin + path,
                            kind,
                            distro,
                            release,
                            arch,
                            keyring=f"{distro}-{release}",
                            mirrorlist=mirrorlist,
                        )
        for release in FEDORA:
            if arch == "amd64":
                for pg in ("common", *majors):
                    path = f"{pg}/fedora/fedora-{release}-{native}/repodata/repomd.xml"
                    yield source(
                        "rpm",
                        f"pgdg-fedora/{release}/{arch}/{pg}",
                        "PGDG",
                        PGDG_RPM + path,
                        "packages",
                        "fedora",
                        release,
                        arch,
                        "pgdg",
                        keyring="pgdg-fedora",
                        pg=pg if pg.isdecimal() else "",
                        alternates=["https://ftp.postgresql.org/pub/repos/yum/" + path],
                    )
            for stage, path, metal in (
                (
                    "stable",
                    f"releases/{release}/Everything/{native}/os/",
                    f"fedora-{release}",
                ),
                (
                    "updates",
                    f"updates/{release}/Everything/{native}/",
                    f"updates-released-f{release}",
                ),
            ):
                meta = f"https://mirrors.fedoraproject.org/metalink?repo={metal}&arch={native}"
                for kind in (
                    ("packages", "advisories") if stage == "updates" else ("packages",)
                ):
                    yield source(
                        "rpm",
                        f"fedora/{release}/{arch}/{stage}/{kind}",
                        "Fedora",
                        f"https://dl.fedoraproject.org/pub/fedora/linux/{path}repodata/repomd.xml",
                        kind,
                        "fedora",
                        release,
                        arch,
                        metalink=meta,
                    )


def sources(majors=PG):
    # One aggregate per publisher/release rather than per PG branch or architecture.
    yield source(
        "debian-cve",
        "debian/security-tracker",
        "Debian",
        "https://security-tracker.debian.org/tracker/data/json",
        "advisories",
        "debian",
        releases=DEBIAN,
    )
    for suite, release in UBUNTU.items():
        yield source(
            "ubuntu-cve",
            "ubuntu/oval/" + suite,
            "Ubuntu",
            f"https://security-metadata.canonical.com/oval/com.ubuntu.{suite}.cve.oval.xml.bz2",
            "advisories",
            "ubuntu",
            release,
            suite=suite,
        )
    yield from apt_sources()
    yield from rpm_sources(majors)


def pg_major_sources(major):
    value = str(major)
    if value.isdecimal() and int(value) >= 15:
        yield from (s for s in rpm_sources((value,)) if s.get("pg") == value)


VEX_ROOT = "https://security.access.redhat.com/data/csaf/v2/vex/"
NO_VEX = "no-published-vex"


@lru_cache(maxsize=1)
def vex_index(hour):
    # Many CVEs may be absent in the same scan. Share one validated listing.
    paths = net.small(VEX_ROOT + "index.txt").decode("ascii").splitlines()
    if not paths or not all(
        re.fullmatch(r"(\d{4})/cve-\1-\d{4,}\.json", path) for path in paths
    ):
        raise ValueError("Red Hat VEX dizini okunamadı")
    return frozenset(paths)


def vex_source(cve):
    if not advisories.CVE.fullmatch(cve):
        raise ValueError("CVE kimliği geçersiz")
    cve = cve.upper()
    return source(
        "redhat-vex",
        "vex:" + cve,
        "Red Hat",
        f"{VEX_ROOT}{cve.split('-')[1]}/{cve.lower()}.json",
        "advisories",
        "rhel",
        cve=cve,
        interval=24 * HOUR,
    )


def vex(spec, url, previous):
    path = url.removeprefix(VEX_ROOT)
    hour = int(time.time()) // HOUR
    if previous == NO_VEX and path not in vex_index(hour):
        return NO_VEX, None
    try:
        checksum = net.small(url + ".sha256", 4096).decode().split()
    except HTTPError as exc:
        # Never replace signed evidence with an absence or swallow a listed 404.
        if (
            exc.code != 404
            or previous not in (None, NO_VEX)
            or url != spec["url"]
            or path in vex_index(hour)
        ):
            raise
        return NO_VEX, None
    if not checksum or not re.fullmatch("[0-9a-f]{64}", checksum[0]):
        raise ValueError("Red Hat VEX dosya özeti okunamadı")
    digest = checksum[0] + ":" + spec["_names_hash"]
    if digest == previous:
        return digest, None
    data = net.small(url, 24 << 20)
    if hashlib.sha256(data).hexdigest() != checksum[0]:
        raise ValueError("Red Hat VEX özeti eşleşmedi")
    net.verify_signature(data, "redhat-csaf", net.small(url + ".asc", 65536))
    # Product trees may be much larger than the actual VEX. Avoid loading them.
    body = io.BytesIO(data)
    status = next(ijson.items(body, "document.tracking.status"), "")
    body.seek(0)
    platforms = advisories.redhat_platforms(body)
    body.seek(0)
    doc = {
        "document": {"tracking": {"status": status}},
        "platforms": platforms,
        "vulnerabilities": ijson.items(body, "vulnerabilities.item"),
    }
    return digest, advisories.redhat_vex(doc, spec, url)


def collect(spec, url, previous_token=None):
    spec = dict(spec)
    spec["_packages"] = frozenset(spec.get("_packages", ()))
    spec["_names_hash"] = (
        hashlib.sha256("\n".join(sorted(spec["_packages"])).encode()).hexdigest()
        if spec["kind"] == "advisories"
        else ""
    )
    if spec["driver"] == "apt":
        return collect_apt(spec, url, previous_token)
    if spec["driver"] == "rpm":
        try:
            return collect_rpm(spec, url, previous_token)
        except HTTPError as exc:
            if (
                spec["repo"] != "pgdg"
                or exc.code != 404
                or exc.url != url
                or url != spec["url"]
            ):
                raise
            # Not all PGDG series are built for every EL release and CPU. A
            # 404 alone is not enough: consult the publisher's platform list.
            group, platform, _, _ = url.rsplit("/", 3)
            listing = BeautifulSoup(net.small(group + "/"), "html.parser")
            platforms = {
                link["href"].rstrip("/")
                for link in listing.select("a[href]")
                if re.fullmatch(r"(?:rhel|fedora)-[\d.]+-[\w]+/", link["href"])
            }
            if not platforms or platform in platforms:
                raise
            empty = "no-published-platform:" + platform
            return empty, None if previous_token == empty else []
    if spec["driver"] == "redhat-vex":
        return vex(spec, url, previous_token)
    if spec["driver"] not in ("debian-cve", "ubuntu-cve"):
        raise ValueError("Bilinmeyen dağıtım kaynağı")
    # Large publisher feeds expose Last-Modified/ETag. Early close avoids
    # re-downloading a complete tracker while the publisher's document is unchanged.
    with net.request(url) as response:
        etag, modified = (
            response.headers.get("ETag", ""),
            response.headers.get("Last-Modified", ""),
        )
    digest = hashlib.sha256(
        json.dumps([url, etag, modified, spec["_names_hash"]]).encode()
    ).hexdigest()
    if (etag or modified) and digest == previous_token:
        return digest, None

    def rows():
        with net.download(url) as file, net.unpack(file, url, limit=2 << 30) as src:
            if spec["driver"] == "debian-cve":
                yield from advisories.debian_tracker(src, spec)
            else:
                yield from advisories.ubuntu_cves(src, spec)

    return digest, rows()


def verify_mirror(spec, url):
    """Check only authenticated repository metadata; never iterate child indexes."""
    try:
        if spec["driver"] == "apt":
            collect_apt(spec, url, None)
            return f"{spec['publisher']} arşiv imzası, {spec['suite']} ve {spec['arch']} paket dizini doğrulandı."
        if spec["driver"] == "rpm" and (spec.get("metalink") or spec.get("mirrorlist")):
            collect_rpm(spec, url, None)
            if spec.get("metalink"):
                return "Ayna adresi ve bu mimariye ait SHA-256 özeti resmî Fedora metalink kaydında doğrulandı."
            return (
                "Dağıtım imzası ve aynı depo ile mimarinin yayıncı dizini doğrulandı."
            )
    except (KeyError, AttributeError, TypeError, ET.ParseError) as exc:
        raise ValueError("Aynanın doğrulanabilir depo üstverisi eksik") from exc
    raise ValueError("Bu kaynak için otomatik ayna doğrulaması tanımlı değil")


def directory_page(url, cache):
    if cache is None:
        return net.small(url)
    if url not in cache:
        try:
            cache[url] = net.small(url)
        except (OSError, ValueError) as exc:
            # Do not hold traceback frames or an HTTP response across the sweep.
            cache[url] = (
                OSError if isinstance(exc, OSError) else ValueError,
                str(exc)[:240],
            )
            raise
    item = cache[url]
    if isinstance(item, tuple):
        kind, message = item
        raise kind(message)
    return item


def ubuntu_mirrors(spec, cache=None):
    # Launchpad lists archive and ports mirrors together. Only propose HTTPS
    # roots explicitly identifying the appropriate archive. Fetches of any
    # proposed mirror wait for approval and use the normal signed APT path.
    seen = {spec["url"], *spec.get("alternates", ())}
    count = 0
    for start in range(0, 1000, 100):
        directory = f"{UBUNTU_MIRRORS}?ws.size=100&ws.start={start}"
        page = json.loads(directory_page(directory, cache))
        for mirror in page["entries"]:
            if (
                mirror.get("distribution_link")
                != "https://api.launchpad.net/1.0/ubuntu"
                or mirror.get("enabled") is not True
                or mirror.get("status") != "Official"
                or mirror.get("content") != "Archive"
            ):
                continue
            base = mirror.get("https_base_url") or ""
            try:
                p = urlsplit(base)
                if (
                    p.scheme != "https"
                    or not p.hostname
                    or p.username is not None
                    or p.password is not None
                    or p.port not in (None, 443)
                    or p.query
                    or p.fragment
                ):
                    continue
            except ValueError:
                continue
            leaf = p.path.rstrip("/").rsplit("/", 1)[-1]
            ports = leaf == "ubuntu-ports" or (
                not leaf and p.hostname.split(".")[0] == "ubuntu-ports"
            )
            if not (
                (spec["arch"] == "arm64" and ports)
                or (spec["arch"] == "amd64" and leaf in ("ubuntu", "ubuntu-archive"))
            ):
                continue
            url = base.rstrip("/") + f"/dists/{spec['suite']}/InRelease"
            if url not in seen:
                seen.add(url)
                yield url, directory
                count += 1
                if count == 5:
                    return
        if not page.get("next_collection_link"):
            return


def discover(spec, cache=None):
    """List scoped mirror addresses with their official directory as evidence."""
    urls = []
    if evidence := spec.get("metalink"):
        meta = ET.fromstring(directory_page(evidence, cache))
        urls = [
            n.text or ""
            for f in meta.findall(".//{*}file[@name='repomd.xml']")
            for n in f.findall(".//{*}url")
        ]
    elif evidence := spec.get("mirrorlist"):
        for line in directory_page(evidence, cache).decode().splitlines():
            if line.startswith(("https://", "http://")):
                urls.append(
                    urljoin(
                        "https://" + line.strip().split("://", 1)[1].rstrip("/") + "/",
                        "repodata/repomd.xml",
                    )
                )
    elif (
        spec["driver"] == "apt"
        and spec["distro"] == "ubuntu"
        and spec["repo"] == "vendor"
    ):
        yield from ubuntu_mirrors(spec, cache)
        return
    elif (
        spec["driver"] == "apt"
        and spec["distro"] == "debian"
        and spec["repo"] == "vendor"
        and "-security" not in spec["suite"]
    ):
        evidence = "https://www.debian.org/mirror/list"
        page = BeautifulSoup(directory_page(evidence, cache), "html.parser")
        for node in page.select("a[href]"):
            p = urlsplit(node["href"])
            if (
                p.scheme in ("http", "https")
                and p.path.rstrip("/") == "/debian"
                and p.hostname
            ):
                urls.append(
                    f"https://{p.hostname}/debian/dists/{spec['suite']}/InRelease"
                )
    else:
        return
    for url in dict.fromkeys(urls):
        try:
            parts = urlsplit(url)
            valid = (
                parts.scheme == "https"
                and parts.hostname
                and parts.username is None
                and parts.password is None
                and parts.port in (None, 443)
            )
        except ValueError:
            continue
        if valid and url != spec["url"]:
            yield url, evidence
