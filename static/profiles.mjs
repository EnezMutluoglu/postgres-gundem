import {
  DISTRIBUTIONS,
  ARCHES,
  REPOS,
  storageKey,
  readProfiles,
  selectedProfile,
  parseInventory,
} from "./profile-data.mjs";
import {
  byId,
  choices,
  getJSON,
  factsFor,
  extensionSummary,
  friendlyError,
} from "./tools-ui.mjs";
const form = byId("profile-form"),
  state = byId("inventory-state"),
  select = byId("edit-profile");
const fields = Object.fromEntries(
  [
    "name",
    "pg",
    "distro",
    "release",
    "arch",
    "repo",
    "stream",
    "extensions",
    "packages",
  ].map((k) => [k, byId("profile-" + k)]),
);
let store = readProfiles(),
  editing = "",
  sourceOptions = [];
choices(fields.distro, DISTRIBUTIONS);
choices(fields.arch, ARCHES);
choices(fields.repo, REPOS);
function fieldsForOS() {
  byId("stream-field").hidden =
    ["debian", "ubuntu"].includes(fields.distro.value) ||
    fields.repo.value !== "vendor";
  const releases = [
    ...new Set(
      sourceOptions
        .filter((s) => s.distro === fields.distro.value && s.release)
        .map((s) => s.release),
    ),
  ];
  byId("os-releases").replaceChildren(...releases.map((x) => new Option(x, x)));
  byId("known-packages").replaceChildren();
}
function loadProfile(profile) {
  form.reset();
  state.textContent = "";
  editing = profile?.id || "";
  choices(
    select,
    Object.fromEntries(store.profiles.map((x) => [x.id, x.name])),
    "Yeni profil",
  );
  select.value = editing;
  if (profile)
    for (const [k, f] of Object.entries(fields)) {
      if (k === "extensions" || k === "packages")
        f.value = profile[k]
          .map((p) =>
            [p.name, p.version, p.source, p.sourceVersion]
              .filter(Boolean)
              .join("\t"),
          )
          .join("\n");
      else f.value = profile[k] || "";
    }
  byId("remove-profile").hidden = !editing;
  fieldsForOS();
}
function persist(next) {
  try {
    localStorage.setItem(storageKey, JSON.stringify(next));
  } catch {
    throw Error(
      "Tarayıcı bu profili kaydedemedi. Yerel depolama iznini veya boş alanı kontrol et.",
    );
  }
  store = next;
}
function appendEntries(kind, text) {
  const merged = new Map(
    parseInventory(fields[kind].value, kind).map((v) => [v.name, v]),
  );
  for (const row of parseInventory(text, kind)) {
    const old = merged.get(row.name);
    merged.set(row.name, old && !row.version ? old : row);
  }
  fields[kind].value = [...merged.values()]
    .map((p) =>
      [p.name, p.version, p.source, p.sourceVersion].filter(Boolean).join("\t"),
    )
    .join("\n");
  state.textContent =
    "Listeye eklendi. Saklamak için Profili kaydet düğmesini kullan.";
}
for (const [field, kind] of [
  ["package", "packages"],
  ["extension", "extensions"],
]) {
  byId(field + "-file").onchange = async (e) => {
    try {
      const f = e.target.files[0];
      if (!f) return;
      if (f.size > 3 * 1024 * 1024)
        throw Error(
          "Dosyayı ilgili kayıtlarla sınırlandırıp 3 MiB altında içe aktar.",
        );
      appendEntries(kind, (await f.text()).replace(/^\uFEFF/, ""));
    } catch (err) {
      state.textContent = err.message;
    } finally {
      e.target.value = "";
    }
  };
  byId("add-" + field).onclick = () => {
    try {
      const v = byId(field + "-choice");
      if (!v.value.trim()) return;
      appendEntries(kind, v.value);
      v.value = "";
    } catch (err) {
      state.textContent = err.message;
    }
  };
}
byId("extension-choice").onfocus = async () => {
  try {
    const names = (await extensionSummary()).map((x) => x.name);
    byId("known-extensions").replaceChildren(
      ...names.map((v) => new Option(v, v)),
    );
  } catch (err) {
    state.textContent = friendlyError(err);
  }
};
byId("package-choice").onfocus = async () => {
  const distro = fields.distro.value,
    release = fields.release.value;
  if (!release || !fields.release.validity.valid) return;
  try {
    const rows = await factsFor(distro, release);
    if (distro !== fields.distro.value || release !== fields.release.value)
      return;
    const names = [
      ...new Set(
        rows
          .filter(
            (x) =>
              x.kind === "packages" &&
              x.repo === fields.repo.value &&
              x.arch === fields.arch.value,
          )
          .map((x) => x.package),
      ),
    ].sort();
    byId("known-packages").replaceChildren(
      ...names.map((v) => new Option(v, v)),
    );
  } catch (err) {
    state.textContent = friendlyError(err);
  }
};
fields.distro.onchange =
  fields.repo.onchange =
  fields.release.onchange =
    fieldsForOS;
byId("new-profile").onclick = () => {
  loadProfile(null);
  fields.name.focus();
};
select.onchange = () =>
  loadProfile(store.profiles.find((x) => x.id === select.value));
form.onsubmit = (e) => {
  e.preventDefault();
  try {
    const profile = { id: editing || crypto.randomUUID() };
    for (const [key, field] of Object.entries(fields))
      profile[key] = ["packages", "extensions"].includes(key)
        ? parseInventory(field.value, key)
        : field.value.trim();
    if (!profile.name || Number(profile.pg.split(".")[0]) < 15)
      throw Error("Profil adı ve PostgreSQL 15 veya üzeri bir sürüm gir.");
    if (byId("stream-field").hidden) profile.stream = "";
    const latest = readProfiles();
    const original = store.profiles.find((x) => x.id === profile.id);
    if (
      editing &&
      JSON.stringify(original) !==
        JSON.stringify(latest.profiles.find((x) => x.id === profile.id))
    )
      throw Error(
        "Bu profil başka bir sekmede değiştirildi. Güncel bilgiyi görmek için sayfayı yenile.",
      );
    const others = latest.profiles.filter((x) => x.id !== profile.id);
    persist({ selected: profile.id, profiles: [...others, profile] });
    loadProfile(profile);
    state.textContent = "Profil kaydedildi ve bülten için seçildi.";
  } catch (err) {
    state.textContent = err.message;
  }
};
byId("remove-profile").onclick = () => {
  const old = store.profiles.find((p) => p.id === editing);
  if (!old || !confirm(old.name + " profili bu cihazdan silinsin mi?")) return;
  try {
    const latest = readProfiles();
    const rest = latest.profiles.filter((x) => x.id !== editing);
    persist({
      profiles: rest,
      selected:
        latest.selected === editing ? rest[0]?.id || "" : latest.selected,
    });
    localStorage.removeItem("pg-gundem-advisories-" + old.id);
    loadProfile(selectedProfile(store));
    state.textContent = "Profil silindi.";
  } catch (err) {
    state.textContent = err.message;
  }
};
loadProfile(selectedProfile(store));
getJSON("/api/catalog/options")
  .then((d) => {
    sourceOptions = d.sources || [];
    fieldsForOS();
  })
  .catch(() => {});
