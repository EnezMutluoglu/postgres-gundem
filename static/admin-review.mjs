import {
  byId,
  node,
  link,
  dateText,
  dataTable,
  friendlyError,
} from "./tools-ui.mjs";

const review = byId("review-panel"),
  reviewState = byId("review-state"),
  work = byId("review-work");
let offset = 0,
  count = 0,
  generation = 0;
const limit = 8;
const kindNames = {
  official: "Resmî metin",
  body: "Makale bölümü",
  press: "Başlık veya özet",
};
function failureText(checks, reason) {
  return [...new Set([reason, ...(checks || [])].filter(Boolean))].join(" · ");
}
function markedText(text, checks) {
  const paragraph = node("p");
  const terms = [
    ...new Set(
      (checks || [])
        .flatMap(
          (s) =>
            s.match(
              /(?:[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9_]+|[A-Z]{2,}[A-Z0-9_]*|\d+(?:\.\d+)+|«[^»]+»|\x60[^\x60]+\x60)/g,
            ) || [],
        )
        .map((s) => s.replace(/^[«\x60]|[»\x60]$/g, "")),
    ),
  ].sort((a, b) => b.length - a.length);
  if (!terms.length) {
    paragraph.textContent = text;
    return paragraph;
  }
  const re = new RegExp(
    "(" +
      terms.map((s) => s.replace(/[.*+?^$()|[\]\\{}]/g, "\\$&")).join("|") +
      ")",
    "g",
  );
  for (const [i, piece] of text.split(re).entries())
    paragraph.append(
      i % 2 ? node("mark", piece) : document.createTextNode(piece),
    );
  return paragraph;
}
function rowEditor(row) {
  const d = node("details"),
    heading = node(
      "summary",
      (kindNames[row.kind] || row.kind) +
        " · " +
        String(row.source || "").slice(0, 100),
    );
  d.append(heading);
  let filled = false;
  d.ontoggle = () => {
    if (!d.open || filled) return;
    filled = true;
    const original = node("section"),
      candidate = node("section");
    original.append(
      node("h3", "Özgün metin · " + row.language),
      markedText(row.source || "", row.checks),
    );
    candidate.append(
      node("h3", "Modelin son önerisi"),
      markedText(
        row.candidate || "Önceki model yanıtı saklanmamış.",
        row.checks,
      ),
    );
    const partial = row.candidate_source && row.candidate_source !== row.source;
    if (partial)
      candidate.append(
        node(
          "p",
          "Bu öneri yalnız aşağıdaki kaynak parçası için üretilmiş.",
          "tool-note warn",
        ),
        node("p", row.candidate_source),
      );
    const side = node("div", undefined, "tool-grid wide");
    side.append(original, candidate);
    if (row.checked_at)
      d.append(
        node(
          "p",
          "Son deneme · " + new Date(row.checked_at * 1000).toLocaleString("tr-TR"),
          "tool-note",
        ),
      );
    d.append(side);
    d.append(
      node(
        "p",
        failureText(row.checks, row.reason) ||
          "Doğrulama ayrıntısı kaydedilmemiş.",
        "tool-issues",
      ),
    );
    const form = node("form"),
      trLabel = node("label", "Onaylanacak Türkçe metnin tamamı"),
      tr = node("textarea");
    tr.value = partial ? "" : row.candidate || "";
    tr.required = true;
    tr.rows = 4;
    trLabel.append(tr);
    const whyLabel = node("label", "Teknik uyarıyı aşma gerekçesi"),
      why = node("textarea");
    why.rows = 2;
    whyLabel.append(why);
    tr.oninput = () => {
      why.required = false;
    };
    const submit = node("button", "Düzeltmeyi onayla", "tool-primary");
    submit.type = "submit";
    const feedback = node("p", "", "tool-status");
    feedback.setAttribute("role", "status");
    form.append(trLabel, whyLabel, submit, feedback);
    d.append(form);
    form.onsubmit = async (e) => {
      e.preventDefault();
      submit.disabled = true;
      feedback.textContent = "";
      try {
        await api("ceviri-inceleme", {
          kind: row.kind,
          ref: row.ref,
          part: row.part,
          token: row.token,
          translation: tr.value.trim(),
          reason: why.value.trim(),
        });
        reviewState.textContent = "Düzeltme çeviri belleğine kaydedildi.";
        if (offset > 0 && count - offset === 1) offset -= limit;
        await refresh();
        await loadReviews("Düzeltme kaydedildi. ");
      } catch (err) {
        feedback.textContent = [err.message, ...(err.checks || [])].join(" · ");
        if (err.status === 422) {
          why.required = true;
          why.focus();
        }
        if (err.status === 409) {
          const reload = node("button", "Güncel kaydı oku", "tool-secondary");
          reload.type = "button";
          reload.onclick = () => loadReviews();
          feedback.append(" ", reload);
          submit.disabled = true;
          return;
        }
      } finally {
        if (!feedback.querySelector("button")) submit.disabled = false;
      }
    };
  };
  return d;
}
async function loadReviews(prefix = "") {
  const id = ++generation;
  reviewState.textContent = prefix + "Sorunlu bölümler okunuyor…";
  try {
    const data = await api(
      "ceviri-inceleme?offset=" + offset + "&limit=" + limit,
    );
    if (id !== generation) return;
    count = data.total;
    offset = data.offset;
    if (offset >= count && offset > 0) {
      offset = Math.max(0, Math.floor((count - 1) / limit) * limit);
      return loadReviews(prefix);
    }
    work.replaceChildren(...data.items.map(rowEditor));
    byId("review-prev").disabled = !offset;
    byId("review-next").disabled = offset + data.items.length >= count;
    byId("review-page").textContent = count
      ? offset + 1 + "–" + (offset + data.items.length) + " / " + count
      : "";
    reviewState.textContent =
      prefix +
      (count
        ? count + " bölüm yönetici incelemesine açık."
        : "İncelenecek sorunlu çeviri yok.");
  } catch (err) {
    if (id === generation) reviewState.textContent = friendlyError(err);
  }
}
review.ontoggle = () => {
  if (review.open) loadReviews();
};
byId("review-prev").onclick = () => {
  offset = Math.max(0, offset - limit);
  loadReviews();
};
byId("review-next").onclick = () => {
  if (offset + limit < count) {
    offset += limit;
    loadReviews();
  }
};

