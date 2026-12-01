import {
  DISTRIBUTIONS,
  ARCHES,
  REPOS,
  readProfiles,
  selectedProfile,
  storageKey,
  compareProfile,
  locationMatches,
  packageCompare,
} from "./profile-data.mjs";
import {
  byId,
  node,
  link,
  choices,
  getJSON,
  factsFor,
  dateText,
  expireIndexes,
  friendlyError,
} from "./tools-ui.mjs";
const summary = byId("profile-summary"),
  findings = byId("profile-findings"),
  selector = byId("active-profile");
const store = readProfiles();
let lastRender = 0,
  manualRefresh = false;
let calendar = null,
  ticket = 0,
  bulletin = typeof dataset === "undefined" ? null : dataset;
function drawCalendar() {
  const area = byId("home-calendar"),
    p = selectedProfile(store);
  area.replaceChildren();
  if (!calendar) return;
  const upcoming = calendar.upcoming?.[0];
  area.append(
    link(
      calendar.source || "https://www.postgresql.org/developer/roadmap/",
      "Bakım takvimi",
    ),
    " · ",
  );
  area.append(
    upcoming
      ? "Sıradaki planlı yayın " + dateText(upcoming)
      : "Planlanan yayın tarihi doğrulanamadı",
  );
  if (p) {
    const series = p.pg.split(".")[0],
      end = calendar.versions?.[series]?.eol;
    if (end)
      area.append(" · PostgreSQL " + series + " destek sonu " + dateText(end));
  }
  if (calendar.stale && calendar.checked)
    area.append(" · Son doğrulama " + dateText(calendar.checked));
  for (const release of (calendar.releases || []).slice(0, 1)) {
    if (release.url) {
      area.append(" · ", link(release.url, release.title));
    }
  }
}
function upstreamFor(p) {
  const major = p.pg.split(".")[0],
    installedMinor = p.pg.includes(".") ? Number(p.pg.split(".")[1]) : null;
  const clients = p.packages.some((x) =>
    /^(?:postgresql-client(?:-[0-9]+)?|libpq[0-9]*|postgresql[0-9]*)$/.test(
      x.name,
    ),
  );
  const extensions = new Set(p.extensions.map((x) => x.name.toLowerCase()));
  return (bulletin?.items || [])
    .filter((i) => {
      if (i.kind !== "security") return false;
      const component = (i.component || "").toLowerCase();
      if (component === "core server" || component === "postgresql")
        return true;
      if (component === "client") return clients;
      if (component === "contrib module") {
        return (String(i.title) + " " + String(i.summary))
          .toLowerCase()
          .split(/[^a-z0-9_+-]+/)
          .some((token) => extensions.has(token));
      }
      return false;
    })
    .map((i) => ({
      i,
      matrix: i.matrix.find((m) => String(m.major) === major),
    }))
    .filter(
      ({ matrix }) =>
        matrix &&
        (installedMinor === null ||
          !String(matrix.fixed).startsWith(major + ".") ||
          Number(String(matrix.fixed).split(".")[1]) > installedMinor),
    );
}
function previousReads(key) {
  try {
    return JSON.parse(localStorage.getItem(key) || "{}") || {};
  } catch {
    return {};
  }
}
function advisoryLabel(r) {
  return [
    r.package,
    r.fixed ? "İlk düzeltme " + r.fixed : "Düzeltilmiş sürüm belirtilmedi",
    r.stream || "",
    r.arch ? ARCHES[r.arch] || r.arch : "",
    r.pg ? "PostgreSQL " + r.pg : "",
    {
      affected: "Etkileniyor",
      fixed: "Düzeltme yayımlandı",
      unaffected: "Etkilenmiyor",
      unknown: "İnceleniyor",
    }[r.status] || r.status,
    ...(r.conditions || []),
    ...(r.instructions || []),
  ]
    .filter(Boolean)
    .join(" · ");
}
function vendorCard(group, reads, storage, updateBadge) {
  const head = group[0],
    id = [head.distro, head.release, head.repo, head.cve, head.package].join(
      "|",
    );
  const now = [...new Set(group.map(advisoryLabel))].sort(),
    old = reads[id];
  const changed =
    Array.isArray(old) && JSON.stringify(now) !== JSON.stringify(old);
  const d = node("details"),
    sum = node(
      "summary",
      head.cve +
        " · " +
        head.package +
        " · " +
        head.state +
        (changed ? " · Yama bilgisi değişti" : ""),
    );
  d.append(sum);
  if (changed) {
    d.className = "tool-note danger";
    const wrap = node("div", undefined, "diff-row");
    for (const [label, values, cls] of [
      ["Son okumanda", old, ""],
      ["Şimdi", now, "new"],
    ]) {
      const col = node("div", undefined, cls);
      col.append(node("strong", label), node("p", values.join("\n")));
      wrap.append(col);
    }
    d.append(wrap);
  }
  for (const item of group) {
    const section = node("section");
    section.append(
      node(
        "p",
        (item.binary || item.package) +
          (item.installedVersion ? " · Kurulu " + item.installedVersion : "") +
          " · " +
          item.state,
      ),
    );
    section.append(
      node(
        "p",
        (item.fixed ? "İlk düzeltilmiş paket " + item.fixed + ". " : "") +
          (item.released
            ? "Düzeltmeyi içeren paket bu mimaride yayımlanmış."
            : "Seçilen mimaride düzeltilmiş paket henüz doğrulanamadı."),
      ),
    );
    if (item.packageEvidence?.source_url)
      section.append(
        link(item.packageEvidence.source_url, "Depo kaydı"),
        " · ",
      );
    if (item.source_url)
      section.append(link(item.source_url, "Yayıncının güvenlik duyurusu"));
    if (item.checked)
      section.append(" · Son kontrol " + dateText(item.checked));
    d.append(section);
  }
  d.ontoggle = () => {
    if (!d.open || head.stale) return;
    reads[id] = now;
    try {
      localStorage.setItem(storage, JSON.stringify(reads));
    } catch {
      return;
    }
    if (changed) {
      d.className = "";
      sum.textContent = head.cve + " · " + head.package + " · " + head.state;
      updateBadge(id);
    }
  };
  return { d, changed, id };
}
function upstreamDetails(p, facts, covered) {
  const rest = upstreamFor(p).filter(({ i }) => !covered.has(i.id));
  if (!rest.length) return null;
  const d = node("details");
  d.append(
    node(
      "summary",
      "PostgreSQL projesinde eşleşen duyurular (" + rest.length + ")",
    ),
  );
  d.append(
    node(
      "p",
      "Bu bölüm proje sürümünü karşılaştırır. Dağıtımın geri taşıdığı düzeltmeler için paket yayıncısının kaydı gerekir.",
      "tool-note",
    ),
  );
  const family = ["debian", "ubuntu"].includes(p.distro) ? "deb" : "rpm",
    major = p.pg.split(".")[0];
  const pkgs = facts.filter(
    (r) =>
      r.kind === "packages" &&
      locationMatches(r, p) &&
      !r.stale &&
      [
        "postgresql-" + major,
        "postgresql" + major + "-server",
        "postgresql-server",
      ].includes(r.package),
  );
  for (const { i, matrix } of rest) {
    const row = node("div"),
      btn = node("button", i.id, "tool-secondary");
    btn.type = "button";
    btn.dataset.item = i.id;
    row.append(
      btn,
      " · ",
      matrix.fixed
        ? "İlk proje düzeltmesi " + matrix.fixed
        : "Düzeltilmiş sürüm belirtilmedi",
    );
    if (p.repo === "pgdg" && /^\d+\.\d+$/.test(matrix.fixed || "")) {
      const release = pkgs.find((r) => {
        const version = r.version.replace(/^\d+:/, "").split("-")[0];
        return (
          version.split(".")[0] === major &&
          /^\d+\.\d+$/.test(version) &&
          packageCompare(version, matrix.fixed, family) >= 0
        );
      });
      if (release?.source_url)
        row.append(
          " · ",
          link(release.source_url, "Depoda " + release.version),
        );
    }
    if (i.scope?.length)
      row.append(node("small", " · Kapsam ve kullanım koşulları duyuruda"));
    d.append(row);
  }
  return d;
}
async function load() {
  lastRender = Date.now();
  const seq = ++ticket,
    p = selectedProfile(store);
  choices(
    selector,
    Object.fromEntries(store.profiles.map((p) => [p.id, p.name])),
    "Profil seç",
  );
  byId("active-profile-label").hidden = !store.profiles.length;
  selector.value = store.selected;
  findings.replaceChildren();
  drawCalendar();
  if (!p) {
    summary.textContent =
      "Sürümüne ve eklentilerine uygun yama duyuruları için bir kurulum profili seç.";
    return;
  }
  summary.textContent = p.name + " için paket ve güvenlik kayıtları okunuyor…";
  try {
    const facts = await factsFor(p.distro, p.release);
    if (seq !== ticket) return;
    const matches = compareProfile(p, facts),
      groups = new Map();
    for (const r of matches) {
      const key = JSON.stringify([r.cve, r.package]);
      if (!groups.has(key)) groups.set(key, []);
      groups.get(key).push(r);
    }
    const storage = "pg-gundem-advisories-" + p.id,
      reads = previousReads(storage),
      changes = new Set();
    const inclFixed = node("input");
    inclFixed.type = "checkbox";
    const label = node("label");
    label.append(inclFixed, " Düzeltilmiş ve etkilenmeyen kayıtları göster");
    let limit = 8;
    const list = node("div", undefined, "tool-list"),
      more = node("button", "Daha fazla göster", "tool-secondary");
    function badge() {
      const risk = [...groups.values()].filter((g) =>
        g.some((r) => r.level === "risk"),
      ).length;
      const unknown = [...groups.values()].filter(
        (g) =>
          g.every((r) => r.level !== "risk") &&
          g.some((r) => r.level === "unknown"),
      ).length;
      summary.textContent =
        "PostgreSQL " +
        p.pg +
        " · " +
        DISTRIBUTIONS[p.distro] +
        " " +
        p.release +
        " · " +
        ARCHES[p.arch] +
        " · " +
        (groups.size
          ? risk + " etkilenen, " + unknown + " inceleme gerektiren kayıt."
          : "Bu profil için dağıtım duyurusu eşleşmedi.") +
        (changes.size
          ? " " + changes.size + " okunmuş duyuruda yama bilgisi değişti."
          : "");
    }
    const cards = [...groups.values()].map((g) => ({
      ...vendorCard(g, reads, storage, (id) => {
        changes.delete(id);
        badge();
      }),
      ok: g.every((r) => r.level === "ok"),
    }));
    cards.filter((c) => c.changed).forEach((c) => changes.add(c.id));
    function renderCards() {
      const filtered = cards.filter(
        (c) => !c.ok || c.changed || inclFixed.checked,
      );
      list.replaceChildren(...filtered.slice(0, limit).map((c) => c.d));
      more.hidden = filtered.length <= limit;
    }
    inclFixed.onchange = () => {
      limit = 8;
      renderCards();
    };
    more.onclick = () => {
      limit += 12;
      renderCards();
    };
    if (cards.some((c) => c.ok)) findings.append(label);
    if (cards.length) findings.append(list, more);
    const upstream = upstreamDetails(
      p,
      facts,
      new Set(matches.map((x) => x.cve)),
    );
    if (upstream) findings.append(upstream);
    if (!facts.length)
      findings.append(
        node(
          "p",
          "Bu dağıtım sürümünün paket veya güvenlik dizini henüz doğrulanamadı.",
          "tool-note warn",
        ),
      );
    badge();
    renderCards();
  } catch (e) {
    if (seq === ticket) summary.textContent = friendlyError(e);
  }
}
selector.onchange = () => {
  const next = { ...readProfiles(), selected: selector.value };
  try {
    localStorage.setItem(storageKey, JSON.stringify(next));
    Object.assign(store, next);
    load();
  } catch {
    summary.textContent = "Seçim bu tarayıcıda saklanamadı.";
  }
};
document.addEventListener("bulletin-ready", (e) => {
  const initial = !bulletin?.items?.length;
  bulletin = e.detail;
  if (
    manualRefresh ||
    initial ||
    (Date.now() - lastRender >= 15 * 60000 &&
      !findings.querySelector("details[open]"))
  )
    load();
  manualRefresh = false;
});
byId("refresh").addEventListener("click", () => {
  expireIndexes();
  manualRefresh = true;
});
getJSON("/api/calendar")
  .then((d) => {
    calendar = d;
    drawCalendar();
  })
  .catch(() => {
    byId("home-calendar").textContent = "Bakım takvimi şu anda alınamadı.";
  });
load();
