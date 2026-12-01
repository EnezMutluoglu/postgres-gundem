"""Publisher-specific extension indexes and PostgreSQL's planned release calendar."""

import hashlib
import ipaddress
import json
import re
from datetime import date
from html import unescape
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

import distro_io

DAY = 86400
WEEK = 7 * DAY
NO_STABLE_RELEASE = "github:no-stable-release"
PROJECT_MISMATCH = "github:publisher-mismatch"
PG = "https://www.postgresql.org"
MASTER = "https://master.pgxn.org"
API = "https://api.pgxn.org"
ID = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.+-]{0,149}")
MONTHS = "January February March April May June July August September October November December".split()


def public_url(value):
    if not isinstance(value, str) or len(value) > 2048:
        return False

    try:
        p = urlsplit(value)
        if (
            p.scheme != "https"
            or not p.hostname
            or p.username
            or p.password
            or p.port not in (None, 443)
        ):
            return False
        if not re.fullmatch(r"[A-Za-z0-9.-]+", p.hostname) or "." not in p.hostname:
            return False
        try:
            return ipaddress.ip_address(p.hostname).is_global
        except ValueError:
            return not p.hostname.endswith((".localhost", ".local", ".internal"))
    except ValueError:
        return False


class _Alternates(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attributes):
        if tag != "link":
            return
        attrs = dict(attributes)
        rel = (attrs.get("rel") or "").casefold().split()
        if "canonical" in rel or (
            "alternate" in rel
            and attrs.get("hreflang") in ("en", "en-US", "en-GB")
            and attrs.get("type", "text/html") == "text/html"
        ):
            if attrs.get("href"):
                self.urls.append(attrs["href"])


def core_equivalents(url):
    # PostgreSQL publishes the same release note at two stable URL schemes.
    match = re.fullmatch(
        r"https://www\.postgresql\.org/docs/(\d+)/release-(\d+)-(\d+)\.html", url
    )
    return (
        [f"{PG}/docs/release/{match[2]}.{match[3]}/"]
        if match and match[1] == match[2]
        else []
    )


def head_info(body, url):
    if not body[:200].lstrip().startswith(b"<"):
        return "", []
    head = body[:32000].split(b"</head>")[0].decode("utf-8", errors="replace")
    tag = re.search(r"<title(?:\s[^>]*)?>(.*?)</title\s*>", head, re.S | re.I)
    title = " ".join(unescape(tag[1]).split()) if tag else ""
    links = _Alternates()
    links.feed(head)
    return title, [
        value for link in links.urls if public_url(value := urljoin(url, link))
    ]


def core_document_id(url):
    path = urlsplit(url).path
    release = re.fullmatch(r"/docs/(\d+)/release-\1(?:-(\d+))?\.html", path)
    if release:
        return "release", release[1] + (("." + release[2]) if release[2] else "")
    cve = re.fullmatch(r"/(?:support/)?security/(CVE-\d{4}-\d+)/?", path)
    if cve:
        return "cve", cve[1]
    return None


def core_document_area(identity, body):
    doc = BeautifulSoup(body.decode(), "html.parser")
    kind, identifier = identity
    if kind == "release":
        area = doc.select_one("#docContent div.sect1")
        heading = area.select_one("h2") if area else None
        valid = heading and re.search(
            r"\bRelease\s+" + re.escape(identifier) + r"(?:\s*#)?$",
            heading.get_text(" ", strip=True),
        )
    else:
        area = doc.select_one("#pgContentWrap")
        valid = (
            area
            and area.select_one("table")
            and any(
                re.search(
                    r"\b" + re.escape(identifier) + r"\b", h.get_text(" ", strip=True)
                )
                for h in area.select("h1,h2")
            )
        )
    return area if valid else None


