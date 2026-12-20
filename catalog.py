"""Durable catalog of publisher evidence; a single background worker owns collection."""

import hashlib
import json
import logging
import re
import tempfile
import threading
import time
from uuid import uuid4
from datetime import date
from http.client import HTTPException
from urllib.error import HTTPError
from urllib.parse import urlsplit

from flask import abort, jsonify, request

import catalog_feeds as feeds
import distro_sources as distro

TRUSTED = "(status='approved' OR (status='auto' AND verified>?))"

SCHEMA = """
CREATE TABLE IF NOT EXISTS catalog_sources(
 key TEXT PRIMARY KEY,spec TEXT NOT NULL,url TEXT NOT NULL,active_url TEXT,
 token TEXT,retrieved INTEGER,error TEXT,primary_error TEXT,next_check INTEGER NOT NULL DEFAULT 0,failures INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS catalog_due ON catalog_sources(next_check,key);
CREATE TABLE IF NOT EXISTS catalog_rotation(bucket TEXT PRIMARY KEY,served INTEGER NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS catalog_package_names(name TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS catalog_candidates(
 id INTEGER PRIMARY KEY,key TEXT NOT NULL,url TEXT NOT NULL,evidence TEXT NOT NULL,status TEXT NOT NULL DEFAULT 'pending',
 UNIQUE(key,url));
CREATE TABLE IF NOT EXISTS catalog_discovery(
 id INTEGER PRIMARY KEY CHECK(id=1),last INTEGER,next INTEGER NOT NULL DEFAULT 0,
 owner TEXT,lease INTEGER NOT NULL DEFAULT 0,errors INTEGER NOT NULL DEFAULT 0,project_due INTEGER NOT NULL DEFAULT 0);
INSERT OR IGNORE INTO catalog_discovery(id) VALUES(1);
CREATE TABLE IF NOT EXISTS catalog_facts(
 id INTEGER PRIMARY KEY,key TEXT NOT NULL,digest TEXT NOT NULL,data TEXT NOT NULL,UNIQUE(key,digest));
CREATE TABLE IF NOT EXISTS catalog_scope(
 id INTEGER PRIMARY KEY,distro TEXT NOT NULL,release TEXT NOT NULL,repo TEXT NOT NULL,arch TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS catalog_platform ON catalog_scope(distro,release,repo,arch);
CREATE TABLE IF NOT EXISTS catalog_current(
 key TEXT NOT NULL,id INTEGER NOT NULL UNIQUE,PRIMARY KEY(key,id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS catalog_names(
 name TEXT NOT NULL COLLATE NOCASE,id INTEGER NOT NULL,PRIMARY KEY(name,id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS catalog_revisions(id INTEGER PRIMARY KEY,key TEXT NOT NULL,observed INTEGER NOT NULL,endpoint TEXT NOT NULL,token TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS catalog_changes(revision INTEGER NOT NULL,id INTEGER NOT NULL,added INTEGER NOT NULL,PRIMARY KEY(revision,id)) WITHOUT ROWID;
"""


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def add_source(con, spec):
    con.execute(
        """INSERT INTO catalog_sources(key,spec,url) VALUES(?,?,?)
        ON CONFLICT(key) DO UPDATE SET spec=excluded.spec,url=excluded.url,
        next_check=CASE WHEN catalog_sources.url!=excluded.url THEN 0 ELSE next_check END WHERE spec!=excluded.spec""",
        (spec["key"], packed(spec), spec["url"]),
    )


def setup(con):
    con.executescript(SCHEMA)
    if "primary_error" not in {
        r[1] for r in con.execute("PRAGMA table_info(catalog_sources)")
    }:
        con.execute("ALTER TABLE catalog_sources ADD COLUMN primary_error TEXT")
    for spec in (*feeds.seeds(), *distro.sources()):
        add_source(con, spec)
    columns = {r[1] for r in con.execute("PRAGMA table_info(catalog_candidates)")}
    for name, definition in (
        ("due", "INTEGER NOT NULL DEFAULT 0"),
        ("checked", "INTEGER"),
        ("reason", "TEXT"),
        ("verified", "INTEGER"),
        ("issue", "TEXT"),
    ):
        if name not in columns:
            con.execute(
                f"ALTER TABLE catalog_candidates ADD COLUMN {name} {definition}"
            )
    con.execute(
        "CREATE INDEX IF NOT EXISTS catalog_verify_due ON catalog_candidates(status,due,id)"
    )
    con.execute("CREATE INDEX IF NOT EXISTS catalog_candidate_scope ON catalog_candidates(key,status)")
    con.execute("""UPDATE catalog_sources SET next_check=min(next_check,retrieved+86400)
                   WHERE key IN ('pgxn-extensions','pgxn-distributions') AND retrieved IS NOT NULL""")
    migrate_project_releases(con)


