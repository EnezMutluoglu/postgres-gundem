"""Read-only upgrade reports and material corrections to archived security notices."""

import difflib
import json
import logging
import re
import time

from flask import abort, jsonify, request
import feeds


def recheck_notes(db, save):
    """Fetch first-release migration sections and revisit previously archived notes."""
    ts = int(time.time())
    versions = feeds.versions()
    with db() as con:
        checked = dict(con.execute("SELECT version,checked FROM note_checks"))
        pages = dict(
            con.execute("""SELECT json_extract(data,'$.version'),json_extract(data,'$.url')
                                    FROM items WHERE source='maintenance'""")
        )
    for major, info in versions.items():
        if parse_version(major) and feeds.source_day(info.get("date")):
            pages[major + ".0"] = f"{feeds.PG}/docs/{major}/release-{major}.html"
    # A failed page must not starve the other series. New major release pages have priority.
    due = sorted(
        (v for v in pages if ts - checked.get(v, 0) >= 7 * 86400),
        key=lambda v: (not v.endswith(".0"), checked.get(v, 0), parse_version(v)),
    )
    for version in due[:12]:
        try:
            save("maintenance", [feeds.maintenance_note(version, pages[version])])
            stamp = ts
        except Exception:
            logging.exception("Geçiş belgesi okunamadı: %s", version)
            stamp = ts - 7 * 86400 + 3600
        with db() as con:
            con.execute(
                "INSERT OR REPLACE INTO note_checks VALUES(?,?)", (version, stamp)
            )


FIELDS = {
    "component": "Bileşen",
    "matrix": "Etkilenen ve düzeltilen sürümler",
    "scope": "Etkilenme koşulları",
    "extra": "Güncelleme sonrası işlem",
    "notes": "Yama talimatları",
}


def notice_fields(item):
    scope = list(item.get("scope", []))
    impact = item.get("summary", "")
    if (
        impact
        and re.search(
            r"\b(?:only|unless|when|provided that|versions? prior to|unaffected)\b",
            impact,
            re.I,
        )
        and impact not in scope
    ):
        scope.append(impact)
    return dict(
        component=[item["component"]] if item.get("component") else [],
        matrix=sorted(
            {
                f"{r['major']} → {r.get('fixed') or 'Belirtilmedi'}"
                for r in item.get("matrix", [])
            }
        ),
        scope=scope,
        extra=["Ek işlem gerekiyor"] if item.get("extra") else [],
        notes=item.get("notes", []),
    )


def equivalent(a, b):
    # Preserve SQL operators, version punctuation, literals and negations.
    if re.findall(r"\"[^\"\n]*\"|'[^'\n]*'|`[^`\n]*`", a) != re.findall(
        r"\"[^\"\n]*\"|'[^'\n]*'|`[^`\n]*`", b
    ):
        return False

    def tokens(s):
        return re.findall(
            r"[\w.]+(?:[-.][\w.]+)*|[<>=!+*/|%'-]", s.rstrip(" .!?").casefold()
        )

    x, y = tokens(a), tokens(b)
    if x == y:
        return True
    if len(x) != len(y):
        return False
    for left, right in zip(x, y):
        if left == right:
            continue
        # Ignore an isolated doubled/omitted letter in ordinary prose, never in code or numbers.
        if (
            min(len(left), len(right)) < 6
            or not left.isalpha()
            or not right.isalpha()
            or re.sub(r"(.)\1+", r"\1", left) != re.sub(r"(.)\1+", r"\1", right)
        ):
            return False
    return True


def changes(old, new):
    a, b = notice_fields(old), notice_fields(new)
    result = []
    for key, label in FIELDS.items():
        if a[key] == b[key]:
            continue
        removed, added = [], []
        matcher = difflib.SequenceMatcher(a=a[key], b=b[key], autojunk=False)
        for op, i, j, k, l in matcher.get_opcodes():
            if op == "equal":
                continue
            before, after = a[key][i:j], b[key][k:l]
            if len(before) == len(after) and all(
                equivalent(u, v) for u, v in zip(before, after)
            ):
                continue
            removed.extend(before)
            added.extend(after)
        if removed or added:
            result.append(dict(field=key, label=label, before=removed, after=added))
    return result


def mark(con, seq, item, old):
    if item.get("kind") == "security" and (old is None or changes(old, item)):
        con.execute(
            "INSERT OR REPLACE INTO notice_material VALUES(?,?)", (item["id"], seq)
        )


def setup(con):
    con.execute(
        "CREATE TABLE IF NOT EXISTS notice_material(id TEXT PRIMARY KEY, seq INTEGER NOT NULL)"
    )
    con.execute(
        "CREATE TABLE IF NOT EXISTS note_checks(version TEXT PRIMARY KEY, checked INTEGER NOT NULL)"
    )
    if con.execute(
        "INSERT OR IGNORE INTO state VALUES('notice_history_v130','true')"
    ).rowcount:
        last, current = None, None
        for key, seq, raw in con.execute(
            "SELECT id,seq,data FROM item_history WHERE source='security' ORDER BY id,seq"
        ):
            item = json.loads(raw)
            mark(con, seq, item, current if key == last else None)
            last, current = key, item


def parse_version(raw):
    if isinstance(raw, str):
        match = re.fullmatch(r"([1-9]\d)(?:\.(0|[1-9]\d{0,2}))?", raw)
        if match and int(match[1]) >= 15:
            return int(match[1]), int(match[2] or 0)
    return None


