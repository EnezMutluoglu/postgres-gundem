"""APT and RPM indexes. Extension identity is proven by the installed control file."""

import hashlib
import json
import os
import re
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from functools import partial
from pathlib import Path
from urllib.parse import urljoin

import yaml

import distro_io as net


CONTROL = re.compile(
    r"(?:^|/)(?:postgresql/(?:(\d+)/)?|pgsql(?:-(\d+))?/(?:share/)?)(?:share/)?extension/([^/\s]+)\.control$"
)
ECOSYSTEM = re.compile(
    r"^(?:postgres(?:ql)?(?:[-_0-9]|$)|postgis|pg(?:bouncer|backrest|pool|admin|vector|audit|logical|repack|routing|badger|_.*)|libpq(?:[-0-9]|$)|repmgr|timescaledb|patroni|pgaudit|wal-g)"
)
ARCH = {"amd64": "amd64", "arm64": "arm64", "x86_64": "amd64", "aarch64": "arm64"}


def relevant(name, known=()):
    return name in known or bool(ECOSYSTEM.match(name))


def add_control(owners, owner, path):
    if match := CONTROL.search(path):
        pg = match[1] or match[2] or ""
        if "--" in match[3] or pg and int(pg) < 15:
            return
        owners[owner][pg].add(match[3])


def package_rows(record, controls, spec):
    name = record["package"]
    pg_hint = re.search(r"^postgresql-?(\d+)(?:-|$|[a-z])", name)
    pg_major = pg_hint[1] if pg_hint else spec.get("pg", "")
    if not pg_major and record["stream"].startswith("postgresql:"):
        # Enterprise Linux 8 still ships the historical "9.6" module stream.
        stream = re.fullmatch(r"postgresql:(\d+)(?:\.\d+)?", record["stream"])
        pg_major = stream[1] if stream else ""
    if not pg_major and re.fullmatch(r"postgresql(?:-server)?", name):
        match = re.match(r"(?:\d+:)?(\d+)\.", record["version"])
        pg_major = match[1] if match else ""
    if not controls and not relevant(name) and not relevant(record["source_package"]):
        return
    if pg_major and int(pg_major) < 15:
        return
    for major, names in (controls or {pg_major: set()}).items():
        for distro in spec.get("distros", [spec["distro"]]):
            yield dict(
                record,
                distro=distro,
                release=spec["release"],
                repo=spec["repo"],
                arch=spec["arch"],
                pg=major or pg_major,
                extensions=sorted(names),
            )


def apt_release(spec, url):
    root = net.small(url)
    text = net.verify_signature(root, spec["keyring"]).decode().replace("\r\n", "\n")
    header = dict(re.findall(r"^([\w-]+): ([^\n]+)$", text, re.M))
    suite = spec["suite"]
    if (
        suite != header.get("Codename" if spec["origin"] == "Debian" else "Suite")
        or header.get("Origin") != spec["origin"]
    ):
        raise ValueError("Depo dağıtımı veya yayıncısı uyuşmuyor")
    now = datetime.now(timezone.utc)
    issued = parsedate_to_datetime(header["Date"])
    if issued > now + timedelta(days=1):
        raise ValueError("Gelecekte yayımlanmış depo dizini")
    if header.get("Valid-Until") and parsedate_to_datetime(header["Valid-Until"]) < now:
        raise ValueError("İmzalı depo dizininin geçerlilik süresi dolmuş")
    if (
        url != spec["url"]
        and not header.get("Valid-Until")
        and suite.endswith(("-updates", "-security"))
        and issued < now - timedelta(days=7)
        and root != net.small(spec["url"])
    ):
        raise ValueError(
            "Aynadaki eski güncelleme dizini yayıncının güncel diziniyle uyuşmuyor"
        )
    if spec["arch"] not in header.get("Architectures", "").split():
        raise ValueError("Bu mimari depo tarafından yayımlanmıyor")
    hashes = {}
    table = re.search(r"^(SHA256|SHA512):\n((?: [^\n]*(?:\n|$))+)", text, re.M)
    if not table:
        raise ValueError("Depoda SHA-256 veya SHA-512 dosya listesi eksik")
    algorithm = table[1].lower()
    length = hashlib.new(algorithm).digest_size * 2
    for sha, size, name in re.findall(
        rf"^ ([0-9a-f]{{{length}}})\s+(\d+)\s+(\S+)$", table[2], re.M
    ):
        hashes[name] = (sha, int(size), algorithm)
    return hashes


def deb_paragraphs(stream):
    row = {}
    for raw in stream:
        if raw in (b"\n", b"\r\n"):
            if row:
                yield row
            row = {}
        elif not raw.startswith((b" ", b"\t")):
            field, _, value = raw.partition(b":")
            if field in (
                b"Package",
                b"Version",
                b"Source",
                b"Architecture",
                b"Description",
            ):
                row[field.decode()] = value.decode("utf8", "replace").strip()
    if row:
        yield row


def token(entries):
    return hashlib.sha256(repr(sorted(entries)).encode()).hexdigest()


