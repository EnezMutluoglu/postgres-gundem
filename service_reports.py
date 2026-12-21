"""Current service advisories, kept separate from the PostgreSQL bulletin."""

import json
import logging
import re
import time

from flask import jsonify

import service_feeds
from upgrade_reports import translated

logger = logging.getLogger(__name__)

ROLES = {
    "PostgreSQL": "Veritabanı",
    "Patroni": "Otomatik failover ve küme yönetimi",
    "etcd": "Lider seçimi ve küme yapılandırması",
    "HAProxy": "Bağlantıların doğru PostgreSQL düğümüne yönlendirilmesi",
    "PgBouncer": "Bağlantı havuzu",
    "Keepalived": "Sanal IP ve proxy yüksek erişilebilirliği",
    "pgBackRest": "Yedekleme, WAL arşivleme ve zaman noktasına kurtarma",
    "pgBadger": "PostgreSQL günlük ve sorgu analizi",
    "GitLab CE": "GitLab Community Edition · Kendi sunucunuzdaki GitLab kurulumu",
}


def setup(con):
    con.execute("""CREATE TABLE IF NOT EXISTS service_cves(
        service TEXT NOT NULL, cve TEXT NOT NULL, data TEXT NOT NULL,
        PRIMARY KEY(service, cve))""")


def refresh(db, queue_official, source_status):
    for index, service in enumerate(service_feeds.PRODUCTS):
        if index:
            time.sleep(6)  # NVD public API request interval.
        source = "cve:" + service
        try:
            rows = service_feeds.collect(service)
            # Replace only after the complete feed has been verified, including withdrawals.
            with db() as con:
                con.execute("DELETE FROM service_cves WHERE service=?", (service,))
                for row in rows:
                    con.execute(
                        "INSERT INTO service_cves VALUES(?,?,?)",
                        (service, row["id"], json.dumps(row, ensure_ascii=False)),
                    )
                    queue_official(con, {"kind": "security", "title": row["title"]})
            source_status(source)
        except Exception as exc:
            logger.exception("CVE kaynağı yenilenemedi: %s", service)
            source_status(source, exc)


def worker(db, queue_official, source_status):
    while True:
        try:
            refresh(db, queue_official, source_status)
        except Exception:
            logger.exception("Servislerin CVE kontrolü kesildi")
        time.sleep(7200)


def report(con, editorial):
    services = []
    for name, role in ROLES.items():
        source = "security" if name == "PostgreSQL" else "cve:" + name
        status = con.execute(
            "SELECT success,error FROM sources WHERE name=?", (source,)
        ).fetchone()
        services.append(
            {
                "name": name,
                "role": role,
                "success": status[0] if status else None,
                "error": bool(status and status[1]),
            }
        )
    state = dict(
        con.execute(
            "SELECT key,value FROM state WHERE key IN ('versions','security_ids')"
        )
    )
    # Historical bulletin entries can outlive the publisher's current advisory index.
    active = set(json.loads(state["security_ids"])) if "security_ids" in state else None
    items = []
    for service, raw in con.execute("""
        SELECT 'PostgreSQL', data FROM items WHERE source='security'
        UNION ALL SELECT service, data FROM service_cves
    """):
        item = json.loads(raw)
        score = item.get("score")
        if (
            not isinstance(score, (int, float))
            or not 7 <= score <= 10
            or not re.fullmatch(r"CVE-\d{4}-\d{4,}", item["id"])
            or not item.get("matrix")
            or (
                service == "PostgreSQL"
                and active is not None
                and item["id"] not in active
            )
        ):
            continue
        item["service"] = service
        item["tr"] = translated(con, item["title"], editorial)
        item["details"] = [
            {"source": s, "tr": translated(con, s, editorial)}
            for s in [
                item.pop("summary", ""),
                *item.pop("scope", []),
                *item.pop("notes", []),
            ]
            if s
        ]
        items.append(item)
    items.sort(
        key=lambda row: (row.get("date", ""), row["score"], row["id"]), reverse=True
    )
    return {
        "services": services,
        "items": items,
        "versions": json.loads(state.get("versions", "{}")),
    }


def register(web, db, editorial):
    @web.get("/api/cve")
    def service_report():
        with db() as con:
            con.execute("BEGIN")
            return jsonify(report(con, editorial))