const sources = byId("source-panel"),
  sourceState = byId("source-state");
let sourceGeneration = 0;
function pagination(label, current, pages, choose) {
  const nav = node("div", undefined, "tool-pagination");
  nav.append(node("span", label + " " + current + " / " + pages));
  for (const [target, text] of [
    [current - 1, "Önceki"],
    [current + 1, "Sonraki"],
  ]) {
    const b = node("button", text, "tool-secondary");
    b.type = "button";
    b.disabled = target < 1 || target > pages;
    b.onclick = () => choose(target);
    nav.append(b);
  }
  return nav;
}

const translations = byId("translations-panel");
let translationGeneration = 0;
async function loadTranslations(
  page = 1,
  q = byId("translations-query").value.trim(),
) {
  const id = ++translationGeneration,
    state = byId("translations-state"),
    list = byId("translations-list");
  state.textContent = "Çeviriler okunuyor…";
  list.replaceChildren();
  try {
    const data = await api("ceviriler?" + new URLSearchParams({ page, q }));
    if (id !== translationGeneration) return;
    state.textContent = data.total
      ? data.total + " çeviri bulundu."
      : "Bu aramayla eşleşen çeviri yok.";
    for (const row of data.items) {
      const pair = node("article", undefined, "diff-row"),
        source = node("div"),
        tr = node("div"),
        original = node("p", row.original);
      original.lang = row.language;
      original.dir = "auto";
      source.append(node("strong", "Özgün metin · " + row.language), original);
      tr.append(node("strong", "Türkçe"), node("p", row.translation));
      if (row.saved_at) tr.append(node("small", date(row.saved_at * 1000)));
      pair.append(source, tr);
      list.append(pair);
    }
    if (data.pages > 1)
      list.append(
        pagination("Sayfa", page, data.pages, (n) => {
          loadTranslations(n, q);
          translations.scrollIntoView({ block: "start" });
        }),
      );
  } catch (err) {
    if (id === translationGeneration) state.textContent = friendlyError(err);
  }
}
translations.ontoggle = () => {
  if (translations.open) loadTranslations();
};
byId("translations-form").onsubmit = (event) => {
  event.preventDefault();
  loadTranslations();
};

