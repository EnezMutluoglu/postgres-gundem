"""Single-process bulletin service. SQLite keeps the last successful source snapshots."""

import json
import logging
import os
import re
import sqlite3
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

from flask import Flask, abort, jsonify, render_template, request, send_from_directory
from waitress import serve
from langdetect import DetectorFactory, LangDetectException, detect_langs
from archive import archive
from admin import register
import catalog
import dba_review
import service_reports
import upgrade_reports

import feeds
import community
import news_search
import translation_jobs as tasks

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("GUNDEM_DATA", ROOT / ".data"))
MODEL = os.environ.get("GUNDEM_MODEL_URL", "http://127.0.0.1:18081")
MODEL_TIMEOUT = int(os.environ.get("GUNDEM_MODEL_TIMEOUT", "200"))
PORT = int(os.environ.get("GUNDEM_PORT", "8080"))
SOURCES = {
    "releases": "Sürüm duyuruları",
    "maintenance": "Bakım sürümü arşivi",
    "security": "Güvenlik kayıtları",
    "notes": "Geliştirme notları",
    "commitfest": "CommitFest",
    "pgxn": "PGXN",
    "contrib": "Birlikte dağıtılan eklentiler",
    "versions": "Sürüm dizini",
}
EDITORIAL = json.loads((ROOT / "turkish.json").read_text(encoding="utf-8"))
app = Flask(__name__)
work = threading.Event()
DetectorFactory.seed = 0


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def db():
    con = sqlite3.connect(DATA / "gundem.sqlite", timeout=30)
    con.row_factory = sqlite3.Row
    try:
        with con:
            yield con
    finally:
        con.close()


def initialize():
    DATA.mkdir(parents=True, exist_ok=True)
    with db() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript("""
          CREATE TABLE IF NOT EXISTS items(id TEXT PRIMARY KEY, source TEXT NOT NULL, data TEXT NOT NULL, seq INTEGER NOT NULL, observed TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS item_history(id TEXT NOT NULL,source TEXT NOT NULL,data TEXT NOT NULL,seq INTEGER NOT NULL,observed TEXT NOT NULL,PRIMARY KEY(id,seq));
          INSERT OR IGNORE INTO item_history SELECT id,source,data,seq,observed FROM items;
          CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS texts(original TEXT PRIMARY KEY, translation TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS sources(name TEXT PRIMARY KEY, success TEXT, error TEXT);
        """)
        tasks.setup(con)
        community.setup(con)
        news_search.setup(con)
        catalog.setup(con)
        service_reports.setup(con)
        upgrade_reports.setup(con)
        # Apply the same checks to translations produced by earlier releases.
        stale = [
            (original, translation)
            for original, translation in con.execute(
                """SELECT original,translation FROM texts WHERE translation<>''
                   AND NOT EXISTS (SELECT 1 FROM translation_reviews h WHERE h.language='en'
                       AND h.original=texts.original AND h.translation=texts.translation)"""
            )
            if EDITORIAL.get(original) != translation
            and (
                not terms_preserved(glossary_for(original), translation)
                or not reasons_supported(original, translation)
                or not safe_instruction(original, translation)
            )
        ]
        con.executemany(
            "UPDATE texts SET translation='' WHERE original=? AND translation=?", stale
        )
        if tasks.import_existing(con, EDITORIAL):
            for (raw,) in con.execute("SELECT data FROM item_history"):
                queue_official(con, json.loads(raw))
        con.executemany(
            "DELETE FROM translation_memory WHERE language='en' AND original=? AND translation=?",
            stale,
        )
        con.executemany(
            """INSERT OR IGNORE INTO translation_tasks(kind,ref,part,attempts,status,due,detail)
               VALUES('official',?,0,0,'queued',0,'')""",
            ((source,) for source, _ in stale if source not in EDITORIAL),
        )
        tasks.sync_editorial(con, EDITORIAL)


def queue_official(con, item):
    for source in set(text_fields(item)) - EDITORIAL.keys():
        con.execute(
            """INSERT OR IGNORE INTO translation_tasks(kind,ref,part,attempts,status,due,detail)
            SELECT 'official',?,0,0,'queued',0,'' WHERE NOT EXISTS
            (SELECT 1 FROM texts WHERE original=? AND translation<>'')""",
            (source, source),
        )


def save(source, items):
    with db() as con:
        con.execute("BEGIN IMMEDIATE")
        seq = con.execute("SELECT coalesce(max(seq),0) FROM items").fetchone()[0]
        initial_seq = seq
        for item in items:
            data = json.dumps(item, sort_keys=True, ensure_ascii=False)
            old = con.execute(
                "SELECT data FROM items WHERE id=?", (item["id"],)
            ).fetchone()
            if old and old[0] == data:
                continue
            seq += 1
            row = (item["id"], source, data, seq, now())
            con.execute("INSERT INTO item_history VALUES(?,?,?,?,?)", row)
            upgrade_reports.mark(con, seq, item, json.loads(old[0]) if old else None)
            queue_official(con, item)
            con.execute(
                "INSERT OR REPLACE INTO items VALUES(?,?,?,?,?)",
                row,
            )
    if seq != initial_seq:
        work.set()


def state(key, value):
    with db() as con:
        con.execute(
            "INSERT OR REPLACE INTO state VALUES(?,?)", (key, json.dumps(value))
        )


def source_status(source, error=None):
    with db() as con:
        if error:
            con.execute(
                "INSERT INTO sources(name,error) VALUES(?,?) ON CONFLICT(name) DO UPDATE SET error=excluded.error",
                (source, str(error)[:180]),
            )
        else:
            con.execute(
                "INSERT OR REPLACE INTO sources VALUES(?,?,NULL)", (source, now())
            )


def collect(source):
    if source == "versions":
        state("versions", feeds.versions())
    elif source == "maintenance":
        with db() as con:
            known = {
                r[0]
                for r in con.execute("SELECT id FROM items WHERE source='maintenance'")
            }
        errors = []
        for major, info in reversed(list(feeds.versions().items())):
            if (
                not major.isdecimal()
                or int(major) < 15
                or info["latest"] == f"{major}.0"
            ):
                continue
            try:
                entries = feeds.maintenance_index(major)
                if info["latest"] not in entries:
                    errors.append(info["latest"])
                for version, url in entries.items():
                    if f"bakim:{version}" in known:
                        continue
                    try:
                        save(source, [feeds.maintenance_note(version, url)])
                    except Exception:
                        logging.exception("Bakım sürümü okunamadı: %s", version)
                        errors.append(version)
            except Exception:
                logging.exception("Bakım sürümü dizini okunamadı: %s", major)
                errors.append(major)
        if errors:
            raise ValueError("Bakım kaydı bekleniyor: " + ", ".join(errors))
    elif source == "security":
        errors = []
        index = feeds.security_index()
        state("security_ids", [info["cve"] for info in index])
        # Publish individual verified advisories even if another page is temporarily unavailable.
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = [pool.submit(feeds.advisory, i) for i in index]
            for task in as_completed(jobs):
                try:
                    save(source, [task.result()])
                except Exception as exc:
                    errors.append(exc)
        if errors:
            raise ValueError(f"{len(errors)} güvenlik kaydı okunamadı") from errors[0]
    elif source == "commitfest":
        rows = feeds.proposals()
        with db() as con:
            tracked = {
                r[0]
                for r in con.execute("SELECT id FROM items WHERE source='commitfest'")
            }
        save(source, [r for i, r in enumerate(rows) if i < 12 or r["id"] in tracked])
    else:
        get = {
            "releases": feeds.releases,
            "notes": feeds.development,
            "pgxn": feeds.community_extensions,
            "contrib": feeds.bundled_extensions,
        }[source]
        save(source, get())