def core_identity(url, body, previous_title, endpoint=None):
    if identity := core_document_id(url):
        return core_document_area(identity, body) is not None
    endpoint = endpoint or url
    title, links = head_info(body, endpoint)
    path = urlsplit(url).path
    if url == PG + "/versions.json" and urlsplit(endpoint).path == path:
        records = json.loads(body)
        return (
            isinstance(records, list)
            and bool(records)
            and all(
                isinstance(r, dict)
                and {"major", "latestMinor", "eolDate", "supported"}.issubset(r)
                for r in records
            )
        )
    return bool(
        title
        and title == previous_title
        and (url in links or urlsplit(endpoint).path == path)
    )


def read_page(url):
    if not public_url(url):
        raise ValueError("Kaynak HTTPS adresi geçersiz")
    with distro_io.request(url, timeout=18) as response:
        final_url = response.geturl()
        body = response.read(8_000_001)
    if len(body) > 8_000_000:
        raise ValueError("Kaynak boyut sınırı aşıldı")
    return final_url, body


def read(url):
    return read_page(url)[1]


def source(key, label, url, kind, *, interval=WEEK, **args):
    return dict(key=key, label=label, url=url, kind=kind, interval=interval, **args)


def seeds():
    return [
        source(
            "roadmap",
            "PostgreSQL bakım takvimi",
            PG + "/developer/roadmap/",
            "calendar",
            interval=3600,
        ),
        source(
            "series",
            "PostgreSQL sürümleri ve destek",
            PG + "/versions.json",
            "series",
            interval=3600,
        ),
        source(
            "postgis",
            "PostGIS sürüm duyuruları",
            "https://postgis.net/news/",
            "extension",
        ),
        source(
            "pgxn-extensions",
            "PGXN eklenti dizini",
            MASTER + "/extension/",
            "extension-index",
            interval=DAY,
        ),
        source(
            "pgxn-distributions",
            "PGXN dağıtım dizini",
            MASTER + "/dist/",
            "distribution-index",
            interval=DAY,
        ),
    ]


def distrib(name):
    return source(
        "pgxn:" + name,
        "PGXN · " + name,
        API + "/dist/" + name + ".json",
        "extension",
        name=name,
        alternates=[MASTER + "/dist/" + name + ".json"],
    )


def contrib(major):
    return source(
        "contrib:" + major,
        "PostgreSQL " + major + " ile gelen modüller",
        f"{PG}/docs/{major}/contrib.html",
        "extension",
        major=int(major),
    )


def control_tree(major, latest):
    tag = "REL_" + latest.replace(".", "_")
    url = (
        "https://api.github.com/repos/postgres/postgres/git/trees/"
        + tag
        + "?recursive=1"
    )
    return source(
        "controls:" + major,
        "PostgreSQL " + major + " SQL eklentileri",
        url,
        "extension",
        major=int(major),
        tag=tag,
    )


def parse_directory(body):
    links = BeautifulSoup(body.decode(), "html.parser").select("a[href]")
    names = sorted(
        {
            link["href"][:-5]
            for link in links
            if link["href"].endswith(".json") and ID.fullmatch(link["href"][:-5])
        }
    )
    if not names:
        raise ValueError("PGXN tam dizini okunamadı")
    return names


def pgxn_records(meta, spec, url):
    if str(meta.get("name", "")).casefold() != spec["name"].casefold():
        raise ValueError("PGXN dağıtım adı doğrulanamadı")
    if not meta.get("version"):
        raise ValueError("PGXN dağıtım sürümü okunamadı")
    upstream = declared_project_repos(meta)
    requires = (meta.get("prereqs") or {}).get("runtime", {}).get("requires", {})
    compatibility = []
    for name, rule in requires.items():
        if name.lower() == "postgresql" and str(rule) not in ("", "0"):
            # A PGXN minimum is a prerequisite, not a promise for all later major releases.
            compatibility.append(
                {"range": str(rule), "relation": "prerequisite", "source": url}
            )
    dependencies = [
        f"{key} {val}".strip() if str(val) != "0" else key
        for key, val in requires.items()
        if key.lower() != "postgresql"
    ]
    rows = []
    for name, extension in (meta.get("provides") or {}).items():
        if not ID.fullmatch(name) or not isinstance(extension, dict):
            continue
        rows.append(
            dict(
                name=name,
                distribution=meta["name"],
                version=str(extension.get("version") or meta["version"]),
                release_status=meta.get("release_status", "stable"),
                description=str(
                    extension.get("abstract") or meta.get("abstract") or ""
                ),
                compatibility=compatibility,
                dependencies=dependencies,
                upstream=upstream,
                source_url=url,
                extension_kind="pgxn",
            )
        )
    return rows


