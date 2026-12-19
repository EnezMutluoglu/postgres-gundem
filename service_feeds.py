"""High-severity NVD records for PostgreSQL companion services."""

import json
import logging
import re
import time
from http.client import HTTPException

from bs4 import BeautifulSoup

import distro_io
import feeds

API = "https://services.nvd.nist.gov/rest/json/cves/2.0?keywordSearch="
PRODUCTS = {
    "Patroni": {"patroni", "zalando"},
    "etcd": {"etcd", "etcd-io", "redhat"},
    "HAProxy": {"haproxy", "haproxy technologies"},
    "PgBouncer": {"pgbouncer", "pgbouncer_project"},
    "Keepalived": {"keepalived", "acassen"},
    "pgBackRest": {"pgbackrest"},
    "pgBadger": {"pgbadger", "darold"},
}
PGBOUNCER_CNA = "f86ef6dc-4d3a-42ad-8f28-e6d5547a5007"
PGBOUNCER_LOG = "https://www.pgbouncer.org/changelog.html"
BOUNDS = {
    "versionStartIncluding": "≥ ",
    "versionStartExcluding": "> ",
    "versionEndIncluding": "≤ ",
    "versionEndExcluding": "< ",
}
VERSION = r"[0-9]{1,6}(?:\.[0-9]{1,6}){0,3}"
VERSION_LIST = rf"{VERSION}(?:, {VERSION})*(?:,? and {VERSION})?"
FIXES = re.compile(
    rf"(?:This issue is fixed in versions|The fixed versions are) {VERSION_LIST}\."
    rf"|Versions {VERSION_LIST} contain a patch\."
)

# Published branch fixes override only the reviewed NVD revisions. Some CPEs
# include the fixed release or treat older patched branches as vulnerable.
HAPROXY = "https://www.haproxy.com/blog/"
REDHAT = "https://bugzilla.redhat.com/show_bug.cgi?id="
AUGUST_FIXES = ("2.0.33", "2.2.31", "2.4.24", "2.6.15", "2.7.10", "2.8.2")
HAPROXY_BRANCHES = {
    "CVE-2018-14645": (
        "2026-06-17T01:41:21.767",
        REDHAT + "1630048",
        ("1.8.14",),
        (),
    ),
    "CVE-2020-11100": (
        "2026-06-17T02:49:02.930",
        HAPROXY + "haproxy-1-8-http-2-hpack-decoder-vulnerability-fixed",
        ("1.8.25", "1.9.15", "2.0.14", "2.1.4"),
        (),
    ),
    "CVE-2021-40346": (
        "2026-06-17T04:06:46.193",
        HAPROXY + "september-2021-duplicate-content-length-header-fixed",
        ("2.0.25", "2.2.17", "2.3.14", "2.4.4"),
        (),
    ),
    "CVE-2023-0836": (
        "2026-06-17T05:26:25.163",
        REDHAT + "2180746",
        ("2.2.27", "2.4.21", "2.5.11", "2.6.8", "2.7.1"),
        ("2.1", "2.3"),
    ),
    "CVE-2023-25725": (
        "2026-06-17T05:41:49.183",
        HAPROXY + "february-2023-header-parser-fixed",
        ("2.0.31", "2.2.29", "2.4.22", "2.5.12", "2.6.9", "2.7.3"),
        ("2.1", "2.3"),
    ),
    "CVE-2023-40225": (
        "2026-06-17T06:16:49.587",
        HAPROXY
        + "august-2023-cve-2023-40225-empty-content-length-header-vulnerability-fixed",
        AUGUST_FIXES,
        ("2.1", "2.3", "2.5"),
    ),
    "CVE-2023-45539": (
        "2026-06-17T06:28:48.303",
        HAPROXY
        + "december-2023-cve-2023-45539-haproxy-accepts-as-part-of-the-uri-component-fixed",
        AUGUST_FIXES,
        ("2.1", "2.3", "2.5"),
    ),
    "CVE-2024-45506": (
        "2026-06-17T07:54:20.280",
        HAPROXY + "cve-2024-45506",
        ("2.9.10", "3.0.4"),
        (),
    ),
}
ETCD_ADVISORY = "https://github.com/etcd-io/etcd/security/advisories/"
ETCD_FIXES = {
    "CVE-2018-16886": (REDHAT + "1651034", ("3.2.26", "3.3.11")),
    "CVE-2020-15113": (ETCD_ADVISORY + "GHSA-chh6-ppwq-jh92", ("3.3.23", "3.4.10")),
    "CVE-2020-15114": (ETCD_ADVISORY + "GHSA-2xhq-gv6c-p224", ("3.3.23", "3.4.10")),
    "CVE-2020-15115": (ETCD_ADVISORY + "GHSA-4993-m7g5-r9hh", ("3.3.23", "3.4.10")),
}