def known_versions(con):
    versions = {}
    record = con.execute("SELECT value FROM state WHERE key='versions'").fetchone()
    if record:
        versions.update(
            (int(k), parse_version(v.get("latest"))[1])
            for k, v in json.loads(record[0]).items()
            if parse_version(k) and parse_version(v.get("latest"))
        )
    for (ver,) in con.execute(
        "SELECT json_extract(data,'$.version') FROM items WHERE source='maintenance'"
    ):
        if parsed := parse_version(ver):
            major, minor = parsed
            versions[major] = max(minor, versions.get(major, 0))
    return versions


def version_text(pair):
    return f"{pair[0]}.{pair[1]}"


def source_condition(phrase):
    match = re.search(
        r"(?:^|(?<=[.?!])\s+)((?:if|when|unless|for installations (?:that|using)|"
        r"for users (?:who|of)|only (?:if|when))\b(?:(?:\.(?=\w))|[^,;.!?])*?)"
        r"(?=,\s|[.;!?](?:\s|$)|$)",
        phrase,
        re.I,
    )
    return match[1] if match else ""


def translated(con, phrase, editorial):
    row = con.execute(
        "SELECT translation FROM texts WHERE original=?", (phrase,)
    ).fetchone()
    return row[0] if row and row[0] else editorial.get(phrase, "")


def report(con, start, end, editorial):
    cross = start[0] != end[0]
    expected = [(n, 0) for n in range(start[0] + 1, end[0] + 1)] if cross else []
    expected.extend(
        (end[0], n) for n in range(1 if cross else start[1] + 1, end[1] + 1)
    )
    versions, missing = [], []
    for pair in expected:
        ver = version_text(pair)
        row = con.execute(
            "SELECT data FROM items WHERE id=?", ("bakim:" + ver,)
        ).fetchone()
        if not row:
            missing.append(ver)
            continue
        note = json.loads(row[0])
        sections = []
        for key in ("scope", "notes"):
            for pos, phrase in enumerate(note.get(key, [])):
                code = phrase in note.get("verbatim", [])
                tr = phrase if code else translated(con, phrase, editorial)
                kind = (
                    "fix"
                    if key == "notes"
                    else "incompatibility"
                    if pos in note.get("incompatibilities", [])
                    else "migration"
                )
                sections.append(
                    dict(
                        kind=kind,
                        source=phrase,
                        tr=tr,
                        url=note["url"],
                        verbatim=code,
                        condition=source_condition(phrase) if not code else "",
                    )
                )
        versions.append(
            dict(version=ver, major=pair[0], sections=sections, url=note["url"])
        )
    cves = []
    for (raw,) in con.execute(
        "SELECT data FROM items WHERE source='security' ORDER BY id"
    ):
        notice = json.loads(raw)
        component = str(notice.get("component", "")).casefold()
        if component and component not in (
            "postgresql",
            "core",
            "postgresql server",
            "core server",
            "client",
            "contrib module",
        ):
            continue
        fixes = [parse_version(r.get("fixed")) for r in notice.get("matrix", [])]
        source_fix = next((f for f in fixes if f and f[0] == start[0]), None)
        target_fix = next((f for f in fixes if f and f[0] == end[0]), None)
        if source_fix and start < source_fix and target_fix and target_fix <= end:
            cves.append(
                dict(
                    id=notice["id"],
                    title=translated(con, notice["title"], editorial)
                    or notice["title"],
                    url=notice["url"],
                    version=version_text(target_fix),
                    component=component,
                    scope=notice.get("scope", []),
                )
            )
    return {
        "from": version_text(start),
        "to": version_text(end),
        "major_change": cross,
        "versions": versions,
        "missing": missing,
        "complete": not missing,
        "cves": cves,
    }


def register(web, db, editorial):
    @web.get("/api/gecis")
    def upgrade():
        with db() as con:
            con.execute("BEGIN")
            available = known_versions(con)
            if not request.args:
                return jsonify(
                    versions=[
                        version_text((n, m))
                        for n in sorted(available, reverse=True)
                        for m in range(available[n], -1, -1)
                    ]
                )
            start, end = (parse_version(request.args.get(k)) for k in ("from", "to"))
            if (
                not start
                or not end
                or start >= end
                or any(pair[1] > available.get(pair[0], -1) for pair in (start, end))
            ):
                return jsonify(
                    error="Yayımlanmış bir başlangıç sürümü ve daha yeni bir hedef seçin."
                ), 400
            return jsonify(report(con, start, end, editorial))

    @web.get("/api/duyuru-farki")
    def difference():
        key, since = request.args.get("id", ""), request.args.get("since", type=int)
        if since is None or not 0 <= since < 2**63 or len(key) > 256:
            abort(400)
        with db() as con:
            con.execute("BEGIN")
            latest = con.execute(
                "SELECT data,seq FROM items WHERE source='security' AND id=?", (key,)
            ).fetchone()
            if not latest:
                abort(404)
            previous = con.execute(
                "SELECT data,seq FROM item_history WHERE id=? AND seq<=? ORDER BY seq DESC LIMIT 1",
                (key, since),
            ).fetchone()
            return jsonify(
                {
                    "id": key,
                    "from": previous[1] if previous else None,
                    "to": latest[1],
                    "changes": changes(json.loads(previous[0]), json.loads(latest[0]))
                    if previous
                    else [],
                }
            )