def bundled(body, spec, url):
    doc = BeautifulSoup(body.decode(), "html.parser")
    records = []
    for link in doc.select(".toc > dl > dt > span > a"):
        caption = re.sub(r"^F\.\d+\.\s*", "", link.get_text(" ", strip=True))
        name, _, description = caption.partition(" — ")
        if ID.fullmatch(name):
            target = urljoin(url, link["href"])
            if urlsplit(target).netloc != urlsplit(url).netloc:
                continue
            records.append(
                dict(
                    name=name,
                    version="",
                    description=description,
                    source_url=target,
                    extension_kind="contrib",
                    compatibility=[
                        {
                            "majors": [spec["major"]],
                            "range": str(spec["major"]),
                            "source": target,
                        }
                    ],
                )
            )
    if not records:
        raise ValueError("PostgreSQL modül dizini okunamadı")
    return records


def roadmap(body):
    doc = BeautifulSoup(body.decode(), "html.parser")
    heading = next(
        (
            h
            for h in doc.select("h2")
            if h.get_text(strip=True) == "Upcoming minor releases"
        ),
        None,
    )
    dates = []
    for node in heading.find_next_siblings() if heading else ():
        if node.name in ("h1", "h2"):
            break
        for li in node.select("li"):
            match = re.fullmatch(
                r"([A-Za-z]+) (\d+)(?:st|nd|rd|th)?, (\d{4})", li.get_text(strip=True)
            )
            if match and match[1] in MONTHS:
                dates.append(
                    date(
                        int(match[3]), MONTHS.index(match[1]) + 1, int(match[2])
                    ).isoformat()
                )
    if not dates:
        raise ValueError("Resmî bakım takvimi okunamadı")
    return [{"date": d} for d in sorted(set(dates))]


def postgis(body, url):
    doc = BeautifulSoup(body.decode(), "html.parser")
    for heading in doc.select("article h1 a[href]"):
        match = re.fullmatch(r"PostGIS (\d+\.\d+\.\d+)", heading.get_text(strip=True))
        if not match:
            continue
        release = urljoin(url, heading["href"])
        if urlsplit(release).netloc != urlsplit(url).netloc:
            raise ValueError("PostGIS duyuru adresi doğrulanamadı")
        record = dict(
            name="postgis",
            version=match[1],
            description="Spatial database extension for PostgreSQL",
            source_url=release,
            extension_kind="upstream",
            release_status="stable",
            compatibility=[],
            dependencies=[],
        )
        for text in heading.find_parent("article").select("p"):
            sentence = text.get_text(" ", strip=True)
            r = re.search(r"\bPostgreSQL\s+(\d+)(?:\s*[-–]\s*)(\d+)\b", sentence, re.I)
            if r and re.search(r"requires|supports|compatible", sentence, re.I):
                record["compatibility"] = [
                    {
                        "range": r[0],
                        "min_major": int(r[1]),
                        "max_major": int(r[2]),
                        "source": release,
                    }
                ]
                required = re.search(
                    r"\brequires\s+(.+?)(?:\.(?:\s|$)|$)", sentence, re.I
                )
                if required:
                    record["dependencies"] = [required[1].strip()]
                break
        return [record]
    raise ValueError("PostGIS sürüm duyurusu okunamadı")