def cpe_ranges(service, configurations):
    # An AND, negation or platform qualifier cannot be reduced to a version test.
    for config in configurations:
        if config.get("negate") or config.get("operator", "OR") != "OR":
            continue
        for node in config["nodes"]:
            if node.get("negate") or node["operator"] != "OR":
                continue
            for match in node["cpeMatch"]:
                parts = match["criteria"].split(":")
                if (
                    match["vulnerable"] is not True
                    or len(parts) != 13
                    or parts[:3] != ["cpe", "2.3", "a"]
                    or parts[3] not in PRODUCTS[service]
                    or parts[4] != service.lower()
                    or any(p not in ("*", "-") for p in parts[6:])
                ):
                    continue
                bounds = {k: match[k] for k in BOUNDS if k in match}
                if parts[5] == "*":
                    yield bounds
                elif not bounds:
                    yield {"version": parts[5]}


def cna_ranges(service, cve):
    for source in cve.get("affected", []):
        if source["source"] != cve["sourceIdentifier"]:
            continue
        for product in source["affectedData"]:
            vendor = product.get("vendor", "").casefold()
            name = product.get("product", "").casefold()
            if (
                service == "PgBouncer"
                and vendor == "n/a"
                and source["source"] == PGBOUNCER_CNA
            ):
                vendor = "pgbouncer"
            if vendor == "haproxy technologies" and name == "haproxy community edition":
                name = "haproxy"
            if vendor not in PRODUCTS[service] or name != service.lower():
                continue
            for row in product.get("versions", []):
                if row["status"] != "affected" or row.get("changes"):
                    continue
                start = row["version"]
                if "lessThan" in row or "lessThanOrEqual" in row:
                    bounds = {} if start == "0" else {"versionStartIncluding": start}
                    if "lessThan" in row:
                        bounds["versionEndExcluding"] = row["lessThan"]
                    else:
                        bounds["versionEndIncluding"] = row["lessThanOrEqual"]
                    yield bounds, product.get("defaultStatus") == "unaffected"
                elif interval := re.fullmatch(
                    rf"(?:>=\s*({VERSION})(?:-alpha\.\d+)?,\s*)?<\s*({VERSION})", start
                ):
                    # Compare stable releases only, including the first final release after alpha.
                    bounds = {"versionEndExcluding": interval[2]}
                    if interval[1]:
                        bounds["versionStartIncluding"] = interval[1]
                    yield bounds, False
                else:
                    yield {"version": start}, False


def version_key(version):
    return tuple(map(int, version.split(".")))


def haproxy_branches(fixes, unsupported):
    rows = []
    for fixed in fixes:
        start = fixed.rsplit(".", 1)[0] + ".0"
        rows.append(
            {
                "affected": f"≥ {start} ve < {fixed}",
                "versionStartIncluding": start,
                "versionEndExcluding": fixed,
                "fixed": fixed,
            }
        )
    for branch in unsupported:
        major, minor = version_key(branch)
        rows.append(
            {
                "affected": branch + ".x",
                "versionStartIncluding": branch + ".0",
                "versionEndExcluding": f"{major}.{minor + 1}.0",
                "fixed": "",
            }
        )
    return sorted(rows, key=lambda r: version_key(r["versionStartIncluding"]))


