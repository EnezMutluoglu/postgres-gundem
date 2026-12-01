"""Publisher claims only. An advisory is independent of a downloadable binary."""

import re

import ijson

import distro_io as net
from distro_packages import ARCH, evr, relevant


CVE = re.compile(r"CVE-\d{4}-\d{4,}", re.I)


def advisory(spec, cve, package, status, fixed, url, **fields):
    return {
        "distro": spec["distro"],
        "release": spec["release"],
        "repo": "vendor",
        "pg": "",
        "arch": "",
        "stream": "",
        "cve": cve.upper(),
        "package": package,
        "package_role": "source",
        "status": status,
        "fixed": fixed,
        "source_url": url,
        **fields,
    }


def debian_tracker(src, spec):
    # Each top-level key is a source package. Only construct CVE objects for
    # relevant packages rather than decoding a 90+ MiB JSON document into RAM.
    active = None
    found = False
    for prefix, event, value in ijson.parse(src):
        if prefix == "" and event == "map_key":
            active = value if relevant(value, spec.get("_packages", ())) else None
            continue
        if not active or not prefix.startswith(active + "."):
            continue
        parts = prefix[len(active) + 1 :].split(".")
        if len(parts) == 1 and event == "start_map" and CVE.fullmatch(parts[0]):
            found = True
            builder = ijson.common.ObjectBuilder()
            key = parts[0]
        elif len(parts) == 1 and event == "map_key":
            if not CVE.fullmatch(parts[0]):
                continue
        elif not CVE.fullmatch(parts[0]):
            continue
        builder.event(event, value)
        if len(parts) == 1 and event == "end_map":
            for suite, detail in builder.value.get("releases", {}).items():
                release = spec["releases"].get(suite)
                if not release:
                    continue
                fixed = detail.get("fixed_version") or ""
                raw = detail.get("status")
                if raw == "resolved" and fixed == "0":
                    state, fixed = "unaffected", ""
                elif raw == "resolved" and fixed:
                    state = "fixed"
                elif raw == "open":
                    state = "affected"
                else:
                    state = "unknown"
                yield advisory(
                    spec,
                    key,
                    active,
                    state,
                    fixed,
                    "https://security-tracker.debian.org/tracker/" + key,
                    release=release,
                )
    if not found:
        raise ValueError("Debian güvenlik kayıtları okunamadı")


def ubuntu_cves(src, spec):
    pocket = spec["suite"]
    found = False
    for item in net.entries(
        src, "definition", stop="definitions", root="oval_definitions"
    ):
        refs = item.findall("{*}metadata/{*}reference")
        cves = [
            r.get("ref_id")
            for r in refs
            if r.get("source") == "CVE" and CVE.fullmatch(r.get("ref_id", ""))
        ]
        if len(cves) != 1:
            continue
        cve = cves[0]
        records = set()
        for check in item.findall(".//{*}criterion"):
            m = re.match(
                r"^([a-z0-9+.-]+) source package in ([\w-]+), (.+)$",
                check.get("comment", ""),
            )
            if not m or m[2] != pocket or not relevant(m[1], spec.get("_packages", ())):
                continue
            found = True
            claim = m[3]
            version = re.fullmatch(
                r"is affected and has been fixed \(note: '([^']+)'\)\.", claim
            )
            if version:
                # ESM revisions are restricted to a different subscription channel.
                state, fixed = (
                    ("unknown", "") if "esm" in version[1] else ("fixed", version[1])
                )
            elif "is not affected" in claim:
                state, fixed = "unaffected", ""
            elif claim.startswith("is affected") and "not" not in claim:
                state, fixed = "affected", ""
            else:
                state, fixed = "unknown", ""
            records.add((m[1], state, fixed))
        for package, status, fixed in sorted(records):
            yield advisory(
                spec, cve, package, status, fixed, "https://ubuntu.com/security/" + cve
            )
    if not found:
        raise ValueError("Ubuntu sürümüne ait paket güvenlik kayıtları okunamadı")