def migrate_project_releases(con):
    legacy = "https://api.github.com/repos/%/releases/latest"
    keep = {}
    # A manual veto covers all spellings of the same GitHub repository.
    for cid, key, url, status in con.execute(
        """SELECT id,key,url,status FROM catalog_candidates WHERE key LIKE 'project:%'
           ORDER BY CASE status WHEN 'rejected' THEN 0 WHEN 'approved' THEN 1 WHEN 'auto' THEN 2 ELSE 3 END,id"""
    ).fetchall():
        canonical = feeds.project_release_url(url)
        if canonical is None:
            continue
        identity = (key, canonical.lower())
        if identity in keep:
            if status in ("auto", "approved"):
                set_candidate(
                    con,
                    cid,
                    key,
                    url,
                    status,
                    "rejected",
                    "Aynı proje kaydı birleştirildi",
                    int(time.time()),
                )
            con.execute("DELETE FROM catalog_candidates WHERE id=?", (cid,))
        else:
            keep[identity] = (cid, url)
    for (_, canonical), (cid, url) in keep.items():
        if url != canonical:
            con.execute(
                """UPDATE catalog_candidates SET url=?,due=CASE WHEN status IN ('pending','auto')
                   AND lower(coalesce(issue,reason,'')) LIKE '%rate limit%' THEN -1 ELSE due END
                   WHERE id=?""",
                (canonical, cid),
            )
    for key, raw, url in con.execute(
        """SELECT key,spec,url FROM catalog_sources WHERE key LIKE 'project:%'
           AND (url LIKE ? OR lower(url)!=url)""",
        (legacy,),
    ).fetchall():
        if canonical := feeds.project_release_url(url):
            spec = json.loads(raw)
            spec["url"] = canonical.lower()
            con.execute(
                """UPDATE catalog_sources SET url=?,spec=?,active_url=CASE WHEN active_url=url THEN NULL ELSE active_url END,
                   next_check=CASE WHEN lower(error) LIKE '%rate limit%' THEN -1 ELSE 0 END
                   WHERE key=?""",
                (spec["url"], packed(spec), key),
            )


def catalog_security_jobs(db):
    with db() as con:
        for row in con.execute("""SELECT id FROM items WHERE source='security' AND id LIKE 'CVE-%'
                  UNION SELECT json_extract(f.data,'$.cve') FROM catalog_current c
                  JOIN catalog_facts f ON f.id=c.id JOIN catalog_sources s ON s.key=c.key
                  WHERE json_extract(s.spec,'$.kind')='advisories' AND
                        coalesce(json_extract(s.spec,'$.driver'),'')!='redhat-vex'""").fetchall():
            if row[0] and re.fullmatch(r"CVE-\d{4}-\d{4,}", row[0]):
                add_source(con, distro.vex_source(row[0]))


def names_for(spec, row):
    if spec["kind"] in ("extension", "extension-index"):
        return [row["name"]]
    if spec["kind"] == "packages":
        return row.get("extensions") or []
    return []


def enroll(con, spec, row):
    if spec["kind"] == "packages":
        con.executemany(
            "INSERT OR IGNORE INTO catalog_package_names VALUES(?)",
            (
                (row[field],)
                for field in ("package", "source_package")
                if row.get(field)
            ),
        )
    if spec["kind"] == "distribution-index":
        add_source(con, feeds.distrib(row["name"]))
    elif spec["kind"] == "series":
        add_source(con, feeds.contrib(row["major"]))
        add_source(con, feeds.control_tree(row["major"], row["latest"]))
        for channel in distro.pg_major_sources(row["major"]):
            add_source(con, channel)
    elif spec["kind"] == "extension" or (
        spec["kind"] == "packages" and row.get("extensions")
    ):
        desc = row.get("description")
        if desc and len(desc) <= 1800:
            con.execute(
                """INSERT OR IGNORE INTO translation_tasks(kind,ref,part,attempts,status,due,detail)
              SELECT 'official',?,0,0,'queued',0,'' WHERE NOT EXISTS
              (SELECT 1 FROM texts WHERE original=? AND translation!='')
              AND NOT EXISTS(SELECT 1 FROM translation_memory WHERE language='en' AND original=?)""",
                (desc, desc, desc),
            )
        if row.get("extension_kind") == "pgxn":
            for url in row.get("upstream", []):
                match = re.fullmatch(
                    r"https://github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?/?", url
                )
                if not match:
                    continue
                endpoint = feeds.project_release_url(
                    f"https://github.com/{match[1]}/{match[2]}/releases/latest"
                )
                if endpoint is None:
                    continue
                # Project release news is its own source; it cannot stand in for PGXN or distro errata.
                key = "project:" + row["name"].casefold()
                proof = (
                    feeds.distrib(spec["name"].lower())["url"]
                    if spec["key"].startswith("pgxn:")
                    else row["source_url"]
                )
                candidate(con, key, endpoint, proof)


def candidate(con, key, url, evidence):
    if feeds.public_url(url) and feeds.public_url(evidence):
        if key.startswith("project:") and (canonical := feeds.project_release_url(url)):
            url = canonical.lower()
        con.execute(
            """INSERT INTO catalog_candidates(key,url,evidence) VALUES(?,?,?)
               ON CONFLICT(key,url) DO UPDATE SET evidence=excluded.evidence
               WHERE status='pending' AND evidence!=excluded.evidence""",
            (key, url, evidence),
        )


