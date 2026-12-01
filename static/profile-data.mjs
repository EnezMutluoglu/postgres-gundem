export const DISTRIBUTIONS = {
  debian: "Debian",
  ubuntu: "Ubuntu",
  rhel: "RHEL",
  rocky: "Rocky Linux",
  alma: "AlmaLinux",
  fedora: "Fedora",
};
export const REPOS = { vendor: "Dağıtım deposu", pgdg: "PGDG deposu" };
export const ARCHES = { arm64: "ARM64 / aarch64", amd64: "x86-64 / amd64" };
export const storageKey = "pg-gundem-profiles-v1";
export function readProfiles() {
  try {
    const value = JSON.parse(localStorage.getItem(storageKey));
    if (Array.isArray(value?.profiles)) return value;
  } catch {}
  return { profiles: [], selected: "" };
}
export function selectedProfile(state = readProfiles()) {
  return state.profiles.find((p) => p.id === state.selected) || null;
}

const numberCompare = (a, b) => {
  a = a.replace(/^0+/, "");
  b = b.replace(/^0+/, "");
  return Math.sign(a.length - b.length) || (a === b ? 0 : a < b ? -1 : 1);
};
const isDigit = (c) => c != null && /^[0-9]$/.test(c);
const isLetter = (c) => c != null && /^[A-Za-z]$/.test(c);
function debOrder(c) {
  if (c === "~") return -1;
  if (!c || isDigit(c)) return 0;
  return c.charCodeAt(0) + (isLetter(c) ? 0 : 256);
}
function compareDebPart(a, b) {
  let i = 0,
    j = 0;
  while (i < a.length || j < b.length) {
    while ((a[i] && !isDigit(a[i])) || (b[j] && !isDigit(b[j]))) {
      const diff = debOrder(a[i]) - debOrder(b[j]);
      if (diff) return Math.sign(diff);
      i++;
      j++;
    }
    const ai = i,
      bj = j;
    while (isDigit(a[i])) i++;
    while (isDigit(b[j])) j++;
    const diff = numberCompare(a.slice(ai, i), b.slice(bj, j));
    if (diff) return diff;
  }
  return 0;
}
function compareRpmPart(a, b) {
  const parts = (text) => text.match(/[0-9]+|[A-Za-z]+|[~^]/g) || [];
  const l = parts(a),
    r = parts(b);
  for (let i = 0; i < Math.max(l.length, r.length); i++) {
    const x = l[i],
      y = r[i];
    if (x === y) continue;
    if (x === "~" || y === "~") return x === "~" ? -1 : 1;
    if (!x || !y) return x ? 1 : -1;
    if (x === "^" || y === "^") return x === "^" ? -1 : 1;
    if (isDigit(x[0]) !== isDigit(y[0])) return isDigit(x[0]) ? 1 : -1;
    if (!isDigit(x[0])) return x < y ? -1 : 1;
    const diff = numberCompare(x, y);
    if (diff) return diff;
  }
  return 0;
}
export function packageCompare(a, b, family) {
  const split = (v) => {
    const match = /^(?:(\d+):)?(.+)$/.exec(v);
    if (!match) throw Error("Paket sürümü eksik.");
    const revision = match[2].lastIndexOf("-");
    return [
      match[1] || "0",
      revision < 0 ? match[2] : match[2].slice(0, revision),
      revision < 0
        ? family === "deb"
          ? "0"
          : ""
        : match[2].slice(revision + 1),
    ];
  };
  const l = split(a),
    r = split(b),
    compare = family === "deb" ? compareDebPart : compareRpmPart;
  return (
    numberCompare(l[0], r[0]) || compare(l[1], r[1]) || compare(l[2], r[2])
  );
}