def matrix(service, cve, text):
    cna = list(cna_ranges(service, cve))
    configs = cve.get("configurations")
    ranges = cpe_ranges(service, configs) if configs else (r for r, _ in cna)
    fixes = set()
    for sentence in re.split(r"(?<=\.)\s+", text):
        if FIXES.fullmatch(sentence):
            fixes.update(re.findall(VERSION, sentence))
    rows = []
    for bounds in ranges:
        # Some CPEs omit a lower bound specified by the CNA for this release branch.
        if len(bounds) == 1 and any(k.startswith("versionEnd") for k in bounds):
            matches = [r for r, _ in cna if bounds.items() <= r.items()]
            if len(matches) == 1:
                bounds = matches[0]
        if not bounds or not all(re.fullmatch(VERSION, v) for v in bounds.values()):
            continue
        starts = [v for k, v in bounds.items() if k.startswith("versionStart")]
        ends = [v for k, v in bounds.items() if k.startswith("versionEnd")]
        if len(starts) > 1 or len(ends) > 1:
            continue
        if starts and ends:
            low, high = version_key(starts[0]), version_key(ends[0])
            if (
                low > high
                or low == high
                and any(k.endswith("Excluding") for k in bounds)
            ):
                continue
        affected = bounds.get("version") or " ve ".join(
            op + bounds[k] for k, op in BOUNDS.items() if k in bounds
        )
        # A CPE exclusion alone is not evidence of a patched release.
        end = bounds.get("versionEndExcluding", "")
        fixed = end if end in fixes or (bounds, True) in cna else ""
        row = dict(affected=affected, fixed=fixed, **bounds)
        if row not in rows:
            rows.append(row)
    return rows


def advisory(service, cve):
    if cve["vulnStatus"].casefold() in ("rejected", "reject", "withdrawn") or any(
        "disputed" in entry["tags"] for entry in cve.get("cveTags", [])
    ):
        return
    metrics = [
        entry
        for key in ("cvssMetricV40", "cvssMetricV31", "cvssMetricV30")
        for entry in cve.get("metrics", {}).get(key, [])
    ]
    if not metrics:
        return
    metric = max(metrics, key=lambda m: m["type"] == "Primary")["cvssData"]
    score = metric["baseScore"]
    if not 7 <= score <= 10:
        return
    text = next((s["value"] for s in cve["descriptions"] if s["lang"] == "en"), "")
    text = feeds.compact(text)
    if not (versions := matrix(service, cve, text)):
        return
    key = cve["id"]
    date = feeds.source_day(cve["published"])
    if not text or not date or not re.fullmatch(r"CVE-[0-9]{4}-[0-9]{4,}", key):
        raise ValueError("NVD kaydının kimliği, özeti veya tarihi okunamadı")
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z])", text, maxsplit=2)
    if len(parts) > 1 and parts[0].startswith("etcd is a "):
        title = parts[1]
    elif parts[0].startswith("In etcd before versions"):
        title = " ".join(parts)
    else:
        title = " ".join(parts[:2]) if len(parts[0]) < 100 else parts[0]
    pr = re.search(r"/PR:([NLH])(?:/|$)", metric.get("vectorString", ""))
    record = {
        "id": key,
        "date": date,
        "title": title[:500],
        "score": score,
        "pr": pr[1] if pr else "",
        "url": "https://nvd.nist.gov/vuln/detail/" + key,
        "matrix": versions,
    }
    if service == "HAProxy" and key in HAPROXY_BRANCHES:
        revision, url, fixes, unsupported = HAPROXY_BRANCHES[key]
        if revision == cve.get("lastModified"):
            record["matrix"] = haproxy_branches(fixes, unsupported)
            record["fix_url"] = url
    elif (
        service == "HAProxy"
        and key == "CVE-2022-0711"
        and cve.get("lastModified") == "2026-06-17T04:21:06.570"
    ):
        versions.extend(haproxy_branches(("2.5.2",), ()))
        record["fix_url"] = REDHAT + "2053666"
    elif service == "etcd" and key in ETCD_FIXES:
        url, fixes = ETCD_FIXES[key]
        for row in versions:
            if row.get("versionEndExcluding") in fixes:
                row["fixed"] = row["versionEndExcluding"]
                record["fix_url"] = url
    return record