def refresh():
    state("attempt", now())
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {pool.submit(collect, src): src for src in SOURCES}
        for job in as_completed(jobs):
            src = jobs[job]
            try:
                job.result()
                source_status(src)
            except Exception as exc:
                logging.exception("Kaynak yenilenemedi: %s", src)
                source_status(src, exc)
    state("completed", now())


def hourly():
    while True:
        start = time.monotonic()
        try:
            refresh()
            upgrade_reports.recheck_notes(db, save)
        except Exception:
            logging.exception("Güncelleme kesildi")
        time.sleep(max(1, 3600 - (time.monotonic() - start)))


def text_fields(item):
    if item["kind"] in ("security", "dev") and not item.get("fixed_text"):
        yield item["title"]
    if item.get("summary"):
        yield item["summary"]
    for key in ("scope", "notes"):
        yield from (s for s in item.get(key, []) if s not in item.get("verbatim", ()))


# The Turkish patterns allow case endings and plural forms, including kaydı/kayıtları.
GLOSSARY = [
    ("maintenance update", "bakım güncellemesi", r"bakım güncelleme"),
    ("maintenance release", "bakım sürümü", r"bakım sürüm"),
    ("maintenance window", "bakım penceresi", r"bakım pencere"),
    ("minor release", "bakım sürümü", r"bakım sürüm"),
    ("security update", "güvenlik güncellemesi", r"güvenlik güncelleme"),
    ("standby server", "bekleme sunucusu", r"bekleme sunucu"),
    ("primary server", "birincil sunucu", r"birincil sunucu"),
    ("WAL record", "WAL kaydı", r"WAL kay(?:dı|ıt\b|ıtlar|ıtta)"),
    ("logical replication", "mantıksal çoğaltma", r"mantıksal çoğaltma"),
    ("query planner", "sorgu planlayıcısı", r"sorgu planlayıcı"),
    ("row-level security", "satır düzeyinde güvenlik", r"satır düzeyinde güvenli[kğ]"),
    ("release candidate", "sürüm adayı", r"sürüm aday"),
    ("full backup", "tam yedek", r"tam (?:bir )?yede[kğ]"),
    ("patch", "yama", r"yama"),
    ("temporary table", "geçici tablo", r"geçici tablo"),
    ("connection pool", "bağlantı havuzu", r"bağlantı havuz"),
    ("fan out", "işi paralel olarak dağıtmak", r"(?:paralel|dağıt|dağıl|dallan|yayıl)"),
    ("system catalog", "sistem kataloğu", r"sistem katalog|sistem kataloğ"),
    ("recovery", "kurtarma", r"kurtar"),
    ("read-only transaction", "salt okunur işlem", r"salt okunur işlem"),
    ("release notes", "sürüm notları", r"sürüm not"),
    ("replication slot", "çoğaltma yuvası", r"(?:çoğaltma|replikasyon) (?:yuva|slot)"),
    ("transaction block", "işlem bloğu", r"işlem blo[kğ]"),
    (
        "self-deadlock",
        "kendi kendini kilitleme",
        r"kendi (?:kendini kilitle|kendine kilitlen)",
    ),
    ("deadlock", "karşılıklı kilitlenme", r"(?:karşılıklı kilitlenme|ölü kilit)"),
    ("isolation level", "yalıtım düzeyi", r"(?:yalıtım|izolasyon) (?:düzey|seviye)"),
]


def glossary_for(original):
    # SQL syntax remains English even when the surrounding prose uses the glossary.
    prose = original.replace("SET TRANSACTION ISOLATION LEVEL", "")
    prose = re.sub(r"\b(?:[\w.-]+/)+[\w.-]+\.\w+\b", "", prose)
    return [
        term
        for term in GLOSSARY
        if re.search(
            (r"(?<!self-)" if term[0] == "deadlock" else "")
            + r"\b"
            + re.escape(term[0])
            + r"(?:es|s)?\b",
            prose,
            re.IGNORECASE,
        )
    ]


def terms_preserved(terms, translation):
    return all(
        re.search(r"\b" + pattern, translation, re.IGNORECASE)
        for _, _, pattern in terms
    )


SENTENCE_BREAK = re.compile(r"(?<!\be\.g\.)(?<!\bi\.e\.)(?<!\.\.\.)(?<=[.!?])\s+", re.I)
TR_REASON = re.compile(
    r"\b(?:amaçlı|amacıyla|amaçlarıyla|gerekçesiyle|gerekçeleriyle|nedeniyle|nedenleriyle|"
    r"sebebiyle|dolayı|çünkü|böylece|bu sayede|aksi (?:halde|takdirde)|"
    r"tedbiren|ihtiyaten|her ihtimale karşı|(?:önlem|tedbir)i? olarak|"
    r"(?<!dahil )(?<!dâhil )\w+(?:mak|mek|ması|mesi|[dt][ıiuü]ğ[ıiuü]) (?:için|üzere))\b",
    re.IGNORECASE,
)
EN_REASON = re.compile(
    r"\b(?:because|due to|owing to|in order to|so (?:that|as to|the|it|they|future|[\w-]+ can)|as a precaution|"
    r"thereby|therefore|otherwise|in case|as a safeguard|this (?:prevents|allows|ensures)|"
    r"as a .{0,32}?measure|for (?:[\w-]+ ){0,3}(?:reasons?|purposes?)|for \w+ing|"
    r"to (?:avoid|prevent|protect|preserve|ensure|allow|enable|keep|reduce|improve|"
    r"mitigate|recover|fix|resolve|address|restore|reload|support|maintain|make|detect|"
    r"rename|mark|prove|access|free|invoke|remove|verify|store|add|persuade|compile|permit|"
    r"benefit from|guarantee|not generate|understand|load|call|calculate|compute|"
    r"determine|warn|get|give|upgrade|size)|so (?:[\w-]+ ){1,3}do not need|"
    r"for (?:graceful (?:but fast )?server shutdown|[\w-]+ switchover)|"
    r"leading to|thus|since (?:the|this|it|they|we|you))\b|"
    r"^since [\w-]+ (?:will|can|does|was|has|is)\b|^(?:to \w+[^.!?]*|for [\w -]+),|"
    r"^to use [\w .+-]+ (?:is|are) required\b",
    re.IGNORECASE,
)
TR_SECURITY_REASON = re.compile(
    r"\b(?:bir )?güvenlik (?:amaçlı|amacıyla|amaçlarıyla|amaçları (?:için|nedeniyle)|açısından|adına|"
    r"(?:neden|sebe[bp]|gerekçe)\w*(?:yle|la|le)|için|"
    r"(?:önlem(?:i|leri)|tedbir(?:i|leri)) olarak)\b|\bgüvenliğ\w* (?:için|(?:sağlamak|korumak|artırmak) için)",
    re.IGNORECASE,
)
EN_INSTRUCTION = re.compile(
    r"(?:^|[,.!?]\s*)(?:(?:please|always|never|do not) )?(?:take|back up|apply|update|upgrade|"
    r"install|run|restart|stop|start|check(?!\()|verify(?!\()|use|add|remove|set(?! of\b)|enable|disable|"
    r"create|rebuild|reindex|execute|ensure|replace|restore|revoke|make sure)\b|"
    r"\b(?:must|should|needs? to|(?:is|are) required|we recommend)\b",
    re.IGNORECASE,
)
EN_SECURITY_REASON = re.compile(
    r"\bfor (?:security|safety)(?: (?:reasons?|purposes?)\b|(?=[,.!?:;]|$))|"
    r"\bfor (?:your|their|its) (?:own )?safety\b|"
    r"\bas a (?:security|safety) (?:measure|precaution)\b|"
    r"\bon security grounds\b|\bin the interests of safety\b|"
    r"\bto (?:ensure|improve|enhance|maintain) (?:\w+ ){0,2}(?:security|safety)\b",
    re.IGNORECASE,
)

