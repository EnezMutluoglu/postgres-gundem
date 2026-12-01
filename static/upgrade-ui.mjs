import { selectedProfile, majorFits } from "./profile-data.mjs";
import {
  byId,
  node,
  link,
  getJSON,
  extensionSummary,
  dataTable,
  friendlyError,
} from "./tools-ui.mjs";
const state = byId("upgrade-state"),
  result = byId("upgrade-report"),
  from = byId("upgrade-from"),
  to = byId("upgrade-to");
let run = 0;
const profile = selectedProfile();
if (profile) from.value = profile.pg;
getJSON("/api/gecis")
  .then((d) =>
    byId("versions").replaceChildren(
      ...d.versions.map((v) => new Option(v, v)),
    ),
  )
  .catch((e) => {
    state.textContent = friendlyError(e);
  });
async function extCoverage(target) {
  const details = node("section");
  details.append(node("h3", "Seçili profilin eklentileri"));
  if (!profile?.extensions.length) {
    details.append(link("/profiller", "Uyumluluk için profil ve eklenti seç"));
    return details;
  }
  try {
    const catalog = new Map((await extensionSummary()).map((x) => [x.name, x]));
    const rows = profile.extensions.map((p) => {
      const ext = catalog.get(p.name),
        rules = (ext?.compatibility || []).filter((x) => !x.stale);
      const tagged = rules.filter((r) => r.version || r.extension_version);
      const exactRelease =
        p.version &&
        (ext?.version === p.version ||
          tagged.some((r) => (r.extension_version || r.version) === p.version));
      const relevant = exactRelease
        ? rules.filter(
            (r) =>
              (r.extension_version || r.version || ext.version) === p.version,
          )
        : rules.filter(
            (r) =>
              (!r.extension_version && !r.version) ||
              (r.extension_version || r.version) === ext?.version,
          );
      const match = relevant.find((r) => majorFits(r, target) === true);
      let label = "Hedef sürüm için destek doğrulanamadı";
      if (match)
        label = exactRelease
          ? "Kurulu eklenti sürümünde destekleniyor"
          : "Katalogdaki " +
            (ext?.version || "proje sürümü") +
            " için destekleniyor";
      const ranges = relevant.filter((r) => majorFits(r, target) === false);
      if (!match && ranges.length && ranges.length === relevant.length)
        label = "Bildirilen sürüm aralığı dışında";
      const evidence = match || ranges[0];
      return [
        p.name + (p.version ? " " + p.version : ""),
        ext?.version || "Doğrulanamadı",
        label,
        evidence?.source ? link(evidence.source, "Proje kaynağı") : null,
      ];
    });
    details.append(
      dataTable(
        ["Kurulu eklenti", "Katalog sürümü", "PostgreSQL " + target, "Kaynak"],
        rows,
      ),
    );
  } catch (e) {
    details.append(node("p", friendlyError(e), "tool-status"));
  }
  return details;
}
function versionSection(v) {
  const d = node("details");
  d.open = false;
  d.append(node("summary", "PostgreSQL " + v.version));
  const labels = {
    migration: "Geçiş talimatları",
    incompatibility: "Uyumsuzluklar",
    fix: "Düzeltmeler",
  };
  for (const [kind, label] of Object.entries(labels)) {
    const records = v.sections.filter((s) => s.kind === kind);
    if (!records.length) continue;
    d.append(node("h3", label));
    for (const record of records) {
      const section = node("section"),
        p = node(record.verbatim ? "pre" : "p", record.tr || record.source);
      if (!record.tr) p.lang = "en";
      section.append(p);
      if (record.condition)
        section.append(node("p", record.condition, "tool-note"));
      const source = node("details");
      source.append(
        node("summary", "Resmî kaynak cümlesi"),
        node("p", record.source),
      );
      if (record.url || v.url)
        source.append(link(record.url || v.url, "Resmî sürüm notunu aç"));
      section.append(source);
      d.append(section);
    }
  }
  if (v.url) d.append(link(v.url, "Sürüm belgesi"));
  return d;
}
byId("upgrade-form").onsubmit = async (e) => {
  e.preventDefault();
  const ticket = ++run;
  result.replaceChildren();
  state.textContent = "Arşivden rapor hazırlanıyor…";
  try {
    const data = await getJSON("/api/gecis", {
      from: from.value.trim(),
      to: to.value.trim(),
    });
    if (ticket !== run) return;
    state.textContent =
      data.from +
      " → " +
      data.to +
      " · " +
      (data.major_change ? "Ana sürüm geçişi" : "Bakım sürümü geçişi");
    if (!data.complete)
      result.append(
        node(
          "p",
          "Rapor eksik. Doğrulanamayan belgeler: " + data.missing.join(", "),
          "tool-note warn",
        ),
      );
    const c = node("section");
    c.append(node("h2", "Güvenlik düzeltmeleri"));
    if (data.cves.length) {
      const list = node("ul");
      for (const cv of data.cves) {
        const li = node("li");
        li.append(
          link(cv.url, cv.id),
          " · ",
          cv.title || "",
          cv.version ? " · " + cv.version : "",
        );
        if (cv.scope?.length) {
          const detail = node("details");
          detail.append(
            node("summary", "Etkilenme koşulları"),
            ...cv.scope.map((s) => node("p", s)),
          );
          li.append(detail);
        }
        list.append(li);
      }
      c.append(list);
    } else
      c.append(
        node("p", "Bu aralık için arşivde eşleşen güvenlik kaydı bulunamadı."),
      );
    result.append(c);
    const v = node("section", undefined, "tool-list");
    v.append(
      node("h2", "Sürüm sürüm değişiklikler"),
      ...data.versions.map(versionSection),
    );
    result.append(v);
    if (data.major_change) {
      const coverage = await extCoverage(String(data.to).split(".")[0]);
      if (ticket === run) result.prepend(coverage);
    }
  } catch (err) {
    if (ticket === run) state.textContent = friendlyError(err);
  }
};