@contextmanager
def resource(base, entry, plain=None):
    name, digest, size, algorithm = entry
    url = urljoin(base, net.relative_name(name))
    with (
        net.download(url, digest, size, kind=algorithm) as raw,
        net.unpack(
            raw, name, limit=(16 if plain is not None else 4) << 30, plain=plain
        ) as src,
    ):
        yield src


def control_index(spec, slot, base, entry, extract, plain=None):
    # Unrelated updates to Packages must not re-download an unchanged 100+ MiB
    # Contents/filelists index. Cache just the parsed SQL file ownership.
    directory = os.environ.get("GUNDEM_DATA")
    cache = None
    if directory:
        key = hashlib.sha256((spec["key"] + "\0" + slot).encode()).hexdigest()
        cache = Path(directory) / ".package-index" / (key + ".json")
        try:
            saved = json.loads(cache.read_bytes())
            if (
                saved["hash"] == entry[1]
                and saved["schema"] == 1
                and saved.get("plain") == (list(plain) if plain else None)
            ):
                return saved["owners"]
        except (OSError, ValueError, KeyError):
            pass
    owners = defaultdict(lambda: defaultdict(set))
    with resource(base, entry, plain) as src:
        extract(src, owners)
    result = {
        owner: {pg: sorted(names) for pg, names in groups.items()}
        for owner, groups in owners.items()
    }
    if cache:
        cache.parent.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=cache.parent, delete=False
        ) as f:
            tmp = Path(f.name)
        try:
            tmp.write_text(
                json.dumps(
                    dict(hash=entry[1], plain=plain, schema=1, owners=result),
                    separators=(",", ":"),
                ),
                encoding="utf-8",
            )
            tmp.replace(cache)
        finally:
            tmp.unlink(missing_ok=True)
    return result


def apt_controls(src, owners):
    for line in src:
        if b"/extension/" in line and b".control" in line:
            parts = line.strip().rsplit(None, 1)
            if len(parts) == 2:
                for owner in parts[1].decode().split(","):
                    add_control(
                        owners,
                        owner.rsplit("/", 1)[-1],
                        parts[0].decode("utf8", "replace"),
                    )


def rpm_controls(src, owners):
    for group in net.entries(src, "package", root="filelists"):
        for node in group.findall("{*}file"):
            if node.text and node.text.endswith(".control"):
                add_control(owners, group.get("pkgid"), node.text)


def collect_apt(spec, url, previous):
    hashes = apt_release(spec, url)
    base = url.rsplit("/", 1)[0] + "/"
    arch = spec["arch"]
    packages = []
    owners = set()
    suffixes = (".xz", ".gz", "")
    components = set(spec["components"])
    if spec["repo"] == "pgdg":
        components.update(
            prefix
            for key in hashes
            if (prefix := key.split("/", 1)[0]).isdigit() and int(prefix) >= 15
        )
    for comp in sorted(components):

        def select(path):
            return next((path + ext for ext in suffixes if path + ext in hashes), "")

        name = select(f"{comp}/binary-{arch}/Packages")
        if not name:
            continue
        packages.append(name)
        contents = select(f"{comp}/Contents-{arch}") or select(f"Contents-{arch}")
        if contents:
            owners.add(contents)
    if not packages:
        raise ValueError("İmzalı dizinde mimariye ait paket listesi yok")
    signed_plain = {
        n: hashes.get(n.removesuffix(".xz").removesuffix(".gz"))
        for n in packages + sorted(owners)
    }
    new = token((n, hashes[n], signed_plain[n]) for n in signed_plain)
    if new == previous:
        return new, None

    def rows():
        known = defaultdict(lambda: defaultdict(set))
        for name in sorted(owners):
            entries = control_index(
                spec,
                name,
                base,
                (name, *hashes[name]),
                apt_controls,
                signed_plain[name],
            )
            for owner, groups in entries.items():
                for pg, names in groups.items():
                    known[owner][pg].update(names)
        for name in packages:
            with resource(base, (name, *hashes[name]), signed_plain[name]) as src:
                for pkg in deb_paragraphs(src):
                    if pkg.get("Architecture") not in (arch, "all"):
                        continue
                    package = pkg["Package"]
                    source, _, revision = pkg.get("Source", package).partition(" ")
                    yield from package_rows(
                        dict(
                            package=package,
                            source_package=source,
                            version=pkg["Version"],
                            source_version=revision.strip("()") or pkg["Version"],
                            stream="",
                            description=pkg.get("Description", ""),
                            source_url=url,
                        ),
                        known.get(package),
                        spec,
                    )

    return new, rows()