# A different stated purpose must not license an invented operational justification.
MOTIVE_PAIRS = (
    (
        r"veri kaybını (?:önlemek|engellemek) için",
        r"(?:prevent|avoid) (?:losing data|data loss)",
    ),
    (
        r"performansı (?:artırmak|iyileştirmek) için",
        r"(?:improve|boost|increase) performance",
    ),
    (
        r"tedbiren|ihtiyaten|her ihtimale karşı|(?:önlem|tedbir) olarak",
        r"precaution|precautionary measure|just in case|to be safe|safety measure",
    ),
)


def translated_sentences(translation, count):
    sentences = SENTENCE_BREAK.split(translation)
    if len(sentences) != count:
        lines = translation.splitlines()
        if len(lines) == count and all(line.strip() for line in lines):
            return lines
    return sentences


def reasons_supported(original, translation):
    # These describe a feature or its importance, not a reason to execute a command.
    if not SENTENCE_BREAK.search(original):
        if re.search(r"\bfor (?:[\w-]+ ){0,5}network security\b", original, re.I):
            translation = re.sub(
                r"\bağ güvenliği için\b", "ağ güvenliğine yönelik", translation, flags=re.I
            )
        if re.match(r"Given the security relevance\b", original, re.I):
            if re.search(r"\b(?:rağmen|karşın)\b", translation, re.I):
                return False
            translation = re.sub(
                r"\bgüvenlik açısından (?=önem)", "", translation, flags=re.I
            )
    security_reason = EN_SECURITY_REASON.search(original)
    translated_security = TR_SECURITY_REASON.search(translation)
    reason = TR_REASON.search(translation)
    instruction = EN_INSTRUCTION.search(original)
    # A second sentence appended to a simple command may explain it without any causal marker.
    if (
        instruction
        and len(original.split()) <= 35
        and SENTENCE_BREAK.search(translation)
        and not SENTENCE_BREAK.search(original)
        and not re.search(r"[,;:]|\b(?:and|or)\b", original, re.IGNORECASE)
        and not (security_reason or EN_REASON.search(original))
    ):
        return False
    if not (translated_security or security_reason or (reason and instruction)):
        return True
    sources = SENTENCE_BREAK.split(original)
    if len(sources) > 1:
        targets = translated_sentences(translation, len(sources))
        return len(sources) == len(targets) and all(
            reasons_supported(en, tr) for en, tr in zip(sources, targets)
        )
    # Mentioning a security update does not supply a reason for an instruction.
    if bool(translated_security) != bool(security_reason):
        return False
    if security_reason and translated_security:
        negated_source = re.search(
            r"\bnot\s+$", original[: security_reason.start()], re.IGNORECASE
        )
        negated_target = re.match(
            r"\s+değil\b", translation[translated_security.end() :], re.IGNORECASE
        )
        if bool(negated_source) != bool(negated_target):
            return False
    if not reason:
        return True
    for target, source in MOTIVE_PAIRS:
        if re.search(target, translation, re.IGNORECASE) and not re.search(
            source, original, re.IGNORECASE
        ):
            return False
    return bool(security_reason or EN_REASON.search(original))


def normalize_translation(original, translation):
    translation = normalize_terms(original, translation)
    # A detached introductory adjunct can be removed without rewriting the action.
    # Leave ambiguous clauses to the retry, including source reasons expressed differently.
    prefix = TR_SECURITY_REASON.match(translation)
    if (
        prefix
        and translation[prefix.end() :].startswith(", ")
        and EN_INSTRUCTION.search(original)
        and not SENTENCE_BREAK.search(original)
        and not re.search(
            r"\b(?:for|to|as|against|without|secur\w*|safe\w*|protect\w*|precaution\w*)\b",
            original,
            re.IGNORECASE,
        )
        and not EN_REASON.search(original)
    ):
        action = translation[prefix.end() + 2 :].lstrip()
        first_word = re.match(r"\w+", action)
        if first_word and first_word[0] not in original:
            action = ("İ" if action[0] == "i" else action[0].upper()) + action[1:]
        if action:
            translation = action
    return translation


def normalize_terms(original, translation):
    if re.search(r"\bCOPY\b", original):
        translation = re.sub(r"\bKOPY\b", "COPY", translation)
    if "LATEST POSTS" in original:
        translation = translation.replace("EN SON YAYILAR", "SON YAZILAR")
    # Keep the model's case endings. When both meanings occur, let the glossary retry
    # resolve the context instead of editing a potentially legitimate backup or main server.
    for source, competing, modifier, preferred in (
        (
            r"maintenance updates?",
            r"backups?|back-ups?|back up",
            r"yedekleme(?=\s+güncelleme)",
            "bakım",
        ),
        (r"primary servers?", r"main|master", r"ana(?=\s+sunucu)", "birincil"),
        (r"superuser", r"system administrator", r"sistem yöneticisi \(superuser\)", "süper kullanıcı"),
    ):
        if re.search(rf"\b{source}\b", original, re.IGNORECASE) and not re.search(
            rf"\b(?:{competing})\b", original, re.IGNORECASE
        ):
            translation = re.sub(
                rf"\b{modifier}",
                lambda m, word=preferred: (
                    word.capitalize() if m[0][0].isupper() else word
                ),
                translation,
                flags=re.IGNORECASE,
            )
    return translation