def publish(db, spec, endpoint, previous, now, token, rows, primary_error=None):
    key = spec["key"]
    # Never hold the live SQLite write lock while a mirror is downloading or parsing metadata.
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as spool:
        if rows is not None:
            for row in rows:
                spool.write(packed(row) + "\n")
            spool.seek(0)
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            saved = con.execute(
                "SELECT token FROM catalog_sources WHERE key=?", (key,)
            ).fetchone()
            if not saved or saved[0] != previous:
                return
            if (
                endpoint not in endpoints(spec, [])
                and not con.execute(
                    f"SELECT 1 FROM catalog_candidates WHERE key=? AND url=? AND {TRUSTED}",
                    (key, endpoint, now - feeds.WEEK),
                ).fetchone()
            ):
                # A verification or collection may finish after the admin revoked this mirror.
                return
            if rows is not None:
                con.execute("CREATE TEMP TABLE crawl_ids(id INTEGER PRIMARY KEY)")
                for line in spool:
                    data = line.rstrip("\n")
                    digest = hashlib.sha256(data.encode()).hexdigest()
                    new = con.execute(
                        "INSERT OR IGNORE INTO catalog_facts(key,digest,data) VALUES(?,?,?)",
                        (key, digest, data),
                    )
                    if new.rowcount:
                        fid = new.lastrowid
                        row = json.loads(data)
                        if spec["kind"] in ("packages", "advisories"):
                            con.execute(
                                "INSERT INTO catalog_scope VALUES(?,?,?,?,?)",
                                (
                                    fid,
                                    *(
                                        dimension(k, effective(spec, row, k))
                                        for k in ("distro", "release", "repo", "arch")
                                    ),
                                ),
                            )
                        con.executemany(
                            "INSERT OR IGNORE INTO catalog_names VALUES(?,?)",
                            (
                                (name, fid)
                                for name in names_for(spec, row)
                                if isinstance(name, str) and 0 < len(name) <= 160
                            ),
                        )
                        enroll(con, spec, row)
                    else:
                        fid = con.execute(
                            "SELECT id FROM catalog_facts WHERE key=? AND digest=?",
                            (key, digest),
                        ).fetchone()[0]
                    con.execute("INSERT OR IGNORE INTO crawl_ids VALUES(?)", (fid,))
                rev = con.execute(
                    "INSERT INTO catalog_revisions(key,observed,endpoint,token) VALUES(?,?,?,?)",
                    (key, now, endpoint, token),
                ).lastrowid
                con.execute(
                    """INSERT INTO catalog_changes SELECT ?,id,0 FROM catalog_current WHERE key=?
                             AND id NOT IN (SELECT id FROM crawl_ids)""",
                    (rev, key),
                )
                con.execute(
                    """INSERT INTO catalog_changes SELECT ?,id,1 FROM crawl_ids
                             WHERE id NOT IN (SELECT id FROM catalog_current WHERE key=?)""",
                    (rev, key),
                )
                con.execute(
                    "DELETE FROM catalog_current WHERE key=? AND id NOT IN (SELECT id FROM crawl_ids)",
                    (key,),
                )
                con.execute(
                    "INSERT OR IGNORE INTO catalog_current SELECT ?,id FROM crawl_ids",
                    (key,),
                )
            ticket = spec.get("interval", feeds.WEEK)
            issue = (
                "PGXN yayıncı kaydı bu eklentiyi seçilen depoyla eşleştirmiyor."
                if key.startswith("project:") and token == feeds.PROJECT_MISMATCH
                else None
            )
            con.execute(
                """UPDATE catalog_sources SET token=?,active_url=?,retrieved=?,error=?,primary_error=?,
                           next_check=?,failures=0 WHERE key=?""",
                (token, endpoint, now, issue, primary_error, now + ticket, key),
            )


def endpoints(spec, approved):
    return list(dict.fromkeys([spec["url"], *spec.get("alternates", []), *approved]))


def remember_mirrors(con, spec, listings):
    ignored = set(endpoints(spec, []))
    ignored.update(
        r[0]
        for r in con.execute(
            "SELECT url FROM catalog_candidates WHERE key=? AND status='rejected'",
            (spec["key"],),
        )
    )
    # A directory can contain hundreds of mirrors of the same repository.
    # Keep three alternatives per scope, rotating past failures at the next discovery.
    options = dict(listings)
    failed = {
        r[0]
        for r in con.execute(
            "SELECT url FROM catalog_candidates WHERE key=? AND status='pending' AND checked IS NOT NULL",
            (spec["key"],),
        )
    }
    count = 0
    for url in sorted(options, key=lambda u: u in failed):
        if (
            url not in ignored
            and feeds.public_url(url)
            and feeds.public_url(options[url])
        ):
            candidate(con, spec["key"], url, options[url])
            count += 1
            if count == 3:
                break


def set_candidate(con, cid, key, url, old, status, reason, now):
    con.execute(
        """UPDATE catalog_candidates SET status=?,reason=?,checked=?,due=?,issue=NULL,
                   verified=CASE WHEN ?='auto' THEN ? ELSE verified END WHERE id=?""",
        (status, reason, now, now + feeds.DAY, status, now, cid),
    )
    project = key.startswith("project:")
    if status in ("approved", "auto"):
        if project:
            add_source(
                con,
                feeds.source(
                    key + ":" + str(cid),
                    key[8:] + " proje yayını",
                    url,
                    "extension",
                    name=key[8:],
                    approval_id=cid,
                ),
            )
        elif old != status:
            con.execute(
                """UPDATE catalog_sources SET next_check=0 WHERE key=?
                           AND (?='approved' OR error IS NOT NULL OR retrieved IS NULL)""",
                (key, status),
            )
    elif old in ("auto", "approved"):
        if project:
            source = key + ":" + str(cid)
            # Preserve the facts and revision history when removing a trusted project from the live catalog.
            rev = con.execute(
                """INSERT INTO catalog_revisions(key,observed,endpoint,token)
                                 VALUES(?,?,?,'withdrawn')""",
                (source, now, url),
            ).lastrowid
            con.execute(
                "INSERT INTO catalog_changes SELECT ?,id,0 FROM catalog_current WHERE key=?",
                (rev, source),
            )
            con.execute("DELETE FROM catalog_current WHERE key=?", (source,))
            con.execute("DELETE FROM catalog_sources WHERE key=?", (source,))
        else:
            con.execute(
                """UPDATE catalog_sources SET active_url=NULL,error=?,next_check=0
                           WHERE key=? AND active_url=?""",
                (reason, key, url),
            )