def project_release_url(url):
    # Existing databases also contain GitHub REST addresses for these same releases.
    match = re.fullmatch(
        r"https://(?:api\.github\.com/repos|github\.com)/([A-Za-z0-9-]+/[A-Za-z0-9_.-]+)/releases/latest",
        url,
    )
    if match and match[1].split("/")[1] not in (".", ".."):
        return f"https://github.com/{match[1]}/releases/latest"
    return None


def latest_project_release(latest):
    """Only GitHub's latest stable release redirect can establish the release tag."""
    final, body = read_page(latest)
    doc = BeautifulSoup(body.decode(), "html.parser")
    base = latest.removesuffix("/latest")
    repo = urlsplit(base).path[1:].removesuffix("/releases")
    identity = doc.select_one('head meta[name="octolytics-dimension-repository_nwo"]')
    permalink = doc.select_one('head meta[property="og:url"]')
    if (
        not identity
        or not permalink
        or not doc.select_one('head meta[name="selected-link"][value="repo_releases"]')
    ):
        raise OSError("GitHub sürüm sayfası okunamadı")
    if (
        identity.get("content", "").casefold() != repo.casefold()
        or urljoin(latest, permalink.get("content", "")) != final
    ):
        raise ValueError("GitHub sürüm sayfasının proje kimliği doğrulanamadı")
    if final.casefold() == base.casefold():
        # Confirm a rendered release list, not an outage or text in user-authored notes.
        listing = doc.select_one('main section[aria-label="Releases results"]')
        if listing:
            empty = listing.select_one(".blankslate h2")
            if (
                empty
                and not empty.find_parent(class_="markdown-body")
                and empty.get_text(strip=True).replace("’", "'")
                == "There aren't any releases here"
            ):
                return None
            for label in listing.select(".Label"):
                if (
                    label.get_text(strip=True) == "Pre-release"
                    and not label.find_parent(class_="markdown-body")
                ):
                    return None
        raise OSError("GitHub sürüm listesi okunamadı")
    path = urlsplit(final)
    prefix = base + "/tag/"
    tag = unquote(final[len(prefix) :])
    if (
        final[: len(prefix)].casefold() != prefix.casefold()
        or not tag
        or path.query
        or path.fragment
        or any(part in ("", ".", "..") for part in tag.split("/"))
        or "\\" in tag
        or not tag.isprintable()
    ):
        raise ValueError("GitHub kararlı sürümünün proje kimliği doğrulanamadı")
    heading = doc.select_one("main h1")
    if not heading or not any(
        a.get_text(strip=True) == "Latest"
        and urljoin(final, a["href"]).casefold() == latest.casefold()
        for a in heading.parent.select("a[href]")
    ):
        raise OSError("GitHub kararlı sürüm işareti doğrulanamadı")
    notes = doc.select_one('main [data-test-selector="body-content"].markdown-body')
    return final, tag, notes.get_text("\n", strip=True) if notes else ""


def project_record(name, release, tag, body):
    match = re.search(
        r"(?im)^\s*(?:[-*]\s*)?(?:supports?|compatible with|tested (?:with|on))\s+PostgreSQL\s+"
        r"(\d+)\s*(?:[-–]|through|to)\s*(\d+)\b",
        body,
    )
    evidence = (
        [
            {
                "min_major": int(match[1]),
                "max_major": int(match[2]),
                "range": match[0].strip(),
                "source": release,
            }
        ]
        if match
        else []
    )
    # A project tag denotes a release of the project; it may bundle several extension versions.
    return [
        {
            "name": name,
            "project_version": tag,
            "version": "",
            "source_url": release,
            "compatibility": evidence,
            "extension_kind": "project",
        }
    ]


def pgxn_path(spec):
    key = spec["key"]
    if key == "pgxn-extensions":
        return "/extension/"
    if key == "pgxn-distributions":
        return "/dist/"
    if key.startswith("pgxn:") and ID.fullmatch(key[5:]) and spec["name"] == key[5:]:
        return "/dist/" + key[5:] + ".json"
    raise ValueError("PGXN kaynak kimliği doğrulanamadı")