def model_text(original, *, explicit_terms=False, literal=False, source_lang="en"):
    if os.getenv("GUNDEM_TRANSLATOR") == "gemma":
        glossary = "\n".join(f"{en} = {tr}" for en, tr, _ in glossary_for(original))
        text = re.sub(r"<(?:start_of_turn|end_of_turn|bos|eos)>", "", original)
        instruction = (
            "Translate the following PostgreSQL text from English into Turkish for a "
            "database administrator. Preserve versions, commands, negations and all "
            "conditions. Use only reasons explicitly given. Reply with only the translation."
        )
        # Greedy decoding repeats the same error on identical retry prompts.
        if tasks.recovery_attempt():
            instruction = (
                f"Translate the {source_lang} text below into natural Turkish for a DBA. "
                "Copy all product names, identifiers, options, diagnostics, CVE IDs, "
                "numbers and versions exactly, including repetitions. "
                "Keep conditions and negations explicit. Do not explain, expand abbreviations, "
                "add reasons or repeat these instructions. Output only the translated text."
            )
        elif source_lang != "en":
            instruction = instruction.replace(
                "from English",
                f"from the source language (language code: {source_lang})",
            )
        if glossary:
            instruction += "\nTerminology:\n" + glossary
        if re.search(r"\[\[T\d+\]\]", text):
            instruction += (
                "\nKeep each numbered placeholder such as [[T0]] exactly once. "
                "It stands for a literal identifier or number. Never expand or omit it."
            )
        if literal and tasks.recovery_attempt():
            instruction += (
                "\nTranslate literally, without paraphrasing or adding a reason."
            )
        elif explicit_terms or literal:
            instruction += (
                "\nUse the given Turkish terms with natural inflection. "
                "Translate an imperative as a polite imperative. Translate 'commit' "
                "in its database sense. Never insert a precaution or purpose."
            )
            if literal:
                instruction += "\nRetain the original sentence structure and SQL keywords verbatim."
        prompt = (
            "<start_of_turn>user\n"
            + instruction
            + "\n\nText:\n"
            + text
            + "<end_of_turn>\n<start_of_turn>model\n"
        )
        payload = {
            "prompt": prompt,
            "temperature": 0,
            "n_predict": 640,
            "stop": ["<end_of_turn>"],
        }
        req = Request(
            MODEL + "/completion",
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(req, timeout=tasks.timeout(MODEL_TIMEOUT)) as response:
            result = json.load(response)
        answer = result["content"].strip()
        tasks.candidate(original, answer)
        if not answer or result.get("stop_type") == "limit" or result.get("truncated"):
            raise ValueError("Eksik çeviri")
        return answer
    if source_lang != "en":
        raise ValueError("Çok dilli çeviri için yerel TranslateGemma modeli gerekiyor")
    if os.getenv("GUNDEM_TRANSLATOR") == "opus":
        req = Request(
            MODEL + "/translate",
            data=json.dumps({"text": original}).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urlopen(req, timeout=tasks.timeout(MODEL_TIMEOUT)) as result:
            answer = json.load(result)["text"].strip()
        tasks.candidate(original, answer)
        if not answer or (answer == original and len(original.split()) > 4):
            raise ValueError("Eksik çeviri")
        return answer
    messages = [{"role": "system", "content": "en-tr"}]
    if explicit_terms and (terms := glossary_for(original)):
        messages[0]["content"] = (
            "You are an expert at translating text from English to Turkish. "
            "Translate the PostgreSQL text using the following terminology. "
            "Inflect the Turkish terms naturally. Keep identifiers unchanged. "
            "Return only the translation.\n"
            + "\n".join(f"{en} = {tr}" for en, tr, _ in terms)
        )
    if literal:
        # Riva's native translation template accepts paired examples.
        messages.extend(
            [
                {"role": "user", "content": "Restart the service."},
                {"role": "assistant", "content": "Hizmeti yeniden başlatın."},
                {
                    "role": "user",
                    "content": "To reload the configuration, restart the service.",
                },
                {
                    "role": "assistant",
                    "content": "Yapılandırmayı yeniden yüklemek için hizmeti yeniden başlatın.",
                },
            ]
        )
    messages.append({"role": "user", "content": original})
    prompt = {
        "messages": messages,
        "temperature": 0,
        "max_tokens": min(1400, max(120, len(original))),
        "stream": False,
    }
    req = Request(
        MODEL + "/v1/chat/completions",
        data=json.dumps(prompt).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urlopen(req, timeout=tasks.timeout(MODEL_TIMEOUT)) as result:
        choice = json.load(result)["choices"][0]
    answer = choice["message"]["content"].strip()
    tasks.candidate(original, answer)
    if (
        not answer
        or choice.get("finish_reason") == "length"
        or (answer == original and len(original.split()) > 4)
    ):
        raise ValueError("Eksik çeviri")
    return answer


TECHNICAL = re.compile(
    r"(?<![a-zA-Z0-9_])(?:CVE-\d{4}-\d+|\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)+|"
    r"(?:Africa|America|Antarctica|Arctic|Asia|Atlantic|Australia|Europe|Indian|Pacific)/(?:[\w+-]+/)*[\w+-]+|"
    r"log_checkpoints\s*=\s*(?:on|off)|"
    r"[a-z][a-z\d]*_[a-z\d_]+|SET TRANSACTION ISOLATION LEVEL|PG(?=\s+\d)|(?i:PostgreSQL|Postgres|PL/pgSQL|WAL|VACUUM|REINDEX|REPACK|GiST|GIN|SQL Server|SQL|FDW|pgvector|libpq))(?![a-zA-Z0-9_])"
)
SQL_NEGATIONS = re.compile(
    r"\b(?:AND-NOT|IS NOT DISTINCT FROM|NULLS NOT DISTINCT|WHEN NOT MATCHED(?: BY (?:SOURCE|TARGET))?|NOT IN|"
    r"NOT(?= on nullable\b| operator\b)|NOT (?:NULL|DEFERRABLE|ENFORCED|EXISTS)|(?i:not-null))\b"
)
OPTION = re.compile(r"(?<![\w-])-{1,2}[a-zA-Z]\w*(?:-\w+)+\b")
PRODUCT_RELEASE = re.compile(
    r"\b(?:PostgreSQL|Postgres|PG|PostGIS(?: Tiger Geocoder)?|pgvector|pgBackRest|CloudNativePG|Citus)"
    r"\s+v?\d+(?:\.\d+)*(?:(?:rc|beta)\d+)?\b",
    re.I,
)
MASKABLE = re.compile(
    "|".join((OPTION.pattern, SQL_NEGATIONS.pattern, f"(?i:{PRODUCT_RELEASE.pattern})", TECHNICAL.pattern))
)


def comparable_texts(source, target):
    source = re.sub(r"\bPostgeSQL(?= \d+\b)", "PostgreSQL", source)
    # In a time-zone history, post-1970 and 1970 sonrası refer to the same year.
    source, target = (re.sub(r"\b(pre|post)-(?=[12]\d{3}\b)", r"\1 ", t) for t in (source, target))
    # Markdown can escape an underscore in a PostgreSQL identifier.
    source, target = (re.sub(r"(?<=\w)\\_(?=\w)", "_", t) for t in (source, target))
    # The letter following a speedup is a unit, not part of a version identifier.
    source, target = (re.sub(r"(?<=\d)[x×](?!\w)", " ", t) for t in (source, target))
    source, target = (re.sub(r"\bFDWs\b", "FDW", t) for t in (source, target))
    source = re.sub(r"(?<=[a-z])PostgreSQL\b", " PostgreSQL", source)
    # A localized thousands separator must not turn a source quantity into an extra version.
    left = r"(?<![\w.,#-])"
    right = r"(?=[^\w.,]|[.,](?!\d)|$)"
    amounts = left + r"(?:\d{1,3}(?:[, \u00a0\u202f]\d{3})+|\d{4,}|\d{1,3}k)" + right

    def digits_of(number):
        return re.sub(r"\D", "", number) + ("000" if number.endswith("k") else "")

    quantities = {}
    for number in re.findall(amounts, source):
        digits = digits_of(number)
        groups = re.findall(r".{1,3}", digits[::-1])
        dotted = ".".join(groups)[::-1]
        if dotted not in source:
            quantities[digits] = dotted
    if not quantities:
        return source, target

    def localized(match):
        return quantities.get(digits_of(match[0]), match[0])

    return re.sub(amounts, localized, source), re.sub(amounts, localized, target)


def identifiers_preserved(source, target):
    def identifiers(text):
        return sorted(
            "postgresql"
            if word.casefold() in ("pg", "postgres", "postgresql")
            else word.casefold()
            for word in TECHNICAL.findall(text)
        )

    source, target = comparable_texts(source, target)
    return (
        identifiers(source) == identifiers(target)
        and sorted(OPTION.findall(source)) == sorted(OPTION.findall(target))
        and not any(missing_sql_negations(source, target))
    )


def versions_preserved(source, target):
    source, target = comparable_texts(source, target)
    major_reference = (
        r"\b(?:PostgreSQL|Postgres|PG)\s+(?:version\s+)?(\d{1,2})(?!\w|\.\d)"
    )
    majors = set(re.findall(major_reference, source, re.I))
    if majors and set(re.findall(major_reference, target, re.I)) - majors:
        return False

    def versions(text):
        return [
            n
            for n in re.findall(r"(?<![\d.])\d+(?:\.\d+)*(?!\d)", text)
            if "." in n or n in majors
        ]

    return versions(source) == versions(target)


def masked_translation(original, *, source_lang="en", literal=False):
    values = []
    # Existing literal placeholders in a news article must never be mistaken for ours.
    if "[[T" in original:
        raise ValueError("Kaynak metin çeviri yer tutucusu içeriyor")

    def mark(match):
        values.append(match[0])
        return f"[[T{len(values) - 1}]]"

    masked = MASKABLE.sub(mark, original)
    result = model_text(
        masked, explicit_terms=True, literal=literal, source_lang=source_lang
    )
    # The model sometimes drops one closing bracket. Still require each index exactly once.
    markers = re.compile(r"\[\[\s*T\s*(\d+)\s*\](?:\]|(?=\W|$))")

    def restore_token(match):
        index = int(match[1])
        return values[index] if index < len(values) else match[0]

    restored = markers.sub(restore_token, result)
    tasks.candidate(original, restored)
    if "[[T" in restored or sorted(markers.findall(result)) != sorted(
        str(i) for i in range(len(values))
    ):
        raise ValueError("Teknik terim çeviride korunmadı")
    return restored


def translate_sentences(pieces, guided):
    parts = [translate(p, guided=guided) for p in pieces]
    result = " ".join(parts)
    # Preserve alignment across restarts when a single source sentence became several.
    if len(SENTENCE_BREAK.split(result)) != len(parts):
        return "\n".join(" ".join(part.splitlines()) for part in parts)
    return result


def translate(original, *, guided=False):
    # A reviewed sentence may also occur inside a longer archived article.
    if original in EDITORIAL:
        return EDITORIAL[original]
    spans = list(community.literal_spans(original))
    if spans:
        return community.translate_gaps(
            original, spans, lambda gap: translate(gap, guided=guided)
        )
    upgrade = re.fullmatch(
        r"Upgrade from (\d+(?:\.\d+)+) to (\d+(?:\.\d+)+)\.", original
    )
    if upgrade:
        return f"{upgrade[1]} sürümünden {upgrade[2]} sürümüne yükseltin."
    unaffected = re.fullmatch(
        r"PostgreSQL (\d+(?:\.\d+)*) is (?:unaffected|not affected)\.", original
    )
    if unaffected:
        return f"PostgreSQL {unaffected[1]} bu sorundan etkilenmez."
    if len(original) > 1000 or guided:
        pieces = SENTENCE_BREAK.split(original)
        if len(pieces) > 1:
            return translate_sentences(pieces, guided)
    terms = glossary_for(original)
    try:
        answer = (
            model_text(original, explicit_terms=True, literal=True)
            if guided
            else model_text(original)
        )
        result = normalize_translation(original, answer)
    except ValueError:
        if not terms:
            raise
        result = ""
    identifiers_ok = identifiers_preserved(original, result) and versions_preserved(
        original, result
    )
    reasons_ok = reasons_supported(original, result)
    safe = safe_instruction(original, result)
    if (
        result
        and identifiers_ok
        and terms_preserved(terms, result)
        and reasons_ok
        and safe
    ):
        return result
    if result and not identifiers_ok:
        result = masked_translation(original, literal=not reasons_ok)
    elif reasons_ok and safe:
        result = model_text(original, explicit_terms=True)
    else:
        result = model_text(original, explicit_terms=True, literal=not guided)
    result = normalize_translation(original, result)
    tasks.candidate(original, result)
    if not identifiers_preserved(original, result) or not versions_preserved(
        original, result
    ):
        raise ValueError("Çevirideki sürüm veya terim uyuşmuyor")
    if not terms_preserved(terms, result):
        raise ValueError("PostgreSQL terimi sözlükteki karşılığıyla çevrilmedi")
    if not reasons_supported(original, result):
        pieces = SENTENCE_BREAK.split(original)
        if len(pieces) > 1:
            return translate_sentences(pieces, guided)
        raise ValueError("Çevirideki gerekçe kaynak cümleyle uyuşmuyor")
    if not safe_instruction(original, result):
        raise ValueError("Sürüm sırası veya talimatın anlamı doğrulanamadı")
    return result


def translated_roster(original):
    labels = {"Speakers:": "Konuşmacılar:", "Volunteers:": "Gönüllüler:"}
    parts = re.split(r"(Speakers:|Volunteers:)", original)
    if len(parts) == 1 or parts[0].strip():
        return None
    for names in parts[2::2]:
        words = names.split()
        if not words or not all(
            re.fullmatch(r"[^\W\d_]+(?:[-'’][^\W\d_]+)*,?", w)
            and (w[0].isupper() or w in ("de", "da", "van", "von"))
            for w in words
        ):
            return None
    return "".join(labels.get(p, p) for p in parts)


FR_PRESS = {
    "Qui renvoi les données suivantes :": "Bu sorgu şu verileri döndürür:",
    "avec quelques CVEs, et en francais :": "Duyuruda bazı CVE kayıtları da yer alıyor. Fransızca metin:",
    "suivi de près par :": "Hemen ardından",
    "quand on manipule des tables partitionnées ; Postgres Locks Explained : Les verrous par l'exemple, "
    "pour bien comprendre les circonstances qui font que des requêtes peuvent être mise en attente ;":
        "bölümlenmiş tablolarla çalışırken. Postgres kilitleri örneklerle anlatılıyor. "
        "Hangi koşullarda sorguların beklemeye alınabileceğini görebilirsiniz.",
    "Pour les applications qui lisent sur les standbys, PostgreSQL 19 ajoute une nouvelle possibilité "
    "de gérer la cohérence « read-your-writes » grâce à la":
        "PostgreSQL 19, yedek sunuculardan okuma yapan uygulamaların kendi yazdıkları verileri "
        "okuyabilmesi için yeni bir tutarlılık seçeneği sunuyor.",
}


def press_translation(original, language, *, guided=False):
    if language == "en" and original in EDITORIAL:
        return EDITORIAL[original]
    if PRODUCT_RELEASE.fullmatch(original):
        return original
    spans = list(community.literal_spans(original))
    if spans:
        return community.translate_gaps(
            original, spans, lambda gap: press_translation(gap, language, guided=guided)
        )
    language = community.article_language(original, language).split("-")[0]
    if language == "und":
        try:
            language = detect_langs(original)[0].lang
        except LangDetectException as exc:
            raise ValueError("Kaynak dili belirlenemedi") from exc
    if language == "tr":
        return original
    if language == "fr":
        original = re.sub(r"\bPostgeSQL(?= \d+\b)", "PostgreSQL", original)
        release = re.fullmatch(r"(.*)PostgreSQL ((?:\d+\.\d+, )+)and (\d+\.\d+) Released!", original)
        if release and release[1].strip() in FR_PRESS:
            return f"{FR_PRESS[release[1].strip()]} PostgreSQL {release[2][:-2]} ve {release[3]} yayımlandı!"
        if original in FR_PRESS:
            return FR_PRESS[original]
        if re.fullmatch(r"et en fran[cç]ais\s*:", original, re.I):
            return "ve Fransızcası:"
    if language == "fr" and (
        match := re.fullmatch(r"Sur (\w+_\w+)\s*,\s*(.+)", original)
    ):
        return f"{match[1]} için " + press_translation(match[2], language, guided=guided)
    if language == "en" and original.startswith(("Speakers:", "Volunteers:")):
        if roster := translated_roster(original):
            return roster
    if language == "en" and (
        match := re.fullmatch(
            r"The numbers of Postgres(?:QL)? (\d+(?:\.\d+)*)", original, re.I
        )
    ):
        return f"Sayılarla PostgreSQL {match[1]}"
    if language == "pt" and (
        match := re.fullmatch(r"Postgres(?:QL)? [Gg]erenciado:\s+(.+)", original)
    ):
        return "Yönetilen PostgreSQL: " + press_translation(
            match[1], language, guided=guided
        )
    if guided:
        # Flattened lists have a byline after each title. Keep it with that title.
        if language == "en" and original.count(" By ") > 1:
            parts = re.split(r" By ([A-Z][a-z]+ [A-Z][a-z]+)(?= [A-Z]|$)", original)
            if len(parts) >= 5:
                return " ".join(
                    f"({part})" if i % 2 else press_translation(part.strip(), language, guided=True)
                    for i, part in enumerate(parts) if part.strip()
                )
        # Old body chunks still have their original SQLite offsets. Retry one
        # sentence at a time without invalidating successful neighbours.
        sentences = [s for s in community.PRESS_SENTENCE_END.split(original) if s]
        if len(sentences) > 1:
            return " ".join(
                press_translation(s, language, guided=True) for s in sentences
            )
    if language == "en":
        result = translate(original, guided=guided)
        if not safe_instruction(original, result):
            raise ValueError("Talimatın anlamı doğrulanamadı")
    else:
        result = model_text(
            original, source_lang=language, explicit_terms=guided, literal=guided
        )
        if guided and (
            not identifiers_preserved(original, result)
            or not versions_preserved(original, result)
        ):
            result = masked_translation(original, source_lang=language, literal=True)
        if not identifiers_preserved(original, result) or not versions_preserved(
            original, result
        ):
            raise ValueError("Çevirideki sürüm veya teknik terim doğrulanamadı")
    return verify_turkish(original, result)


def verify_turkish(original, result):
    if len(original.split()) > 3 and original.casefold() == result.casefold():
        raise ValueError("Türkçe çeviri bekleniyor")
    if len(result) >= 50:
        try:
            guess = detect_langs(result)[0]
            if guess.lang != "tr" and guess.prob > 0.85:
                # Product names and inline code skew language detection in short DBA passages.
                # Remove only names/code copied from the source; require Turkish prose to remain.
                prose = re.sub(
                    r"`[^`]+`|\b[A-Z][a-zA-Z0-9-]+\b",
                    lambda m: " " if m[0] in original else m[0],
                    TECHNICAL.sub(" ", result),
                )
                if len(re.findall(r"[^\W\d_]+", prose)) >= 3:
                    residual = detect_langs(prose)[0]
                    if residual.lang == "tr" and residual.prob >= 0.90:
                        return result
        except LangDetectException as exc:
            raise ValueError("Çevirinin dili doğrulanamadı") from exc
        if guess.lang != "tr" and guess.prob > 0.85:
            raise ValueError("Türkçe çıktı doğrulanamadı")
    return result


def priority(item):
    kind = item["kind"]
    base = {"release": 0, "extension": 1, "dev": 2, "security": 3, "maintenance": 6}[
        kind
    ]
    if item.get("label") == "PostgreSQL ile gelir":
        base = 5
    return (
        base,
        -int((feeds.source_day(item.get("date")) or "0").replace("-", "")),
        -(item.get("score") or 0),
        item["id"],
    )


def pending_count(con):
    originals = {
        s
        for (raw,) in con.execute("SELECT data FROM items")
        for s in text_fields(json.loads(raw))
    }
    originals.update(
        r[0]
        for r in con.execute("SELECT json_extract(data,'$.title') FROM service_cves")
    )
    done = {
        r[0] for r in con.execute("SELECT original FROM texts WHERE translation <> ''")
    }
    # Catalog descriptions and older revisions can exist only in the queue.
    fallback = set()
    for source, status in con.execute(
        "SELECT ref,status FROM translation_tasks WHERE kind='official'"
    ):
        if status == "failed":
            fallback.add(source)
        else:
            originals.add(source)
    return len(originals - done - fallback - EDITORIAL.keys())


TR_NEGATIVE = (
    r"m[ae](?:y[ıi]n|m[ae]l[ıi]|m[ae][ks]|d[ıi]|m[ıi]ş|y[ae]n|y[ae]c[ae][kğ]|s[ae]|d[ae]n|z|y[ıi]z\b|y[ae]l[ıi]m\b)"
    r"|m[ıiuü]yor"
)


def missing_sql_negations(source, target):
    for match in SQL_NEGATIONS.finditer(source):
        literal = match[0].upper().replace("-", " ")
        pattern = r"\b" + re.escape(literal).replace(r"\ ", r"[ -]+") + r"\b"
        if not re.search(pattern, target, re.I):
            yield literal


def safe_instruction(source, target):
    """Protect ordered version numbers and the polarity of operational instructions."""
    if not versions_preserved(source, target):
        return False
    sentences = SENTENCE_BREAK.split(source)
    if len(sentences) > 1:
        translated = translated_sentences(target, len(sentences))
        if len(translated) == len(sentences):
            return all(
                safe_instruction(en, tr) for en, tr in zip(sentences, translated)
            )
    # SQL tokens and quoted diagnostics carry their own negation. A matching literal
    # in the translation does not need a second negative verb in the surrounding prose.
    if any(missing_sql_negations(source, target)):
        return False

    if sorted(OPTION.findall(source)) != sorted(OPTION.findall(target)):
        return False
    prose = SQL_NEGATIONS.sub("", OPTION.sub("", source))
    if re.search(r"\bfarklı(?:dır)?\b", target, re.I):
        prose = re.sub(r"\b(?:is|are) not the same as\b", "", prose, flags=re.I)
    if re.search(r"\b(?:çoğu (?:zaman|durumda)|genellikle|sıklıkla)\b", target, re.IGNORECASE):
        prose = re.sub(r"\bmore often than not\b", "", prose, flags=re.IGNORECASE)
    for quoted in re.findall(r'["“]([^"“”]+)["”]', prose):
        if quoted in target:
            prose = prose.replace('"' + quoted + '"', "").replace(
                "“" + quoted + "”", ""
            )
    if re.search(r"\bgereksiz", target, re.I):
        prose = re.sub(r"\bunnecessary\b", "", prose, flags=re.I)
    if re.search(r"\b(?:ihtiyaç|ihtiyacı\w*|gerek) yok\b", target, re.I):
        prose = re.sub(r"\b(?:do|does) not need\b", "", prose, flags=re.I)
    if "yerine" in target.casefold():
        prose = re.sub(
            r"^(Use [^.!?,]*?),?\s+(?<!do )not (?!to\b)",
            r"\1 ",
            prose,
            count=1,
            flags=re.I,
        )
    # An unrelated negative adjective (e.g. "çalışmayan") cannot authorize a positive command.
    for action, stem in (
        ("restart", "başlat"),
        ("run", "çalıştır"),
        ("apply", "uygula"),
        ("upgrade", "yükselt"),
    ):
        if re.search(
            rf"\b(?:do not|must not|should not|never) {action}\b", prose, re.I
        ):
            if not re.search(rf"{stem}(?:ıl|il|n)?(?:{TR_NEGATIVE})", target, re.I):
                return False
    unaffected = re.search(
        r"\betkilen(?:mez|miyor|memekte|memiş|meyecek|medi|meyen)",
        target,
        re.I,
    )
    if (
        re.search(r"\b(?:not|never|unaffected|unnecessary)\b", prose, re.I)
        and not unaffected
    ):
        if not re.search(
            rf"değil|gerekmez|gerekmi|[a-zçğıöşü](?:{TR_NEGATIVE})", target, re.I
        ) and not (
            re.search(r"\b(?:may|might|could|possibly|not necessarily|not always)\b", prose, re.I)
            and re.search(r"m[ae]y[ae]bil", target, re.I)
        ):
            return False
    if re.search(r"\b(?:unaffected|not affected)\b", source, re.I) and not unaffected:
        return False
    if re.search(r"\bfrom [\d.]+ (?:onward|onwards)\b", source, re.I) and not re.search(
        r"\b(?:ve (?:daha )?sonra|d[âa]hil|itibaren|başlayarak)", target, re.I
    ):
        return False
    if re.search(r"\b(?:is|are) affected\b", source, re.I) and (
        unaffected or re.search(r"etkilenmeyebilir|etkilenen.*değil", target, re.I)
    ):
        return False
    if re.search(r"\bcommit(?:ted)?\b", source, re.I) and re.search(
        r"taahhü|vaat", target, re.I
    ):
        return False
    if re.search(r"\b(?:run|apply|restart|upgrade)\b", source, re.I) and not re.search(
        r"\b(?:not|never|avoid)\b", source, re.I
    ):
        if re.search(
            r"(?:çalıştır|uygula|başlat|yükselt)(?:mayın|meyin|mamalı|memeli)",
            target,
            re.I,
        ):
            return False
    return True


def review_checks(original, target, lang):
    issues = []
    if not target.strip():
        return ["Türkçe öneri boş."]
    spans = list(community.literal_spans(original))
    if spans:
        rest = target
        pos = 0
        prose = []
        translated = []
        for start, end in spans:
            before, sep, rest = rest.partition(original[start:end])
            if not sep:
                issues.append("SQL komutu veya sorgu çıktısı değişmiş.")
                break
            prose.append(original[pos:start])
            translated.append(before)
            pos = end
        else:
            original = " ".join([*prose, original[pos:]]).strip()
            target = " ".join([*translated, rest]).strip()
            if not original and not target:
                return []
            if not target or not original:
                return ["SQL dışındaki açıklama kaynak metinle uyuşmuyor."]
    if not identifiers_preserved(original, target):
        left, right = comparable_texts(original, target)
        from collections import Counter

        src = Counter(TECHNICAL.findall(left) + OPTION.findall(left))
        dst = Counter(TECHNICAL.findall(right) + OPTION.findall(right))
        for prefix, tokens in (("Eksik", src - dst), ("Eklenen", dst - src)):
            if tokens:
                issues.append(
                    prefix + " terim veya değer: " + ", ".join(tokens.elements())
                )
    if not versions_preserved(original, target):
        issues.append(
            "Sürüm veya sayı sırası uyuşmuyor: "
            + " → ".join(re.findall(r"\d+(?:\.\d+)*", original))
        )
    missing = list(dict.fromkeys(missing_sql_negations(original, target)))
    if missing:
        issues.append("Korunmayan SQL ifadesi: " + ", ".join(missing))
    if lang == "en":
        for phrase, turkish, pat in glossary_for(original):
            if not terms_preserved([(phrase, turkish, pat)], target):
                issues.append(f"Terim: {phrase} → {turkish}")
        if not reasons_supported(original, target):
            issues.append("Talimatın gerekçesini kaynak cümleyle karşılaştırın.")
        if not missing and not safe_instruction(original, target):
            issues.append(
                "Koşulu, olumsuzluğu ve işlem sırasını kaynak cümleyle karşılaştırın."
            )
    if re.search(r"\[\[T\d+\]\]", target):
        issues.append("Çözülmemiş çeviri yer tutucusu var.")
    if lang != "tr":
        try:
            verify_turkish(original, target)
        except ValueError as exc:
            issues.append(str(exc))
    return issues


def translate_round():
    with db() as con:
        items = [json.loads(r[0]) for r in con.execute("SELECT data FROM items")]
        items.extend(
            dict(json.loads(r[0]), kind="security")
            for r in con.execute("SELECT data FROM service_cves")
        )
        done = {
            r[0]
            for r in con.execute("SELECT original FROM texts WHERE translation<>''")
        } | EDITORIAL.keys()
        ts = int(time.time())
        backlog = []
        retries = []
        for source, due, status in con.execute(
            "SELECT ref,due,status FROM translation_tasks WHERE kind='official' ORDER BY due,checked_at"
        ):
            if due > ts:
                done.add(source)
            elif status == "failed":
                retries.append(source)
            else:
                backlog.append(source)
    ordered = sorted(items, key=priority)
    head = []
    for kind in ("release", "security", "dev", "extension"):
        head.extend([i for i in ordered if i["kind"] == kind][:5])
    phrases = dict.fromkeys(s for i in head for s in list(text_fields(i))[:2])
    phrases.update(dict.fromkeys(retries))
    phrases.update(dict.fromkeys(s for i in ordered for s in text_fields(i)))

    phrases.update(dict.fromkeys(backlog))
    for phrase in phrases:
        if phrase in done:
            continue

        def produce(attempt):
            result = translate(phrase, guided=attempt > 1)
            if not safe_instruction(phrase, result):
                tasks.candidate(phrase, result)
                raise ValueError("Sürüm sırası veya talimatın anlamı doğrulanamadı")
            return result

        status = tasks.run(
            db,
            "official",
            phrase,
            0,
            phrase,
            "en",
            produce,
            lambda con, value: con.execute(
                "INSERT OR REPLACE INTO texts VALUES(?,?)", (phrase, value)
            ),
            health=lambda: tasks.available(MODEL),
            seconds=3600,
        )
        if status == "offline" or work.is_set():
            break


def translate_pending():
    while True:
        work.clear()
        try:
            translate_round()
        except Exception:
            logging.exception("Resmî haberlerin çeviri kuyruğu okunamadı")
        work.wait(30)


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/api/bulletin")
def bulletin():
    with db() as con:
        con.execute("BEGIN")
        meta = {r[0]: json.loads(r[1]) for r in con.execute("SELECT * FROM state")}
        project_news = [
            dict(row)
            for row in con.execute("""
                SELECT r.id AS revision, coalesce(nullif(r.title_tr,''),r.title) AS title,
                       r.published AS date,s.name
                FROM press_project_pages p JOIN press_articles a ON a.url=p.url
                JOIN press_revisions r ON r.id=a.current_revision JOIN press_sources s ON s.host=a.host
                WHERE p.checked IS NOT NULL ORDER BY r.published DESC,r.id DESC LIMIT 2
            """)
        ]
        sources = {r["name"]: dict(r) for r in con.execute("SELECT * FROM sources")}
        tr = dict(EDITORIAL)
        tr.update(
            con.execute("""SELECT t.original,t.translation FROM texts t WHERE EXISTS
            (SELECT 1 FROM translation_reviews h WHERE h.original=t.original AND h.language='en')""")
        )
        material = dict(con.execute("SELECT id,seq FROM notice_material"))
        fallback = {
            r[0]
            for r in con.execute(
                "SELECT ref FROM translation_tasks WHERE kind='official' AND status='failed'"
            )
        }
        items = []
        for row in con.execute(
            "SELECT * FROM items WHERE source!='maintenance' ORDER BY id"
        ):
            item = json.loads(row["data"])
            item.update(seq=row["seq"], observed=row["observed"], source=row["source"])
            item["alert_seq"] = material.get(item["id"], row["seq"])
            item["date"] = feeds.source_day(item.get("date"))
            for s in text_fields(item):
                if s not in tr:
                    saved = con.execute(
                        "SELECT translation FROM texts WHERE original=?", (s,)
                    ).fetchone()
                    tr[s] = saved[0] if saved else ""
            item["tr"] = {s: tr[s] for s in text_fields(item) if tr.get(s)}
            item["original_only"] = [s for s in text_fields(item) if s in fallback]
            items.append(item)
    response = jsonify(
        items=items,
        project_news=project_news,
        meta=meta,
        sources=[
            dict(
                key=k,
                label=v,
                success=sources.get(k, {}).get("success"),
                error=bool(sources.get(k, {}).get("error")),
            )
            for k, v in SOURCES.items()
        ],
    )
    response.add_etag()
    return response.make_conditional(request)


@app.after_request
def no_stale_alerts(response):
    response.headers["Cache-Control"] = (
        "private, no-store" if request.path.startswith("/api/admin/") else "no-cache"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    return response


verify_admin = register(app, DATA, MODEL, db, pending_count)
dba_review.register(app, db, verify_admin, review_checks)
upgrade_reports.register(app, db, EDITORIAL)
service_reports.register(app, db, EDITORIAL)
catalog.register(app, db)
catalog.register_admin(app, db, verify_admin)
for route, filename in (
    ("/profiller", "profile.html"),
    ("/katalog", "catalog.html"),
    ("/gecis", "upgrade.html"),
    ("/cve", "cve.html"),
):
    app.add_url_rule(
        route,
        endpoint="page_" + filename.split(".")[0],
        view_func=lambda filename=filename: app.send_static_file(filename),
    )
community.register(app, db)
news_search.register(app, db, EDITORIAL)


@app.get("/dis-basin")
def press_page():
    return send_from_directory(app.static_folder, "press.html")


@app.get("/bakim")
@app.get("/bakim/<version>")
def maintenance_archive(version=None):
    with db() as con:
        con.execute("BEGIN")
        rows = con.execute("""
            SELECT json_extract(data,'$.version') AS version, CAST(json_extract(data,'$.series') AS INTEGER) AS series,
                   json_extract(data,'$.date') AS date FROM items WHERE source='maintenance'
            ORDER BY series DESC, CAST(substr(version,instr(version,'.')+1) AS INTEGER) DESC
        """).fetchall()
        note = None
        translations = {}
        if version is not None:
            row = con.execute(
                "SELECT data FROM items WHERE source='maintenance' AND id=?",
                ("bakim:" + version,),
            ).fetchone()
            if not row:
                abort(404)
            note = json.loads(row[0])
            for phrase in set(text_fields(note)):
                saved = con.execute(
                    "SELECT translation FROM texts WHERE original=?", (phrase,)
                ).fetchone()
                translations[phrase] = (
                    saved[0] if saved and saved[0] else EDITORIAL.get(phrase, "")
                )
        status = con.execute(
            "SELECT success,error FROM sources WHERE name='maintenance'"
        ).fetchone()
    return render_template(
        "maintenance.html", rows=rows, note=note, tr=translations, status=status
    )


def monthly():
    while True:
        instant = datetime.now(timezone.utc)
        month = instant.strftime("%Y-%m")
        if (
            (instant.day > 1 or (instant.hour, instant.minute) >= (3, 15))
            and not (DATA / "arsiv" / f"gundem-{month}.sqlite.gz").exists()
            and not (DATA / "arsiv" / f".tasindi-{month}").exists()
        ):
            try:
                archive(DATA, month)
            except Exception:
                logging.exception("Aylık arşiv alınamadı")
        time.sleep(60)


def catalog_scratch():
    # Downloaded repository indexes can exceed the container's 64 MiB /tmp.
    # Only this application's disposable per-process directories carry our marker.
    parent = DATA / ".catalog-work"
    parent.mkdir(mode=0o700, exist_ok=True)
    for path in parent.glob("run-*"):
        if (
            not path.is_symlink()
            and path.is_dir()
            and (path / ".postgres-gundem-temp").is_file()
        ):
            shutil.rmtree(path)
    folder = Path(tempfile.mkdtemp(prefix="run-", dir=parent))
    (folder / ".postgres-gundem-temp").touch()
    tempfile.tempdir = str(folder)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    initialize()
    catalog_scratch()
    feeds.core_fetch = lambda url, primary: catalog.fetch_core(db, url, primary)
    workers = [hourly, translate_pending, lambda: catalog.worker(db)]
    workers.append(lambda: service_reports.worker(db, queue_official, source_status))
    workers.append(lambda: news_search.index(db, EDITORIAL))
    workers.extend(
        [
            lambda: community.weekly(db),
            lambda: community.translations(
                db,
                press_translation,
                retry_translate=lambda source, language: press_translation(
                    source, language, guided=True
                ),
                health=lambda: tasks.available(MODEL),
            ),
        ]
    )
    if os.getenv("GUNDEM_CONTAINER") == "1":
        workers.append(monthly)
    for fn in workers:
        threading.Thread(target=fn, daemon=True).start()
    serve(app, host=os.getenv("GUNDEM_BIND", "127.0.0.1"), port=PORT)