def discover_daily(db):
    now, owner = int(time.time()), uuid4().hex
    with db() as con:
        if not con.execute(
            """UPDATE catalog_discovery SET owner=?,lease=?
            WHERE id=1 AND next<=? AND lease<=?""",
            (owner, now + 900, now, now),
        ).rowcount:
            return False
        specs = [
            json.loads(r[0])
            for r in con.execute("""SELECT spec FROM catalog_sources
            WHERE json_extract(spec,'$.driver') IN ('apt','rpm') OR key IN ('pgxn-extensions','pgxn-distributions')
            OR (key LIKE 'pgxn:%' AND error IS NOT NULL) ORDER BY (error IS NULL),key""")
        ]
    cache, errors = {}, 0
    for spec in specs:
        try:
            find = distro.discover if spec.get("driver") else feeds.discover
            listings = list(find(spec, cache=cache))
        except Exception as exc:
            errors += 1
            logging.info("Keşif dizini okunamadı %s: %s", spec["key"], exc)
            listings = []
        with db() as con:
            if not con.execute(
                "UPDATE catalog_discovery SET lease=? WHERE id=1 AND owner=?",
                (int(time.time()) + 900, owner),
            ).rowcount:
                return False
            if listings:
                remember_mirrors(con, spec, listings)
    finish = int(time.time())
    with db() as con:
        con.execute(
            """UPDATE catalog_discovery SET last=?,next=?,owner=NULL,lease=0,errors=?
                       WHERE id=1 AND owner=?""",
            (finish, now + feeds.DAY, errors, owner),
        )
    return True


def verify_one(db, cache):
    now = int(time.time())
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute(
            """SELECT c.id,c.key,c.url,c.evidence,c.status,s.spec,c.verified
            FROM catalog_candidates c LEFT JOIN catalog_sources s ON s.key=c.key
            WHERE c.status IN ('pending','auto') AND c.due<=?
              AND (c.key NOT LIKE 'project:%' OR (SELECT project_due FROM catalog_discovery WHERE id=1)<=?)
            ORDER BY (c.key LIKE 'project:%') DESC,(c.due<0) DESC,
              NOT EXISTS(SELECT 1 FROM catalog_candidates other WHERE other.key=c.key
                         AND other.status IN ('approved','auto')) DESC,
              (s.error IS NOT NULL) DESC,c.due,c.id LIMIT 1""",
            (now, now),
        ).fetchone()
        if not row:
            return False
        cid, key, url, evidence, status, raw, verified = row
        original_evidence = evidence
        lease = now + 900
        con.execute("UPDATE catalog_candidates SET due=? WHERE id=?", (lease, cid))
        if key.startswith("project:"):
            # Leave room between requests even when an upgrade makes many projects due at once.
            con.execute(
                "UPDATE catalog_discovery SET project_due=? WHERE id=1", (now + 30,)
            )
    transient = False
    try:
        spec = json.loads(raw) if raw else {"key": key}
        if not raw and not key.startswith("project:"):
            raise ValueError("Kaynak artık kayıtlı değil")
        if spec.get("driver") or key.startswith("pgxn"):
            provider = distro if spec.get("driver") else feeds
            listed = dict(provider.discover(spec, cache=cache))
            if url not in listed:
                raise ValueError("Adres yayıncının güncel ayna dizininde bulunamadı")
            evidence = listed[url]
        reason = (
            distro.verify_mirror(spec, url)
            if spec.get("driver")
            else feeds.verify_candidate(spec, url, evidence, cache=cache)
        )
        if not reason:
            raise ValueError("Kaynak kanıtı doğrulanamadı")
        result = "auto"
    except Exception as exc:
        reason = str(exc)[:240] or "Kaynak doğrulanamadı"
        transient = isinstance(exc, (OSError, HTTPException)) and (
            not isinstance(exc, HTTPError)
            or exc.code in (403, 408, 425, 429)
            or exc.code >= 500
        )
        result = "pending"
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        if con.execute(
            "SELECT 1 FROM catalog_candidates WHERE id=? AND status=? AND due=? AND evidence=?",
            (cid, status, lease, original_evidence),
        ).fetchone():
            con.execute(
                "UPDATE catalog_candidates SET evidence=? WHERE id=?", (evidence, cid)
            )
            finish = int(time.time())
            if (
                transient
                and status == "auto"
                and verified
                and finish - verified < feeds.WEEK
            ):
                con.execute(
                    "UPDATE catalog_candidates SET checked=?,due=?,issue=? WHERE id=?",
                    (finish, finish + 3600, reason, cid),
                )
            else:
                set_candidate(con, cid, key, url, status, result, reason, finish)
                if transient:
                    con.execute(
                        "UPDATE catalog_candidates SET due=? WHERE id=?",
                        (finish + 3600, cid),
                    )
    return True