def pgxn_snapshot(spec, url):
    body = read(url)
    digest = hashlib.sha256(body)
    data = body
    if spec["key"].startswith("pgxn:"):
        meta = json.loads(body)
        if not meta.get("version"):
            # The master and its static mirrors put release metadata in a second file.
            releases = meta.get("releases", {})
            versions = (
                releases.get("stable")
                or releases.get("testing")
                or releases.get("unstable")
                or []
            )
            if (
                meta.get("name", "").casefold() != spec["name"].casefold()
                or not versions
            ):
                raise ValueError("PGXN dağıtımı veya sürümü uyuşmuyor")
            version = versions[0]["version"]
            if not ID.fullmatch(version):
                raise ValueError("PGXN sürümü geçersiz")
            url = url[:-5] + "/" + version + "/META.json"
            body = read(url)
            digest = hashlib.sha256(digest.digest() + hashlib.sha256(body).digest())
            meta = json.loads(body)
            if meta.get("version") != version:
                raise ValueError("PGXN sürüm kaydı dağıtım diziniyle uyuşmuyor")
        data = meta
    return digest.hexdigest(), url, data


def pgxn_rows(spec, url, data):
    if spec["key"].startswith("pgxn:"):
        return pgxn_records(data, spec, url)
    return [
        {"name": n, "source_url": url, "extension_kind": "index"}
        for n in parse_directory(data)
    ]


def collect_verified_mirror(spec, url, previous=None, trusted_token=None):
    digest, source, data = pgxn_snapshot(spec, url)
    token = "pgxn-sha256:" + digest
    if token != trusted_token:
        path = pgxn_path(spec)
        compared = False
        for root in (MASTER, API):
            origin = root + path
            if origin == url:
                continue
            try:
                expected, _, _ = pgxn_snapshot(spec, origin)
            except (OSError, ValueError):
                continue
            compared = True
            if digest == expected:
                break
        else:
            if not compared:
                raise OSError("PGXN yayıncı kopyasına şu anda erişilemiyor")
            raise ValueError("PGXN aynasındaki kayıt yayıncı kopyasıyla doğrulanamadı")
    return token, None if token == previous else pgxn_rows(spec, source, data)


def collect(spec, url, previous=None):
    key = spec["key"]
    if key.startswith("pgxn"):
        path = pgxn_path(spec)
        digest, source, data = pgxn_snapshot(spec, url)
        token = (
            "pgxn-sha256:" + digest if url in (MASTER + path, API + path) else digest
        )
        return token, None if token == previous else pgxn_rows(spec, source, data)
    if key.startswith("project:"):
        latest = project_release_url(url)
        if not latest:
            raise ValueError("GitHub proje sürümü adresi doğrulanamadı")
        rows = []
        token = NO_STABLE_RELEASE
        try:
            verify_project_publisher(spec["name"], latest)
        except ProjectMismatch:
            token = PROJECT_MISMATCH
        else:
            if release := latest_project_release(latest):
                rows = project_record(spec["name"], *release)
                token = hashlib.sha256(json.dumps(rows).encode()).hexdigest()
        return token, None if token == previous else rows
    body = read(url)
    token = hashlib.sha256(body).hexdigest()
    if token == previous:
        return token, None
    if key == "roadmap":
        rows = roadmap(body)
    elif key == "series":
        rows = []
        for r in json.loads(body):
            major = str(r["major"])
            if (
                major.isdecimal()
                and int(major) >= 15
                and r.get("relDate")
                and r.get("eolDate")
            ):
                rows.append(
                    {
                        "major": major,
                        "latest": f"{major}.{r['latestMinor']}",
                        "eol": date.fromisoformat(r["eolDate"]).isoformat(),
                        "supported": bool(r["supported"]),
                        "released": r["relDate"],
                    }
                )
        if not rows:
            raise ValueError("PostgreSQL ana sürüm bilgileri eksik")
    elif key == "postgis":
        rows = postgis(body, url)
    elif key.startswith("controls:"):
        tree = json.loads(body)
        if tree.get("truncated"):
            raise ValueError("PostgreSQL kaynak ağacı eksik döndü")
        rows = []
        for entry in tree["tree"]:
            m = re.fullmatch(
                r"(?:contrib|src/pl)/.+/([\w-]+)\.control(?:\.in)?", entry["path"]
            )
            if m and entry["type"] == "blob":
                link = f"https://github.com/postgres/postgres/blob/{spec['tag']}/{entry['path']}"
                rows.append(
                    {
                        "name": m[1],
                        "source_url": link,
                        "extension_kind": "sql",
                        "compatibility": [
                            {
                                "majors": [spec["major"]],
                                "range": str(spec["major"]),
                                "source": link,
                            }
                        ],
                    }
                )
        if not rows:
            raise ValueError("PostgreSQL SQL eklenti denetim dosyaları bulunamadı")
    elif key.startswith("contrib:"):
        rows = bundled(body, spec, url)
    else:
        raise ValueError("Katalog kaynağı tanınmadı")
    return token, rows