def rpm_updates(src, spec, url):
    for update in net.entries(src, "update", root="updates"):
        cves = {
            r.get("id")
            for r in update.findall("{*}references/{*}reference")
            if CVE.fullmatch(r.get("id", ""))
        }
        if not cves:
            continue
        for group in update.findall("{*}pkglist/{*}collection"):
            module = group.find("{*}module")
            stream = (
                f"{module.get('name')}:{module.get('stream')}"
                if module is not None
                else ""
            )
            for pkg in group.findall("{*}package"):
                name = pkg.get("name", "")
                if not relevant(name, spec.get("_packages", ())):
                    continue
                arch = pkg.get("arch")
                if arch != "noarch" and ARCH.get(arch) != spec["arch"]:
                    continue
                rel = pkg.get("release", "")
                actual_stream = stream or ("unknown" if ".module" in rel else "")
                version = evr(pkg.get("epoch"), pkg.get("version"), rel)
                for cve in sorted(cves):
                    yield advisory(
                        spec,
                        cve,
                        name,
                        "fixed",
                        version,
                        url,
                        arch=spec["arch"],
                        stream=actual_stream,
                        package_role="binary",
                        notice=update.findtext("{*}id") or "",
                    )


def redhat_vex(document, spec, url):
    requested = spec["cve"]
    if document.get("document", {}).get("tracking", {}).get("status") != "final":
        raise ValueError("Red Hat VEX belgesi kesinleşmemiş")
    vulnerabilities = [
        v for v in document.get("vulnerabilities", []) if v.get("cve") == requested
    ]
    if not vulnerabilities:
        raise ValueError("Red Hat VEX belgesi istenen CVE ile uyuşmuyor")
    for vuln in vulnerabilities:
        statuses = vuln.get("product_status", {})
        for item in statuses.get("fixed", []):
            channel, _, nevra = item.partition(":")
            if not (release := document["platforms"].get(channel)):
                continue
            m = re.fullmatch(
                r"([A-Za-z0-9_.+-]+)-(\d+:[^: ]+)\.(x86_64|aarch64|noarch)(?:::([\w.-]+:[\w.-]+))?",
                nevra,
            )
            if not m or not relevant(m[1], spec.get("_packages", ())):
                continue
            stream = m[4] or ("unknown" if ".module" in m[2] else "")
            yield advisory(
                spec,
                requested,
                m[1],
                "fixed",
                m[2].removeprefix("0:"),
                url,
                release=release,
                arch=ARCH.get(m[3], ""),
                stream=stream,
                package_role="binary",
            )
        for status, verdict in (
            ("known_affected", "affected"),
            ("known_not_affected", "unaffected"),
        ):
            for item in statuses.get(status, []):
                channel = item.partition(":")[0]
                if channel not in document["platforms"]:
                    continue
                m = re.fullmatch(
                    r"red_hat_enterprise_linux_(8|9|10):([a-zA-Z0-9+_.-]+)(?:::([\w.-]+:[\w.-]+))?",
                    item,
                )
                if m and relevant(m[2], spec.get("_packages", ())):
                    yield advisory(
                        spec,
                        requested,
                        m[2],
                        verdict,
                        "",
                        url,
                        release=m[1],
                        stream=m[3] or "",
                        package_role="binary",
                    )


def redhat_platforms(stream):
    # The publisher's product CPE distinguishes the regular RHEL channel
    # from EUS/E4S; a channel name ending in MAIN.EUS can still be regular.
    platforms = {}
    product = {}
    for prefix, event, value in ijson.parse(stream):
        if prefix == "product_tree.branches" and event == "end_array":
            break
        if not prefix.startswith("product_tree.branches."):
            continue
        if prefix.endswith(".product") and event == "start_map":
            product = {}
        elif prefix.endswith(".product.product_id") and event == "string":
            product["id"] = value
        elif (
            prefix.endswith(".product.product_identification_helper.cpe")
            and event == "string"
        ):
            product["cpe"] = value
        elif prefix.endswith(".product") and event == "end_map":
            main = re.fullmatch(
                r"cpe:/[ao]:redhat:enterprise_linux:(8|9|10)(?:\.\d+)*(?:::[a-z0-9_]+)?",
                product.get("cpe", ""),
            )
            if main and "id" in product:
                platforms[product["id"]] = main[1]
    return platforms