def discovery_worker(db):
    cache, expires, scan_check = {}, 0, 0
    while True:
        try:
            if time.monotonic() >= expires:
                cache.clear()
                expires = time.monotonic() + 900
            if time.monotonic() >= scan_check:
                discover_daily(db)
                scan_check = time.monotonic() + 60
            busy = verify_one(db, cache)
        except Exception:
            logging.exception("Kaynak keşfi tamamlanamadı")
            busy = False
        time.sleep(2 if busy else 30)


def refresh_one(db, lane="all"):
    now = int(time.time())
    with db() as con:
        selected = con.execute(
            """SELECT key,spec,active_url,token,failures FROM catalog_sources
            LEFT JOIN catalog_rotation r ON r.bucket=json_extract(spec,'$.distro')||'/'||json_extract(spec,'$.kind')
            WHERE next_check<=? AND json_extract(spec,'$.kind')!='core'
              AND NOT EXISTS(SELECT 1 FROM catalog_candidates ca WHERE ca.id=json_extract(spec,'$.approval_id')
                             AND ca.status='auto' AND ca.verified<=?) AND
              (?='all' OR (json_extract(spec,'$.kind') IN ('packages','advisories'))=(?='distro'))
            ORDER BY coalesce(r.served,0),next_check,
              CASE WHEN key='series' THEN 0 WHEN key='roadmap' THEN 1 WHEN key='postgis' THEN 2
                   WHEN key LIKE 'pgxn-%' OR key LIKE 'contrib:%' THEN 3
                   WHEN json_extract(spec,'$.kind')='advisories' THEN 4 ELSE 5 END,
                   CASE WHEN json_extract(spec,'$.repo')='vendor' THEN 0 ELSE 1 END,key LIMIT 1""",
            (now, now - feeds.WEEK, lane, lane),
        ).fetchone()
        if not selected:
            return False
        key, raw, active, old_token, failures = selected
        spec = json.loads(raw)
        approvals = dict(
            con.execute(
                f"""SELECT url,status FROM catalog_candidates WHERE key=? AND {TRUSTED}
               ORDER BY (url=?) DESC,id""",
                (key, now - feeds.WEEK, active),
            )
        )
        options = endpoints(spec, approvals)
        is_distro = spec["kind"] in ("packages", "advisories")
        if is_distro:
            con.execute(
                "INSERT OR REPLACE INTO catalog_rotation VALUES(?,?)",
                (spec.get("distro", "") + "/" + spec["kind"], time.time_ns()),
            )
        if spec["kind"] == "advisories":
            spec["_packages"] = [
                r[0] for r in con.execute("SELECT name FROM catalog_package_names")
            ]
    last_error = ""
    first_error = None
    for endpoint in options:
        try:
            collector = distro.collect if is_distro else feeds.collect
            previous = old_token if endpoint == active else None
            if (
                not is_distro
                and approvals.get(endpoint) == "auto"
                and key.startswith("pgxn")
            ):
                token, rows = feeds.collect_verified_mirror(
                    spec, endpoint, previous, trusted_token=old_token
                )
            else:
                token, rows = collector(spec, endpoint, previous)
            publish(
                db,
                spec,
                endpoint,
                old_token,
                int(time.time()),
                token,
                rows,
                first_error,
            )
            return True
        except Exception as exc:
            last_error = (type(exc).__name__ + " · " + str(exc))[:200]
            if first_error is None:
                first_error = last_error
            logging.info("Katalog %s, %s: %s", key, endpoint, last_error)
    try:
        discover = getattr(distro, "discover", None) if is_distro else feeds.discover
        mirrors = list(discover(spec)) if discover else []
    except Exception:
        mirrors = []
    with db() as con:
        remember_mirrors(con, spec, mirrors)
        delay = min(86400, 900 * 2 ** min(failures, 7))
        con.execute(
            "UPDATE catalog_sources SET error=?,primary_error=?,next_check=?,failures=failures+1 WHERE key=?",
            (last_error, first_error, int(time.time()) + delay, key),
        )
    return True


def worker(db):
    """Resume outstanding sources after restart, spacing independent requests."""
    threading.Thread(
        target=_loop, args=(db, "distro"), daemon=True, name="paket-katalogu"
    ).start()
    threading.Thread(
        target=discovery_worker, args=(db,), daemon=True, name="kaynak-kesfi"
    ).start()
    _loop(db, "catalog")


def _loop(db, lane):
    next_security = 0
    while True:
        try:
            if lane == "distro" and time.monotonic() >= next_security:
                catalog_security_jobs(db)
                next_security = time.monotonic() + 3600
            busy = refresh_one(db, lane)
        except Exception:
            logging.exception("Katalog görevi tamamlanamadı")
            busy = False
        time.sleep(0.5 if busy else 30)


def page_number():
    try:
        return max(1, min(int(request.args.get("page", "1")), 10_000_000))
    except ValueError:
        abort(400)