const pkgName = /^[a-zA-Z0-9][A-Za-z0-9_.+-]{0,189}$/;
const extName = /^[A-Za-z0-9_][A-Za-z0-9_.+-]{0,189}$/;
const versionString = /^[A-Za-z0-9][A-Za-z0-9_.+:~^%-]{0,190}$/;
export function parseInventory(text, kind) {
  const lines = text
    .split(/\r?\n/)
    .map((v) => v.trim())
    .filter(Boolean);
  const entries = new Map();
  for (const [i, line] of lines.entries()) {
    const columns = line.split(/\s+/);
    if (columns.length > 4 || (kind === "extensions" && columns.length > 2))
      throw Error(i + 1 + ". satırda beklenmeyen sütun var.");
    const [name, version = "", source = "", sourceVersion = ""] = columns;
    if (
      !(kind === "extensions" ? extName : pkgName).test(name) ||
      (version && !versionString.test(version)) ||
      (source && !pkgName.test(source)) ||
      (sourceVersion && !versionString.test(sourceVersion))
    )
      throw Error(i + 1 + ". satırdaki ad veya sürüm geçersiz.");
    const entry = { name, version };
    if (source) entry.source = source;
    if (sourceVersion) entry.sourceVersion = sourceVersion;
    if (
      entries.has(name) &&
      JSON.stringify(entries.get(name)) !== JSON.stringify(entry)
    )
      throw Error(
        name +
          " için birden fazla sürüm var. Her kurulum için ayrı profil kullanın.",
      );
    entries.set(name, entry);
  }
  return Array.from(entries.values());
}
export function majorFits(rule, major) {
  const n = Number(major);
  if (
    !Array.isArray(rule.majors) &&
    rule.min_major == null &&
    rule.max_major == null
  )
    return null;
  if (Array.isArray(rule.majors) && rule.majors.length)
    return rule.majors.some((m) => Number(m) === n);
  if (rule.min_major == null && rule.max_major == null) return null;
  return (
    (rule.min_major == null || n >= Number(rule.min_major)) &&
    (rule.max_major == null || n <= Number(rule.max_major))
  );
}
export function locationMatches(row, p) {
  return (
    row.distro === p.distro &&
    String(row.release) === p.release &&
    row.repo === p.repo &&
    (!row.arch || row.arch === p.arch) &&
    (!row.pg || String(row.pg) === p.pg.split(".")[0]) &&
    (!row.stream || row.stream === p.stream)
  );
}
export function compareProfile(profile, facts) {
  const installed = profile.packages || [],
    pg = profile.pg.split(".")[0],
    extNames = new Set(profile.extensions.map((x) => x.name));
  const family = ["debian", "ubuntu"].includes(profile.distro) ? "deb" : "rpm";
  const pack = facts.filter(
    (x) => x.kind === "packages" && locationMatches(x, profile),
  );
  function extensionMatch(row) {
    return (row.extensions || []).some((n) => extNames.has(n));
  }
  function core(name) {
    if (/^(postgresql|postgresql-server)$/.test(name)) return true;
    return ["postgresql-" + pg, "postgresql" + pg + "-server"].includes(name);
  }
  const catalogPackages = new Map(),
    sourcePackages = new Map(),
    installedSources = new Map(),
    installedBinaries = new Map();
  const group = (map, key, row) => {
    if (!key) return;
    if (!map.has(key)) map.set(key, []);
    map.get(key).push(row);
  };
  for (const row of pack) {
    group(catalogPackages, row.package, row);
    group(sourcePackages, row.source_package, row);
  }
  for (const p of installed) {
    group(installedBinaries, p.name, p);
    if (p.source) group(installedSources, p.source, p);
    else {
      const sources = new Set(
        (catalogPackages.get(p.name) || [])
          .map((b) => b.source_package)
          .filter(Boolean),
      );
      if (sources.size === 1) group(installedSources, [...sources][0], p);
    }
  }
  const advisoryRows = facts.filter(
    (x) =>
      x.kind === "advisories" &&
      x.distro === profile.distro &&
      String(x.release) === profile.release &&
      x.repo === profile.repo &&
      (!x.arch || x.arch === profile.arch) &&
      (!x.pg || String(x.pg) === pg) &&
      (!x.stream || !profile.stream || x.stream === profile.stream),
  );
  const seen = new Set(),
    results = [];
  const claimsKey = (row) =>
    [row.key || row.source_url, row.cve, row.package, row.package_role].join(
      "|",
    );
  const fixes = new Map();
  for (const row of advisoryRows) {
    if (row.status === "fixed" && row.fixed && !row.stale)
      group(fixes, claimsKey(row), row);
  }
  for (const row of advisoryRows) {
    // A single VEX document may list the product as affected and also list
    // the corrected builds for individual architectures and module streams.
    const relatedFixes = fixes.get(claimsKey(row)) || [];
    if (
      row.status === "affected" &&
      relatedFixes.some(
        (f) =>
          (!f.stream || f.stream === profile.stream) &&
          (!row.stream || f.stream === row.stream) &&
          (!row.arch || f.arch === row.arch) &&
          (!row.pg || f.pg === row.pg),
      )
    )
      continue;
    const binaries =
      (row.package_role === "source" ? sourcePackages : catalogPackages).get(
        row.package,
      ) || [];
    const affected =
      (row.package_role === "source"
        ? installedSources
        : installedBinaries
      ).get(row.package) || [];
    if (
      !affected.length &&
      !core(row.package) &&
      !binaries.some((b) => core(b.package) || extensionMatch(b))
    )
      continue;
    const entries = affected.length ? affected : [{ name: "", version: "" }];
    for (const entry of entries) {
      const installedVersion =
        (row.package_role === "source" && entry.sourceVersion) || entry.version;
      const exactCandidates = binaries.filter(
        (b) => !entry.name || b.package === entry.name,
      );
      const packageEvidence = row.fixed
        ? exactCandidates.find(
            (b) =>
              !b.stale &&
              packageCompare(
                (row.package_role === "source" && b.source_version) ||
                  b.version,
                row.fixed,
                family,
              ) >= 0,
          )
        : null;
      const released = Boolean(packageEvidence);
      let state, level;
      if (row.stale) {
        state = "Son doğrulanmış kayıt";
        level = "unknown";
      } else if (
        profile.repo === "vendor" &&
        /pgdg(?:[.+~-]|[0-9]|$)/i.test(entry.version)
      ) {
        state = "Kurulu pakette PGDG işareti var. Profilin deposunu doğrula.";
        level = "unknown";
      } else if (
        !profile.stream &&
        (row.stream ||
          (row.status === "affected" && relatedFixes.some((f) => f.stream)))
      ) {
        state = "Modül akışı gerekli";
        level = "unknown";
      } else if (
        row.package_role === "source" &&
        !entry.sourceVersion &&
        installedVersion.includes("+b") &&
        family === "deb"
      ) {
        state = "Kurulu kaynak paket revizyonu gerekli";
        level = "unknown";
      } else if (
        !affected.length &&
        !row.pg &&
        /^(postgresql|postgresql-server)$/.test(row.package) &&
        !binaries.some((b) => b.pg && String(b.pg) === pg)
      ) {
        state = "Paket ve PostgreSQL serisi doğrulanmalı";
        level = "unknown";
      } else if (row.status === "unaffected") {
        state = "Yayıncıya göre etkilenmiyor";
        level = "ok";
      } else if (row.status === "fixed" && row.fixed && installedVersion) {
        const fixed = packageCompare(installedVersion, row.fixed, family) >= 0;
        state = fixed
          ? "Kurulu pakette düzeltildi"
          : "Kurulu paket etkileniyor";
        level = fixed ? "ok" : "risk";
      } else if (row.status === "fixed" && row.fixed) {
        state = "Kurulu paket revizyonu gerekli";
        level = "unknown";
      } else if (row.status === "affected") {
        state = "Yayıncı etkilendiğini bildiriyor";
        level = "risk";
      } else {
        state = "Yama durumu doğrulanamadı";
        level = "unknown";
      }
      const key = [
        row.cve,
        row.package,
        row.stream,
        entry.name,
        row.fixed,
        row.status,
      ].join("|");
      if (!seen.has(key)) {
        seen.add(key);
        results.push({
          ...row,
          state,
          level,
          released,
          installedVersion,
          binary: entry.name,
          packageEvidence,
        });
      }
    }
  }
  return results.sort(
    (a, b) =>
      ({ risk: 0, unknown: 1, ok: 2 })[a.level] -
        { risk: 0, unknown: 1, ok: 2 }[b.level] ||
      (b.cve || "").localeCompare(a.cve || "", undefined, { numeric: true }),
  );
}
