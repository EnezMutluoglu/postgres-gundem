"""Publisher-specific extension indexes and PostgreSQL's planned release calendar."""

import hashlib
import ipaddress
import json
import re
import socket
from datetime import date
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from bs4 import BeautifulSoup

DAY = 86400
WEEK = 7 * DAY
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


def core_identity(url, body, previous_title, endpoint=None):
    if core_equivalents(url):
        doc = BeautifulSoup(body.decode(), "html.parser")
        version = re.search(r"release-(\d+)-(\d+)", url)
        heading = doc.select_one("#docContent div.sect1 h2")
        return heading and re.search(
            r"\bRelease\s+" + version[1] + r"\." + version[2] + r"(?:\s*#)?$",
            heading.get_text(" ", strip=True),
        )
    endpoint = endpoint or url
    title, links = head_info(body, endpoint)
    path = urlsplit(url).path
    if match := re.search(r"/(CVE-\d{4}-\d+)/?$", path):
        doc = BeautifulSoup(body.decode(), "html.parser")
        identity = any(
            match[1] in h.get_text(" ", strip=True)
            for h in doc.select("#pgContentWrap h1,#pgContentWrap h2")
        )
        return identity and bool(doc.select_one("#pgContentWrap table"))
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


def read(url):
    if not public_url(url):
        raise ValueError("Kaynak HTTPS adresi geçersiz")
    origin = urlsplit(url).netloc
    addresses = socket.getaddrinfo(urlsplit(url).hostname, 443, type=socket.SOCK_STREAM)
    if not addresses or any(
        not ipaddress.ip_address(a[4][0]).is_global for a in addresses
    ):
        raise ValueError("Kaynak genel ağ adresi değil")

    class Redirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not public_url(newurl) or urlsplit(newurl).netloc != origin:
                raise ValueError("Başka kaynağa yönlendirme onaylanmadı")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    req = Request(
        url,
        headers={
            "User-Agent": "PostgresGundem/1.3 (+https://github.com/EnezMutluoglu/postgres-gundem)"
        },
    )
    with build_opener(Redirect()).open(req, timeout=18) as response:
        body = response.read(8_000_001)
    if len(body) > 8_000_000:
        raise ValueError("Kaynak boyut sınırı aşıldı")
    return body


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
        ),
        source(
            "pgxn-distributions",
            "PGXN dağıtım dizini",
            MASTER + "/dist/",
            "distribution-index",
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
        # A plain PGXN mirror serves a version list at dist/foo.json, unlike its API.
        releases = meta.get("releases", {})
        versions = (
            releases.get("stable")
            or releases.get("testing")
            or releases.get("unstable")
            or []
        )
        if not versions or not ID.fullmatch(versions[0]["version"]):
            raise ValueError("PGXN dağıtım sürümü okunamadı")
        url = url[:-5] + "/" + versions[0]["version"] + "/META.json"
        meta = json.loads(read(url))
        if str(meta.get("name", "")).casefold() != spec["name"].casefold():
            raise ValueError("PGXN sürüm kaydı doğrulanamadı")
    resources = meta.get("resources") or {}
    homepage = resources.get("homepage", "")
    repo = resources.get("repository", {})
    upstream = [
        u
        for u in (homepage, repo.get("web") if isinstance(repo, dict) else None)
        if public_url(u)
    ]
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


def project_record(data, spec, url):
    if (
        data.get("draft")
        or data.get("prerelease")
        or not data.get("published_at")
        or not data.get("tag_name")
    ):
        raise ValueError("Yayımlanmış proje sürümü bulunamadı")
    release = data.get("html_url")
    path = urlsplit(url).path.split("/")
    if not public_url(release) or not release.lower().startswith(
        f"https://github.com/{path[2]}/{path[3]}/releases/tag/".lower()
    ):
        raise ValueError("Proje ve sürüm adresi eşleşmedi")
    body = data.get("body") or ""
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
            "name": spec["name"],
            "project_version": str(data["tag_name"]),
            "version": "",
            "source_url": release,
            "compatibility": evidence,
            "extension_kind": "project",
        }
    ]


def collect(spec, url, previous=None):
    body = read(url)
    token = hashlib.sha256(body).hexdigest()
    if token == previous:
        return token, None
    key = spec["key"]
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
    elif key in ("pgxn-extensions", "pgxn-distributions"):
        rows = [
            {"name": n, "source_url": url, "extension_kind": "index"}
            for n in parse_directory(body)
        ]
    elif key == "postgis":
        rows = postgis(body, url)
    elif key.startswith("project:"):
        rows = project_record(json.loads(body), spec, url)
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
        rows = pgxn_records(json.loads(body), spec, url)
    return token, rows


def discover(spec):
    if not spec["key"].startswith("pgxn"):
        return []
    directory = MASTER + "/meta/mirrors.json"
    try:
        mirrors = json.loads(read(directory))
    except (ValueError, OSError):
        directory = API + "/meta/mirrors.json"
        mirrors = json.loads(read(directory))
    relative = urlsplit(spec["url"]).path.lstrip("/")
    return [
        (urljoin(entry["uri"].rstrip("/") + "/", relative), directory)
        for entry in mirrors
        if public_url(entry.get("uri"))
    ]