def paging(total, per, page):
    return {"page": page, "pages": max(1, (total + per - 1) // per), "total": total}


def effective(spec, data, name):
    return data.get(name) or spec.get(name) or ""


def dimension(name, value):
    if value in ("", "*", "all", "any", "noarch"):
        return ""
    if name == "arch":
        return {"x86_64": "amd64", "aarch64": "arm64"}.get(value, value)
    return str(value)


def fact_info(row):
    key, checked, error, raw_spec, raw, digest = row
    spec, data = json.loads(raw_spec), json.loads(raw)
    base = {
        k: effective(spec, data, k)
        for k in ("distro", "release", "repo", "arch", "pg", "stream")
    }
    stable = [key, *base.values(), data.get("package", ""), data.get("cve", "")]
    return {
        **data,
        **base,
        "key": key,
        "id": hashlib.sha256(packed(stable).encode()).hexdigest()[:32],
        "revision": digest,
        "kind": spec["kind"],
        "checked": checked,
        "stale": bool(error),
    }


def source_info(row):
    key, raw, primary, active, checked, error, due, primary_error, token = row
    spec = json.loads(raw)
    no_vex = spec.get("driver") == "redhat-vex" and token == distro.NO_VEX
    return dict(
        key=key,
        label=spec["label"],
        kind=spec["kind"],
        url=primary,
        active_url=active,
        retrieved=checked,
        next_check=due,
        error=error,
        primary_error=primary_error,
        no_vex=no_vex,
        index_url=distro.VEX_ROOT + "index.txt" if no_vex else None,
        no_stable_release=key.startswith("project:") and token == feeds.NO_STABLE_RELEASE,
        **{k: spec.get(k, "") for k in ("distro", "release", "arch", "repo")},
    )


def coverage(con):
    return [
        dict(r)
        for r in con.execute("""SELECT json_extract(spec,'$.kind') AS kind,
        count(*) AS sources, count(retrieved) AS checked,
        sum(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END) AS failed,
        sum(CASE WHEN retrieved IS NULL AND error IS NULL THEN 1 ELSE 0 END) AS pending
        FROM catalog_sources WHERE json_extract(spec,'$.kind')!='core' GROUP BY kind ORDER BY kind""")
    ]


def fetch_core(db, url, primary):
    """Reuse the bulletin's normal fetch path. Only publisher-equivalent, approved data can replace it."""
    key = "core:" + url
    native = feeds.core_equivalents(url)
    try:
        body = primary(url)
        if native and not feeds.core_identity(url, body, None):
            raise ValueError("Bakım notu sürümle eşleşmiyor")
    except (OSError, HTTPException, ValueError) as original:
        with db() as con:
            if not con.execute(
                "SELECT 1 FROM catalog_sources WHERE key=?", (key,)
            ).fetchone():
                add_source(
                    con,
                    feeds.source(
                        key,
                        urlsplit(url).hostname + " · " + urlsplit(url).path,
                        url,
                        "core",
                    ),
                )
            source = con.execute(
                "SELECT token FROM catalog_sources WHERE key=?", (key,)
            ).fetchone()
            approved = [
                r[0]
                for r in con.execute(
                    f"SELECT url FROM catalog_candidates WHERE key=? AND {TRUSTED}",
                    (key, int(time.time()) - feeds.WEEK),
                )
            ]
        error = str(original)[:200]
        for alternative in list(dict.fromkeys([*native, *approved])):
            try:
                recovered = feeds.read(alternative)
                if not feeds.core_identity(url, recovered, source[0], alternative):
                    raise ValueError("Yedek belgenin sürümü veya kimliği doğrulanamadı")
                with db() as con:
                    con.execute("BEGIN IMMEDIATE")
                    if (
                        alternative not in native
                        and not con.execute(
                            f"SELECT 1 FROM catalog_candidates WHERE key=? AND url=? AND {TRUSTED}",
                            (key, alternative, int(time.time()) - feeds.WEEK),
                        ).fetchone()
                    ):
                        continue
                    con.execute(
                        "UPDATE catalog_sources SET active_url=?,retrieved=?,error=NULL,primary_error=? WHERE key=?",
                        (alternative, int(time.time()), error, key),
                    )
                return recovered
            except (ValueError, OSError, HTTPException):
                continue
        with db() as con:
            con.execute(
                "UPDATE catalog_sources SET error=?,primary_error=? WHERE key=?",
                (error, error, key),
            )
        raise
    title, alternatives = feeds.head_info(body, url)
    with db() as con:
        # Remember the title only; leave large original documents in the existing article history.
        spec = feeds.source(
            key, urlsplit(url).hostname + " · " + urlsplit(url).path, url, "core"
        )
        add_source(con, spec)
        con.execute(
            "UPDATE catalog_sources SET active_url=?,retrieved=?,token=?,error=NULL,primary_error=NULL WHERE key=?",
            (url, int(time.time()), title, key),
        )
        for candidate_url in alternatives:
            if candidate_url not in native and candidate_url != url:
                candidate(con, key, candidate_url, url)
    return body


SOURCE_FIELDS = "key,spec,url,active_url,retrieved,error,next_check,primary_error,token"
FACT_FIELDS = "s.key,s.retrieved,s.error,s.spec,f.data,f.digest"
LIVE = " FROM catalog_current c JOIN catalog_facts f ON c.id=f.id JOIN catalog_sources s ON c.key=s.key "


def register(web, db):
    @web.get("/api/catalog/options")
    def catalog_options():
        with db() as con:
            sources = []
            for r in con.execute(f"""SELECT {SOURCE_FIELDS} FROM catalog_sources
                                  WHERE json_extract(spec,'$.kind') IN ('packages','advisories')
                                  AND json_extract(spec,'$.distro')!='' AND key NOT LIKE '%CVE-%' ORDER BY key"""):
                s = source_info(r)
                for name in json.loads(r[1]).get("distros", [s["distro"]]):
                    sources.append({**s, "distro": name})
            # RHEL publishes advisory evidence even though entitled binary repositories
            # cannot be enumerated with the public collector.
            for release in sorted(
                {
                    s["release"]
                    for s in sources
                    if s["distro"] == "rhel" and s["release"]
                }
            ):
                sources.append(
                    dict(
                        key="rhel/vex/" + release,
                        label="Red Hat VEX",
                        kind="advisories",
                        distro="rhel",
                        release=release,
                        arch="",
                        repo="vendor",
                        url="https://access.redhat.com/security/data",
                        active_url=None,
                        error=None,
                        primary_error=None,
                        retrieved=None,
                        next_check=None,
                    )
                )
        return jsonify(
            sources=sources,
            distros=sorted({s["distro"] for s in sources if s["distro"]}),
        )

    @web.get("/api/catalog/facts")
    def catalog_facts():
        page, per = page_number(), 500
        filters = []
        args = []
        for key in ("distro", "release", "repo", "arch"):
            value = request.args.get(key, "")
            if not value:
                continue
            filters.append(f"p.{key} IN (?, '')")
            args.append(dimension(key, value))
        query = " FROM catalog_scope p JOIN catalog_current c ON c.id=p.id "
        if filters:
            query += " WHERE " + " AND ".join(filters)
        with db() as con:
            con.execute("BEGIN")
            total = con.execute("SELECT count(*)" + query, args).fetchone()[0]
            rows = [
                fact_info(r)
                for r in con.execute(
                    "SELECT "
                    + FACT_FIELDS
                    + LIVE
                    + " JOIN (SELECT p.id"
                    + query
                    + " ORDER BY p.id LIMIT ? OFFSET ?) page ON page.id=f.id ORDER BY f.id",
                    [*args, per, (page - 1) * per],
                )
            ]
        return jsonify(items=rows, **paging(total, per, page))

    @web.get("/api/catalog")
    def extensions():
        page = page_number()
        summary = request.args.get("summary") == "1"
        per = 500 if summary else 25
        q = request.args.get("q", "").strip().lower()
        with db() as con:
            con.execute("BEGIN")
            names_sql = """ FROM catalog_names n JOIN catalog_current c ON n.id=c.id WHERE instr(lower(n.name),?)>0 """
            total = con.execute(
                "SELECT count(DISTINCT n.name)" + names_sql, (q,)
            ).fetchone()[0]
            names = [
                r[0]
                for r in con.execute(
                    "SELECT DISTINCT n.name"
                    + names_sql
                    + " ORDER BY n.name LIMIT ? OFFSET ?",
                    (q, per, (page - 1) * per),
                )
            ]
            items = extension_cards(con, names, summary)
            checked = con.execute(
                "SELECT max(retrieved) FROM catalog_sources WHERE json_extract(spec,'$.kind') IN ('extension','extension-index','packages')"
            ).fetchone()[0]
            stats = coverage(con)
        return jsonify(
            items=items, checked=checked, coverage=stats, **paging(total, per, page)
        )

    @web.get("/api/calendar")
    def calendar():
        today = date.today().isoformat()
        with db() as con:
            con.execute("BEGIN")
            rows = list(
                con.execute(
                    "SELECT c.key,f.data" + LIVE + "WHERE c.key IN ('roadmap','series')"
                )
            )
            data = [(k, json.loads(raw)) for k, raw in rows]
            versions = {
                r["major"]: {**r, "supported": r["supported"] and r["eol"] >= today}
                for k, r in data
                if k == "series"
            }
            dates = sorted(
                r["date"] for k, r in data if k == "roadmap" and r["date"] >= today
            )
            src = con.execute(
                "SELECT url,retrieved,error FROM catalog_sources WHERE key='roadmap'"
            ).fetchone()
            series = con.execute(
                "SELECT url,retrieved,error FROM catalog_sources WHERE key='series'"
            ).fetchone()
            releases = []
            for row in con.execute(
                "SELECT data FROM items WHERE source='releases' ORDER BY json_extract(data,'$.date') DESC LIMIT 8"
            ):
                it = json.loads(row[0])
                releases.append({k: it.get(k) for k in ("id", "title", "url", "date")})
        return jsonify(
            upcoming=dates,
            versions=versions,
            releases=releases,
            source=src[0],
            checked=src[1],
            stale=bool(src[2] or not src[1]),
            series_source=series[0],
            series_checked=series[1],
            series_stale=bool(series[2] or not series[1]),
        )


def extension_cards(con, names, summary):
    cards = {
        n.casefold(): dict(
            name=n,
            description="",
            description_tr="",
            version="",
            compatibility=[],
            dependencies=[],
            sources=[],
            packages=[],
            release_status="",
            extension_types=[],
        )
        for n in names
    }
    if not names:
        return []
    slots = ",".join("?" for _ in names)
    query = (
        "SELECT n.name,"
        + FACT_FIELDS
        + LIVE
        + f" JOIN catalog_names n ON n.id=f.id WHERE n.name IN ({slots})"
    )
    if summary:
        # Do not materialize every distro/PG/arch package for 500 local-profile matches.
        query += " AND NOT EXISTS(SELECT 1 FROM catalog_scope p WHERE p.id=f.id)"
    rows = con.execute(
        query
        + " ORDER BY CASE json_extract(f.data,'$.extension_kind') WHEN 'upstream' THEN 0 WHEN 'pgxn' THEN 1 WHEN 'contrib' THEN 2 ELSE 3 END,c.key,c.id",
        names,
    )
    for name, *raw in rows:
        fact = fact_info(raw)
        card = cards[name.casefold()]
        origin = fact.get("source_url")
        if fact["kind"] == "packages":
            if not summary:
                card["packages"].append(fact)
            if not card["description"]:
                card["description"] = fact.get("description") or ""
            continue
        for field in ("description", "version", "release_status"):
            if not card[field]:
                card[field] = fact.get(field) or ""
        typ = fact.get("extension_kind")
        if typ and typ not in card["extension_types"]:
            card["extension_types"].append(typ)
        if origin:
            proof = {"url": origin, "checked": fact["checked"], "stale": fact["stale"]}
            if typ == "project" and fact.get("project_version"):
                proof["project_version"] = fact["project_version"]
            if proof not in card["sources"]:
                card["sources"].append(proof)
        for c in fact.get("compatibility", []):
            rule = {
                **c,
                "checked": fact["checked"],
                "stale": fact["stale"],
                "extension_version": fact.get("version") or "",
                "project_version": fact.get("project_version") or "",
            }
            if rule not in card["compatibility"]:
                card["compatibility"].append(rule)
        for d in fact.get("dependencies", []):
            if d not in card["dependencies"]:
                card["dependencies"].append(d)
    if summary:
        missing = [c["name"] for c in cards.values() if not c["description"]]
        if missing:
            rows = con.execute(
                "SELECT n.name,json_extract(f.data,'$.description') FROM (SELECT n.name,min(n.id) AS id "
                "FROM catalog_names n JOIN catalog_scope p ON p.id=n.id JOIN catalog_current c ON c.id=n.id WHERE n.name IN ("
                + ",".join("?" for _ in missing)
                + ") GROUP BY n.name) n JOIN catalog_facts f ON f.id=n.id",
                missing,
            )
            for name, desc in rows:
                cards[name.casefold()]["description"] = desc or ""
    for card in cards.values():
        if card["description"]:
            translated = con.execute(
                "SELECT translation FROM translation_memory WHERE language='en' AND original=?",
                (card["description"],),
            ).fetchone()
            card["description_tr"] = translated[0] if translated else ""
    return list(cards.values())


def register_admin(web, db, verify):
    @web.get("/api/admin/catalog/sources")
    def catalog_admin_sources():
        verify()
        page, per = page_number(), 100
        try:
            candidate_page = max(
                1, min(int(request.args.get("candidate_page", 1)), 10_000_000)
            )
            automatic_page = max(
                1, min(int(request.args.get("automatic_page", 1)), 10_000_000)
            )
        except ValueError:
            abort(400)
        with db() as con:
            con.execute("BEGIN")
            sources = [
                source_info(r)
                for r in con.execute(
                    f"""SELECT {SOURCE_FIELDS} FROM catalog_sources
                        ORDER BY (error IS NULL),token IS NOT ?,key LIMIT ? OFFSET ?""",
                    (distro.NO_VEX, per, (page - 1) * per),
                )
            ]
            candidates = [
                dict(r)
                for r in con.execute(
                    """SELECT id,key,url,evidence,status,checked,reason FROM catalog_candidates WHERE status='pending'
                       ORDER BY (key LIKE 'project:%'),id LIMIT ? OFFSET ?""",
                    (per, (candidate_page - 1) * per),
                )
            ]
            pending = con.execute(
                "SELECT count(*) FROM catalog_candidates WHERE status='pending'"
            ).fetchone()[0]
            total = con.execute("SELECT count(*) FROM catalog_sources").fetchone()[0]
            last, next_run, lease, errors = con.execute(
                "SELECT last,next,lease,errors FROM catalog_discovery WHERE id=1"
            ).fetchone()
            automatic = con.execute(
                "SELECT count(*) FROM catalog_candidates WHERE status='auto'"
            ).fetchone()[0]
            recent = [
                dict(row)
                for row in con.execute(
                    """SELECT id,key,url,evidence,reason,checked,verified,issue FROM catalog_candidates WHERE status='auto'
                   ORDER BY checked DESC,id DESC LIMIT 20 OFFSET ?""",
                    ((automatic_page - 1) * 20,),
                )
            ]
        return jsonify(
            sources=sources,
            candidates=candidates,
            candidate_page=candidate_page,
            candidate_total=pending,
            candidate_pages=paging(pending, per, candidate_page)["pages"],
            discovery=dict(
                last=last,
                next=next_run,
                running=lease > int(time.time()),
                errors=errors,
                automatic=automatic,
                recent=recent,
                page=automatic_page,
                pages=paging(automatic, 20, automatic_page)["pages"],
            ),
            **paging(total, per, page),
        )

    @web.post("/api/admin/catalog/sources/<int:cid>")
    def catalog_candidate(cid):
        verify()
        data = request.get_json(silent=True)
        decision = data.get("decision") if isinstance(data, dict) else None
        if decision not in ("approve", "reject"):
            abort(400)
        with db() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                "SELECT key,url,status FROM catalog_candidates WHERE id=?", (cid,)
            ).fetchone()
            if not row:
                abort(404)
            key, url, status = row
            if status != "pending" and not (status == "auto" and decision == "reject"):
                abort(409)
            accepted = decision == "approve"
            set_candidate(
                con,
                cid,
                key,
                url,
                status,
                "approved" if accepted else "rejected",
                "Yönetici onayladı" if accepted else "Yönetici reddetti",
                int(time.time()),
            )
        return jsonify(ok=True)