def rpm_scope(spec, url, root):
    # A distributor can sign several streams with a single key. Keep a
    # recent publisher digest so an outage does not prevent using an exact mirror.
    digest = hashlib.sha256(root).hexdigest()
    folder = os.environ.get("GUNDEM_DATA")
    marker = None
    if folder:
        key = hashlib.sha256(spec["url"].encode()).hexdigest()
        marker = Path(folder) / ".package-index" / ("publisher-" + key)
        try:
            if (
                time.time() - marker.stat().st_mtime < 86400
                and marker.read_text(encoding="ascii") == digest
            ):
                return
        except OSError:
            pass
    if (
        url != spec["url"]
        and hashlib.sha256(net.small(spec["url"])).hexdigest() != digest
    ):
        raise ValueError(
            "Ayna dizini yayıncının bu depo ve mimari için sunduğu dizinle uyuşmuyor"
        )
    if marker:
        marker.parent.mkdir(exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=marker.parent, delete=False) as f:
            tmp = Path(f.name)
            f.write(digest.encode("ascii"))
        try:
            tmp.replace(marker)
        finally:
            tmp.unlink(missing_ok=True)


def rpm_release(spec, url):
    root = net.small(url)
    if spec.get("metalink"):
        meta = ET.fromstring(net.small(spec["metalink"], 2 << 20))
        hashes = {
            item.text
            for node in meta.findall(".//{*}file[@name='repomd.xml']")
            for item in node.findall("{*}verification/{*}hash[@type='sha256']")
        }
        if url != spec["url"] and url not in {
            (item.text or "").strip()
            for node in meta.findall(".//{*}file[@name='repomd.xml']")
            for item in node.findall(".//{*}url")
        }:
            raise ValueError(
                "Ayna artık bu Fedora deposunun resmî listesinde bulunmuyor"
            )
        if hashlib.sha256(root).hexdigest() not in hashes:
            raise ValueError("Fedora metalink özeti güncel depo diziniyle uyuşmuyor")
    else:
        net.verify_signature(root, spec["keyring"], net.small(url + ".asc", 65536))
        if spec.get("mirrorlist"):
            rpm_scope(spec, url, root)
    info = {}
    doc = ET.fromstring(root)
    if doc.tag.rsplit("}", 1)[-1] != "repomd":
        raise ValueError("RPM depo dizini doğrulanamadı")
    for node in doc.findall("{*}data"):
        name = node.find("{*}location").get("href")
        digest = node.find("{*}checksum")
        relative = net.relative_name(name)
        if not relative.startswith("repodata/"):
            continue
        info[node.get("type")] = (
            relative,
            digest.text,
            int(node.findtext("{*}size")),
            digest.get("type"),
        )
    return info


def evr(epoch, version, release):
    if not version or not release:
        raise ValueError("Eksik RPM sürümü")
    return (f"{epoch}:" if epoch and epoch != "0" else "") + version + "-" + release


def module_streams(src):
    names = {}
    for doc in yaml.safe_load_all(src):
        if not isinstance(doc, dict) or doc.get("document") != "modulemd":
            continue
        data = doc.get("data", {})
        if data.get("name") != "postgresql":
            continue
        stream = f"postgresql:{data['stream']}"
        for artifact in data.get("artifacts", {}).get("rpms", []):
            names[artifact] = stream
    return names


def rpm_packages(spec, base, url, info):
    known = control_index(spec, "filelists", base, info["filelists"], rpm_controls)
    streams = {}
    if "modules" in info:
        with resource(base, info["modules"]) as src:
            streams = module_streams(src)
    with resource(base, info["primary"]) as src:
        for pkg in net.entries(src, "package", root="metadata"):
            name = pkg.findtext("{*}name")
            arch = pkg.findtext("{*}arch")
            if arch != "noarch" and ARCH.get(arch) != spec["arch"]:
                continue
            digest = pkg.findtext("{*}checksum")
            source = pkg.findtext("{*}format/{*}sourcerpm") or ""
            source_name = source.rsplit("-", 2)[0]
            if digest not in known and not relevant(name) and not relevant(source_name):
                continue
            v = pkg.find("{*}version")
            version = evr(v.get("epoch"), v.get("ver"), v.get("rel"))
            nevra = f"{name}-{v.get('epoch', '0')}:{v.get('ver')}-{v.get('rel')}.{arch}"
            stream = streams.get(nevra, "")
            if ".module" in v.get("rel") and not stream:
                stream = "unknown"
            yield from package_rows(
                dict(
                    package=name,
                    source_package=source_name,
                    version=version,
                    stream=stream,
                    description=pkg.findtext("{*}summary") or "",
                    source_url=url,
                ),
                known.get(digest),
                spec,
            )


def collect_rpm(spec, url, previous):
    info = rpm_release(spec, url)
    base = url.rsplit("/repodata/", 1)[0] + "/"
    if spec["kind"] == "advisories":
        from distro_advisories import rpm_updates

        used = ["updateinfo"]
        if "updateinfo" not in info:
            raise ValueError("Depo güvenlik duyurusu dizini sağlanmadı")

        def rows():
            with resource(base, info["updateinfo"]) as src:
                yield from rpm_updates(src, spec, url)
    else:
        used = ["primary", "filelists"] + (["modules"] if "modules" in info else [])
        rows = partial(rpm_packages, spec, base, url, info)
    digest = token(
        [(k, info[k][1]) for k in used] + [("packages", spec.get("_names_hash", ""))]
    )
    return digest, None if digest == previous else rows()