async function loadSources(
  note = "",
  page = 1,
  candidatePage = 1,
  automaticPage = 1,
) {
  const id = ++sourceGeneration;
  sourceState.textContent = "Kaynaklar okunuyor…";
  try {
    const data = await api(
        "catalog/sources?" +
          new URLSearchParams({
            page,
            candidate_page: candidatePage,
            automatic_page: automaticPage,
          }),
      ),
      box = byId("source-work");
    if (id !== sourceGeneration) return;
    if (candidatePage > data.candidate_pages && candidatePage > 1)
      return loadSources(
        note,
        page,
        Math.max(1, data.candidate_pages),
        automaticPage,
      );
    if (automaticPage > data.discovery?.pages && automaticPage > 1)
      return loadSources(
        note,
        page,
        candidatePage,
        Math.max(1, data.discovery.pages),
      );
    const historyOpen = byId("source-history")?.open;
    box.replaceChildren();
    const pending = (data.candidates || []).filter(
      (c) => c.status === "pending" || c.status === "candidate",
    );
    const timestamp = (value) =>
      date(typeof value === "number" ? value * 1000 : value);
    function sourceCard(c, automatic) {
      const item = node("article", undefined, "source-candidate");
      item.append(node("h4", c.key), link(c.url, c.url));
      if (c.evidence) item.append(link(c.evidence, "Yayıncı kaydını aç"));
      const reason =
        c.reason ||
        (automatic
          ? "Doğrulama ayrıntısı kaydedilmemiş."
          : c.checked
            ? "Otomatik doğrulama tamamlanamadı."
            : "Otomatik doğrulama bekleniyor.");
      item.append(node("p", reason));
      if (automatic && c.issue) {
        item.append(
          node("p", "Doğrulama ertelendi · " + c.issue, "tool-note warn"),
        );
        if (c.verified)
          item.append(
            node(
              "p",
              "Son başarılı doğrulama · " + timestamp(c.verified),
              "tool-status",
            ),
          );
      }
      if (c.checked)
        item.append(
          node("p", "Son denetim · " + timestamp(c.checked), "tool-status"),
        );
      const actions = node("div", undefined, "tool-actions");
      const choices = automatic
        ? [
            [
              "reject",
              "Otomatik onayı geri al",
              "Kaynağın otomatik onayı geri alındı.",
            ],
          ]
        : [
            ["approve", "Kaynağı onayla", "Kaynak onaylandı."],
            ["reject", "Reddet", "Aday reddedildi."],
          ];
      for (const [decision, label, result] of choices) {
        const b = node("button", label, "tool-secondary");
        b.type = "button";
        b.onclick = async () => {
          for (const button of actions.children) button.disabled = true;
          try {
            await api("catalog/sources/" + encodeURIComponent(c.id), {
              decision,
            });
            await loadSources(result, page, candidatePage, automaticPage);
          } catch (err) {
            if (err.status === 409) {
              await loadSources(
                "Kaynağın durumu değişti.",
                page,
                candidatePage,
                automaticPage,
              );
              return;
            }
            sourceState.textContent = friendlyError(err);
            for (const button of actions.children) button.disabled = false;
          }
        };
        actions.append(b);
      }
      item.append(actions);
      return item;
    }
    if (data.discovery) {
      const scan = data.discovery,
        times = node("dl");
      box.append(node("h3", "Günlük kaynak keşfi"));
      if (scan.running) box.append(node("p", "Keşif sürüyor.", "tool-note"));
      for (const [label, value] of [
        [
          "Son tamamlanan keşif",
          timestamp(scan.last) || "İlk keşif bekleniyor",
        ],
        ["Sonraki keşif", timestamp(scan.next) || "Planlanıyor"],
        ["Otomatik onaylı adres", String(scan.automatic ?? 0)],
      ])
        times.append(node("dt", label), node("dd", value));
      box.append(times);
      if (scan.errors > 0)
        box.append(
          node(
            "p",
            "Son keşifte " +
              scan.errors +
              " kaynak için ayna listesi alınamadı.",
            "tool-note warn",
          ),
        );
      if (scan.recent?.length) {
        const recent = node("details");
        recent.id = "source-history";
        recent.open = Boolean(historyOpen || automaticPage > 1);
        recent.append(node("summary", "Otomatik onaylanan adresler"));
        for (const c of scan.recent) recent.append(sourceCard(c, true));
        if (scan.pages > 1)
          recent.append(
            pagination("Onay sayfası", scan.page, scan.pages, (n) =>
              loadSources("", page, candidatePage, n),
            ),
          );
        box.append(recent);
      }
    }
    box.append(node("h3", "İnceleme bekleyen adresler"));
    if (!pending.length) box.append(node("p", "İnceleme bekleyen adres yok."));
    for (const c of pending) box.append(sourceCard(c, false));
    if (data.candidate_pages > 1)
      box.append(
        pagination("Aday sayfası", candidatePage, data.candidate_pages, (n) =>
          loadSources("", page, n, automaticPage),
        ),
      );
    const list = node("details"),
      fail = data.sources.filter((s) => s.error || s.primary_error);
    list.append(node("summary", "Kayıtlı kaynaklar (" + data.total + ")"));
    const table = (rows) =>
      dataTable(
        ["Kaynak ve kapsam", "Kullanılan adres", "Son doğrulama", "Durum"],
        rows.map((s) => [
          [s.label || s.key, s.distro, s.release, s.arch, s.repo]
            .filter(Boolean)
            .join(" · "),
          s.no_vex
            ? link(s.index_url, "Red Hat yayın dizini")
            : s.active_url || s.url
              ? link(
                  s.active_url || s.url,
                  s.active_url && s.active_url !== s.url
                    ? "Yedek kaynak"
                    : "Birincil kaynak",
                )
              : null,
          dateText(s.retrieved),
          s.error ||
            (s.no_vex && "VEX belgesi dizinde yok · RHEL etkisi bilinmiyor") ||
            (s.primary_error && "Yedek devrede · " + s.primary_error) ||
            (s.no_stable_release &&
              "GitHub’da henüz kararlı sürüm yayımlanmamış") ||
            (s.retrieved ? "Doğrulandı" : "İlk kontrol bekleniyor"),
        ]),
      );
    if (fail.length) {
      box.append(node("h3", "Kontrolü başarısız kaynaklar"), table(fail));
    }
    const absent = data.sources.filter((s) => s.no_vex && !s.error);
    if (absent.length)
      box.append(
        node(
          "p",
          "Bu sayfada " +
            absent.length +
            " CVE için Red Hat VEX belgesi yayımlanmamış. Belgeler günlük kontrol edilir.",
        ),
      );
    let shown = false;
    list.ontoggle = () => {
      if (list.open && !shown) {
        shown = true;
        list.append(table(data.sources));
      }
    };
    box.append(list);
    if (data.pages > 1) {
      box.append(
        pagination("Kaynak sayfası", page, data.pages, (n) =>
          loadSources("", n, candidatePage, automaticPage),
        ),
      );
      if (page > 1) list.open = true;
    }
    sourceState.textContent = [
      note,
      (data.candidate_total ?? pending.length) +
        " aday · Bu sayfada " +
        fail.length +
        " kaynak hatası",
    ]
      .filter(Boolean)
      .join(" ");
  } catch (err) {
    if (id === sourceGeneration) sourceState.textContent = friendlyError(err);
  }
}
byId("source-reload").onclick = () => loadSources();
sources.ontoggle = () => {
  if (sources.open) loadSources();
};
