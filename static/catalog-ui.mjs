import {
  DISTRIBUTIONS,
  ARCHES,
  REPOS,
  selectedProfile,
  locationMatches,
} from "./profile-data.mjs";
import {
  byId,
  node,
  link,
  getJSON,
  dateText,
  dataTable,
  coverage,
  choices,
  friendlyError,
} from "./tools-ui.mjs";
let page = 1,
  query = "",
  activeRequest = 0;
const results = byId("catalog-results"),
  state = byId("catalog-state");
const os = byId("package-distro"),
  architecture = byId("package-arch");
choices(os, DISTRIBUTIONS, "Tüm dağıtımlar");
choices(architecture, ARCHES, "Her iki mimari");
let visibleItems = [];
function renderItems() {
  const open = new Set(
    [...results.querySelectorAll("details[data-extension][open]")].map(
      (n) => n.dataset.extension,
    ),
  );
  results.replaceChildren(
    ...visibleItems.map((x) => {
      const card = extensionCard(x);
      if (open.has(x.name))
        card.querySelector("details[data-extension]").open = true;
      return card;
    }),
  );
}
os.onchange = architecture.onchange = renderItems;
function extensionCard(x) {
  const a = node("article"),
    h = node("h2", x.name + (x.version ? " · " + x.version : ""));
  a.append(
    h,
    node("p", x.description_tr || x.description || "Açıklama bekleniyor."),
  );
  if (x.release_status === "testing" || x.release_status === "unstable")
    a.append(
      node(
        "p",
        x.release_status === "testing" ? "Test sürümü" : "Kararsız sürüm",
        "tool-note warn",
      ),
    );
  if (!x.description_tr && x.description)
    a.append(
      node(
        "small",
        "Özgün açıklama · Türkçe karşılık henüz doğrulanmadı.",
        "tool-status",
      ),
    );
  if (x.description_tr && x.description && x.description !== x.description_tr) {
    const d = node("details");
    d.append(node("summary", "Özgün açıklama"), node("p", x.description));
    a.append(d);
  }
  const detail = node("details"),
    sum = node("summary", "Uyumluluk ve paketler");
  detail.dataset.extension = x.name;
  detail.append(sum);
  a.append(detail);
  let built = false;
  detail.ontoggle = () => {
    if (!detail.open || built) return;
    built = true;
    detail.append(node("h3", "Desteklenen PostgreSQL sürümleri"));
    const rules = coverage(x);
    detail.append(
      ...(rules.length
        ? rules
        : [
            node(
              "p",
              "Proje tarafından bildirilen bir sürüm aralığı henüz doğrulanamadı.",
            ),
          ]),
    );
    if (x.dependencies?.length)
      detail.append(
        node("h3", "Proje bağımlılıkları"),
        node("p", x.dependencies.join(" · ")),
      );
    detail.append(node("h3", "Depodaki paketler"));
    const profile = selectedProfile(),
      packages = x.packages || [];
    if (profile) {
      const matches = packages.filter((p) => locationMatches(p, profile));
      detail.append(
        node(
          "p",
          profile.name +
            " · " +
            (matches.length
              ? matches.length + " paket kaydı eşleşti."
              : "Seçili profil için paket doğrulanamadı."),
          "tool-note",
        ),
      );
    }
    const filtered = packages.filter(
      (p) =>
        (!os.value || p.distro === os.value) &&
        (!architecture.value || p.arch === architecture.value),
    );
    if (filtered.length)
      detail.append(
        dataTable(
          [
            "Dağıtım / depo",
            "PostgreSQL",
            "Mimari",
            "Paket ve sürüm",
            "Kaynak",
          ],
          filtered.map((p) => [
            (DISTRIBUTIONS[p.distro] || p.distro) +
              " " +
              p.release +
              " · " +
              (REPOS[p.repo] || p.repo) +
              (p.stream ? " · " + p.stream : ""),
            p.pg || "Belirtilmedi",
            ARCHES[p.arch] || p.arch,
            p.package + " " + p.version,
            p.source_url
              ? link(
                  p.source_url,
                  (p.stale ? "Eski kayıt · " : "") + dateText(p.checked),
                )
              : "Kaynak bekleniyor",
          ]),
        ),
      );
    else
      detail.append(
        node(
          "p",
          filtered.length === packages.length
            ? "Katalogda bu eklenti için doğrulanmış bir paket kaydı henüz yok."
            : "Seçilen dağıtım ve mimari için doğrulanmış paket kaydı yok.",
        ),
      );
    for (const s of x.sources || [])
      if (s.url) {
        const p = node("p");
        p.append(
          link(s.url, s.project_version ? "GitHub proje sürümü · " + s.project_version : "Proje veya katalog kaydı"),
          " · ",
          dateText(s.checked),
        );
        detail.append(p);
      }
  };
  return a;
}
async function load() {
  const rev = ++activeRequest;
  state.textContent = "Katalog okunuyor…";
  try {
    const data = await getJSON("/api/catalog", { q: query, page });
    if (rev !== activeRequest) return;
    visibleItems = data.items;
    renderItems();
    state.textContent = data.total
      ? data.total +
        " eklenti" +
        (data.checked ? " · Son kontrol " + dateText(data.checked) : "")
      : query
        ? "Bu aramayla eşleşen eklenti bulunamadı."
        : "Eklenti dizinlerinin ilk taraması bekleniyor.";
    byId("page-no").textContent = data.total
      ? "Sayfa " + page + " / " + data.pages
      : "";
    byId("prev-page").disabled = page <= 1;
    byId("next-page").disabled = page >= data.pages;
  } catch (err) {
    if (rev === activeRequest) state.textContent = friendlyError(err);
  }
}
byId("catalog-form").onsubmit = (e) => {
  e.preventDefault();
  query = byId("catalog-q").value.trim();
  page = 1;
  load();
};
byId("prev-page").onclick = () => {
  if (page > 1) {
    page--;
    load();
  }
};
byId("next-page").onclick = () => {
  page++;
  load();
};
load();
