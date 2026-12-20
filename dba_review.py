"""Administrative review of a single exact source text from the translation queue."""

import hashlib
import json
import time

from flask import abort, jsonify, request

import community
from translation_jobs import source_language


_FIELDS = """
 SELECT j.kind,j.ref,j.part,j.status,j.detail,j.attempts,j.checked_at,
   CASE j.kind WHEN 'official' THEN 'en' ELSE r.lang END AS declared,
   CASE j.kind WHEN 'official' THEN j.ref WHEN 'press' THEN
     CASE j.part WHEN 0 THEN r.title ELSE r.excerpt END
     ELSE substr(r.original,p.pos+1,p.length) END AS original,
   c.source AS candidate_source,c.candidate
 FROM translation_tasks j
 LEFT JOIN press_revisions r ON j.kind IN ('press','body') AND r.id=CAST(j.ref AS INTEGER)
 LEFT JOIN press_parts p ON j.kind='body' AND p.revision=r.id AND p.pos=j.part
 LEFT JOIN translation_candidates c ON c.kind=j.kind AND c.ref=j.ref AND c.part=j.part
"""


def language(text, declared):
    return source_language(community.article_language(text, declared or "und"))


def entry(row, validate):
    source = (
        (row["original"] or "").strip()
        if row["kind"] == "body"
        else row["original"] or ""
    )
    lang = language(source, row["declared"])
    identity = [row[k] for k in ("kind", "ref", "part")]
    raw = json.dumps(
        [*identity, lang, source, row["candidate_source"], row["candidate"]],
        ensure_ascii=False,
    )
    candidate = row["candidate"]
    segment = row["candidate_source"] or source
    return dict(
        kind=row["kind"],
        ref=row["ref"],
        part=row["part"],
        source=source,
        language=lang,
        reason=row["detail"],
        checked_at=row["checked_at"],
        token=hashlib.sha256(raw.encode()).hexdigest(),
        candidate=candidate,
        candidate_source=segment,
        checks=validate(segment, candidate, lang) if candidate else [],
    )


def approve(con, item, value, reason, checks):
    original, lang = item["source"], item["language"]
    ts = int(time.time())
    previous = con.execute(
        "SELECT translation FROM translation_memory WHERE language=? AND original=?",
        (lang, original),
    ).fetchone()
    con.execute(
        """INSERT INTO translation_reviews(language,original,previous,translation,reason,checks,approved_at)
                   VALUES(?,?,?,?,?,?,?)""",
        (
            lang,
            original,
            previous[0] if previous else item["candidate"] or "",
            value,
            reason,
            json.dumps(checks, ensure_ascii=False),
            ts,
        ),
    )
    con.execute(
        "INSERT OR REPLACE INTO translation_memory VALUES(?,?,?,?)",
        (lang, original, value, ts),
    )
    if lang == "en":
        con.execute("INSERT OR REPLACE INTO texts VALUES(?,?)", (original, value))
        con.execute(
            "DELETE FROM translation_tasks WHERE kind='official' AND ref=?", (original,)
        )
    for part, field in enumerate(("title", "excerpt")):
        for revision, declared in con.execute(
            f"SELECT id,lang FROM press_revisions WHERE {field}=?", (original,)
        ).fetchall():
            if language(original, declared) == lang:
                con.execute(
                    f"UPDATE press_revisions SET {field}_tr=? WHERE id=?",
                    (value, revision),
                )
                con.execute(
                    "DELETE FROM translation_tasks WHERE kind='press' AND ref=? AND part=?",
                    (str(revision), part),
                )
    con.create_function("strip_fragment", 1, str.strip)
    parts = con.execute(
        """SELECT r.id,p.pos,r.lang FROM press_parts p JOIN press_revisions r
            ON r.id=p.revision WHERE p.part_kind<>'literal'
            AND strip_fragment(substr(r.original,p.pos+1,p.length))=?""",
        (original,),
    )
    for revision, pos, declared in parts.fetchall():
        if language(original, declared) == lang:
            con.execute(
                "UPDATE press_parts SET translation=? WHERE revision=? AND pos=?",
                (value, revision, pos),
            )
            con.execute(
                "DELETE FROM translation_tasks WHERE kind='body' AND ref=? AND part=?",
                (str(revision), pos),
            )


def register(web, database, verify, validate):
    @web.route("/api/admin/ceviri-inceleme", methods=["GET", "POST"])
    def translation_review():
        verify()
        if request.method == "GET":
            offset = max(0, min(2**31 - 1, request.args.get("offset", 0, type=int)))
            limit = max(1, min(50, request.args.get("limit", 20, type=int)))
            with database() as con:
                con.execute("BEGIN")
                total = con.execute(
                    "SELECT count(*) FROM translation_tasks WHERE status='failed'"
                ).fetchone()[0]
                rows = con.execute(
                    _FIELDS
                    + """ WHERE j.status='failed' ORDER BY j.kind,j.ref,j.part
                    LIMIT ? OFFSET ?""",
                    (limit, offset),
                )
                return jsonify(
                    items=[entry(row, validate) for row in rows],
                    offset=offset,
                    total=total,
                )
        request.max_content_length = 262144
        data = request.get_json(silent=True)
        if (
            not isinstance(data, dict)
            or not all(
                isinstance(data.get(k), str)
                for k in ("kind", "ref", "token", "translation")
            )
            or type(data.get("part")) is not int
        ):
            abort(400)
        value, reason = data["translation"].strip(), data.get("reason", "")
        if (
            not value
            or len(value) > 32000
            or not isinstance(reason, str)
            or len(reason) > 2000
        ):
            abort(400)
        with database() as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute(
                _FIELDS
                + " WHERE j.kind=? AND j.ref=? AND j.part=? AND j.status IN ('failed','working')",
                (data["kind"], data["ref"], data["part"]),
            ).fetchone()
            if not row:
                return jsonify(error="Çeviri işi değişti. Listeyi yenileyin."), 409
            item = entry(row, validate)
            if not item["source"] or item["token"] != data["token"]:
                return jsonify(
                    error="Kaynak veya model önerisi değişti. Kaydı yeniden açın."
                ), 409
            checks = validate(item["source"], value, item["language"])
            if checks and not reason.strip():
                return jsonify(
                    error="Teknik farkı inceledikten sonra bir onay gerekçesi girin.",
                    checks=checks,
                ), 422
            approve(con, item, value, reason.strip(), checks)
        return jsonify(ok=True)