def pgbouncer_fixes(rows):
    try:
        doc = BeautifulSoup(distro_io.small(PGBOUNCER_LOG).decode(), "html.parser")
    except (OSError, ValueError, HTTPException):
        logging.getLogger(__name__).warning(
            "PgBouncer sürüm notları alınamadı, NVD kayıtları korunuyor"
        )
        return
    for header in doc.select("p > strong"):
        release = re.match(
            r"\d{4}-\d\d-\d\d - PgBouncer ([0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}) - ",
            feeds.compact(header.text),
        )
        notes = header.parent.find_next_sibling()
        security_release = (
            notes
            and notes.text.strip() == "This is a minor release with a security fix."
        )
        if security_release:
            notes = notes.find_next_sibling()
        if not release or not notes or notes.name != "ul":
            continue
        version = release[1]
        for entry in notes.select("li"):
            text = feeds.compact(feeds.clean(entry))
            # Later fixes sometimes mention an earlier CVE in the explanation.
            fix = re.match(r"Fix (CVE-\d{4}-\d{4,}):", text)
            if not fix and (text.startswith("[SECURITY]") or security_release):
                fix = re.search(r"\(?(CVE-\d{4}-\d{4,})\)?$", text)
            row = rows.get(fix[1]) if fix else None
            if not row or len(row["matrix"]) != 1:
                continue
            bounds = row["matrix"][0]
            last = bounds.get("versionEndIncluding") or bounds.get("version")
            if last and version_key(last) < version_key(version):
                since = re.search(
                    rf"This bug has existed since SCRAM support was added in PgBouncer ({VERSION})\.",
                    text,
                )
                if (
                    since
                    and version_key(since[1]) <= version_key(last)
                    and not any(k.startswith("versionStart") for k in bounds)
                ):
                    bounds["versionStartIncluding"] = since[1]
                    bounds["affected"] = f"≥ {since[1]} ve ≤ {last}"
            elif version != bounds.get("versionEndExcluding"):
                continue
            bounds["fixed"] = version
            row["fix_url"] = PGBOUNCER_LOG


def collect(service):
    if service not in PRODUCTS:
        raise ValueError("Bilinmeyen servis")
    url = API + service.lower()
    start = 0
    total = None
    rows = {}
    for _ in range(10):
        if start:
            time.sleep(6)
        page = json.loads(
            distro_io.small(url + (f"&startIndex={start}" if start else ""))
        )
        items = page["vulnerabilities"]
        if total is None:
            total = page["totalResults"]
        if (
            page["format"] != "NVD_CVE"
            or page["version"] != "2.0"
            or page["startIndex"] != start
            or not isinstance(items, list)
            or total != page["totalResults"]
            or start + len(items) > total
            or (not items and total)
        ):
            raise ValueError("NVD sayfası doğrulanamadı")
        for item in items:
            if row := advisory(service, item["cve"]):
                rows[row["id"]] = row
        start += len(items)
        if start == total:
            if service == "PgBouncer" and rows:
                pgbouncer_fixes(rows)
            return list(rows.values())
    raise ValueError("NVD sayfa sınırı aşıldı")