def discover(spec, cache=None):
    if not spec["key"].startswith("pgxn"):
        return []
    if cache is None:
        cache = {}
    if "pgxn-directory" not in cache:
        for root in (MASTER, API):
            directory = root + "/meta/mirrors.json"
            try:
                mirrors = json.loads(read(directory))
                if not isinstance(mirrors, list):
                    continue
                roots = [
                    m["uri"].rstrip("/") + "/"
                    for m in mirrors
                    if isinstance(m, dict) and public_url(m.get("uri"))
                ]
            except (ValueError, OSError):
                continue
            cache["pgxn-directory"] = directory, roots
            break
        else:
            cache["pgxn-directory"] = None
    if cache["pgxn-directory"] is None:
        raise OSError("PGXN ayna dizinine şu anda erişilemiyor")
    directory, roots = cache["pgxn-directory"]
    relative = pgxn_path(spec).lstrip("/")
    return [(urljoin(root, relative), directory) for root in roots]


def github_repository(value):
    if not isinstance(value, str):
        return None
    match = re.fullmatch(
        r"(?:https|git)://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?",
        value,
    )
    if match and match[2] not in (".", ".."):
        return f"https://github.com/{match[1]}/{match[2]}".lower()
    return None


def declared_project_repos(meta):
    repository = (meta.get("resources") or {}).get("repository")
    if not isinstance(repository, dict):
        return []
    return list(
        dict.fromkeys(
            url
            for field in ("web", "url")
            if (url := github_repository(repository.get(field)))
        )
    )


class ProjectMismatch(ValueError):
    """The publisher identifies a different project; any existing facts must be retired."""


def verify_project_publisher(name, latest, *, proof_dist=None):
    if not ID.fullmatch(name):
        raise ValueError("PGXN eklenti adı doğrulanamadı")
    owner = json.loads(read(f"{API}/extension/{name.lower()}.json"))
    channels = ("stable",) if proof_dist is not None else ("stable", "testing", "unstable")
    channel = next((value for value in channels if owner.get(value)), "stable")
    dist = (owner.get(channel) or {}).get("dist") or ""
    if owner.get("extension", "").casefold() != name.casefold() or not ID.fullmatch(
        dist
    ):
        raise ValueError("Eklentinin PGXN dağıtım sahipliği doğrulanamadı")
    if proof_dist is not None and dist.casefold() != proof_dist.casefold():
        raise ProjectMismatch("Eklentinin PGXN dağıtım sahipliği doğrulanamadı")
    meta = json.loads(read(f"{API}/dist/{dist.lower()}.json"))
    members = {k.casefold(): v for k, v in (meta.get("provides") or {}).items()}
    if (
        meta.get("name", "").casefold() != dist.casefold()
        or meta.get("release_status") != channel
        or not meta.get("version")
        or not members
    ):
        raise ValueError("PGXN dağıtım kaydı doğrulanamadı")
    if name.casefold() not in members:
        raise ProjectMismatch("PGXN dağıtımı bu eklentiyi içermiyor")
    if not isinstance(members[name.casefold()], dict):
        raise ValueError("PGXN eklenti kaydı okunamadı")
    declared = declared_project_repos(meta)
    if not declared:
        raise ValueError("PGXN yayıncısının GitHub deposu doğrulanamadı")
    if latest.removesuffix("/releases/latest").lower() not in declared:
        raise ProjectMismatch(
            "GitHub deposu PGXN yayıncısının bildirdiği depoyla uyuşmuyor"
        )


def verify_core_document(spec, url, evidence):
    primary = spec["url"]
    if (
        spec["key"] != "core:" + primary
        or evidence != primary
        or url == primary
        or any(
            not public_url(u) or urlsplit(u).netloc != "www.postgresql.org"
            for u in (primary, url)
        )
    ):
        raise ValueError("PostgreSQL belgesi için resmî yayıncı bağlantısı gerekiyor")
    identity = core_document_id(primary)
    if not identity:
        raise ValueError(
            "Bu PostgreSQL belgesinin yayın kimliği otomatik doğrulanamıyor"
        )
    source = read(primary)
    _, links = head_info(source, primary)
    if url not in links:
        raise ValueError("PostgreSQL yayıncısı bu eşdeğer belgeyi bildirmedi")
    other = read(url)
    sections = []
    for body in (source, other):
        area = core_document_area(identity, body)
        if area is None:
            raise ValueError("PostgreSQL belgesinin sürümü veya CVE kimliği uyuşmuyor")
        # Navigation and head metadata may differ. Keep links, instructions and verbatim SQL intact.
        sections.append(area.encode())
    if sections[0] != sections[1]:
        raise ValueError("Resmî belgenin içeriği eşdeğer adreste farklı")
    return "PostgreSQL yayıncısının bağlantısı, belge kimliği ve kaynak içeriği doğrulandı."


def verify_candidate(spec, url, evidence, cache=None):
    key = spec["key"]
    if key.startswith("core:"):
        return verify_core_document(spec, url, evidence)
    if key.startswith("pgxn"):
        if (url, evidence) not in discover(spec, cache):
            raise ValueError("Ayna adresi güncel PGXN listesinde doğrulanamadı")
        collect_verified_mirror(spec, url)
        return "Resmî PGXN ayna listesi ve yayıncı kaydının SHA-256 özeti doğrulandı."
    if not key.startswith("project:") or not ID.fullmatch(key[8:]):
        raise ValueError("Bu kaynak için bağımsız doğrulama gerekiyor")
    name = key[8:]
    # Derive the canonical URLs independently. A link in a project homepage is not ownership evidence.
    proof = re.fullmatch(
        r"https://(?:api|master)\.pgxn\.org/dist/([\w+.-]+)(?:\.json|/[\w+.-]+/META\.json)",
        evidence,
        re.ASCII,
    )
    if not proof or not ID.fullmatch(proof[1]):
        raise ValueError("PGXN dağıtım kaydı doğrulanamadı")
    latest = project_release_url(url)
    if not latest:
        raise ValueError("GitHub proje sürümü adresi doğrulanamadı")
    verify_project_publisher(name, latest, proof_dist=proof[1])
    # Keep only small successful release identities; several SQL extensions often share a repository.
    known = (cache or {}).get("pgxn-project-releases", {})
    if latest not in known:
        if latest_project_release(latest) is None:
            raise ValueError(
                "Bu GitHub projesinde henüz yayımlanmış kararlı sürüm yok."
            )
        if cache is not None:
            known = cache.setdefault("pgxn-project-releases", {})
            if len(known) >= 128:
                known.pop(next(iter(known)))
            known[latest] = True
    return "PGXN eklenti sahipliği, yayıncının bildirdiği depo ve GitHub kararlı sürümü doğrulandı."
