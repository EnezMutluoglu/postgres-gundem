"use strict";
const el = (id) => document.getElementById(id);
let csrf = "",
  available = "",
  poll;
async function api(path, body) {
  const res = await fetch(
    "/api/admin/" + path,
    body === undefined
      ? { cache: "no-store" }
      : {
          method: "POST",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
          body: JSON.stringify(body),
        },
  );
  if (!res.ok) {
    if (res.status === 401 && path !== "login") {
      clearInterval(poll);
      el("dashboard").hidden = true;
      el("login").hidden = false;
    }
    const response = await res.json().catch(() => ({}));
    const failure = Error(response.error ||
      {
        401: "Oturum açın veya parolanızı kontrol edin.",
        403: "Sayfayı yenileyip tekrar deneyin.",
        409: "Sürüm bilgisi değişti. Yeniden denetleyin.",
        429: "Çok sayıda giriş denemesi. Bir dakika sonra deneyin.",
        503: "Yönetim hizmeti hazır değil.",
      }[res.status] || "İstek tamamlanamadı.",
    );
    failure.status = res.status;
    failure.checks = response.checks || [];
    throw failure;
  }
  return res.json();
}
function display(id, rows) {
  const list = el(id);
  list.replaceChildren();
  for (const [key, value] of rows) {
    const dt = document.createElement("dt"),
      dd = document.createElement("dd");
    dt.textContent = key;
    dd.append(value ?? "Bekleniyor");
    list.append(dt, dd);
  }
}
function panelCount(id, count) {
  if (!count) return count;
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = String(count);
  const panel = el(id);
  button.setAttribute("aria-controls", id);
  button.setAttribute(
    "aria-label",
    panel.querySelector("summary").textContent + " (" + count + ")",
  );
  button.onclick = () => {
    panel.open = true;
    panel.querySelector("summary").focus();
    panel.scrollIntoView({ block: "nearest" });
  };
  return button;
}
const date = (x) => (x ? new Date(x).toLocaleString("tr-TR") : null);
async function refresh() {
  const s = await api("status"),
    r = s.release;
  display("health-list", [
    ["Panel", "Çalışıyor"],
    ["SQLite", s.database ? "Hazır" : "Hata"],
    ["Yerel model", s.model ? "Hazır" : "Yanıt bekleniyor"],
    ["Son başarılı tarama", date(s.last_scan)],
    ["Toplam bekleyen çeviri", s.total_pending],
    ["Bülten, CVE, katalog ve arşiv metinleri", s.pending],
    ["Dış basın · başlık", s.press_pending?.titles],
    ["Dış basın · özet", s.press_pending?.excerpts],
    ["Dış basın · makale bölümü", s.press_pending?.parts],
    [
      "Çeviri belleğindeki metin",
      panelCount("translations-panel", s.memory_entries),
    ],
    ["İnceleme bekleyen çeviri", panelCount("review-panel", s.original_only)],
    [
      "Sonraki sorunlu çeviri denemesi",
      s.retry_ready
        ? s.retry_ready + " kayıt sırada"
        : s.next_retry
          ? date(s.next_retry * 1000)
          : "—",
    ],
    [
      "Son hata kaydı",
      s.translation_error
        ? date(s.translation_error.time) + " · " + s.translation_error.message +
          (s.model && s.translation_error.message === "Yerel model yanıt vermedi."
            ? " Model şu anda hazır."
            : "")
        : "Kayıt yok",
    ],
    ["Son aylık arşiv", s.archive],
    ["Boş disk", (s.free / 2 ** 30).toFixed(1) + " GiB"],
  ]);
  display("release-list", [
    ["Kurulu sürüm", s.version],
    ["Sunucu", r.platform],
    ["Yeni sürüm", r.available || "—"],
    [
      "İndirme üst sınırı",
      r.bytes ? (r.bytes / 2 ** 20).toFixed(0) + " MiB" : "—",
    ],
    ["Son denetim", date(r.checked)],
    ["İşlem", r.message],
  ]);
  el("retry-translations").hidden = !s.original_only;
  const sources = { official: "Resmî bülten", press: "Başlık veya özet", body: "Makale gövdesi" };
  const failures = s.failures || [];
  el("failure-details").hidden = !failures.length;
  display("failure-list", failures.map((f) => [
    sources[f.kind] || f.kind, f.count + " bölüm · " + (f.reason || "Neden kaydedilmedi"),
  ]));
  el("notes").textContent = r.notes || "";
  available = r.available || "";
  el("apply").hidden = !available || r.busy;
}
function report(err) {
  el("feedback").textContent = err.message;
}
async function openPanel() {
  el("login").hidden = true;
  el("dashboard").hidden = false;
  await refresh();
  clearInterval(poll);
  poll = setInterval(() => refresh().catch(report), 10000);
}
el("login").onsubmit = async (e) => {
  e.preventDefault();
  try {
    const v = await api("login", { password: el("password").value });
    csrf = v.csrf;
    el("password").value = "";
    el("feedback").textContent = "";
    await openPanel();
  } catch (err) {
    report(err);
  }
};
el("logout").onclick = () =>
  api("logout", {})
    .then(() => location.reload())
    .catch(report);
el("retry-translations").onclick = async () => {
  const button = el("retry-translations");
  button.disabled = true;
  try {
    const result = await api("retry-translations", {});
    el("feedback").textContent =
      result.requeued + " bölüm yeniden çeviri sırasına alındı.";
    await refresh();
  } catch (err) {
    report(err);
  } finally {
    button.disabled = false;
  }
};
for (const action of ["check", "apply"])
  el(action).onclick = async () => {
    const button = el(action);
    if (
      action === "apply" &&
      !confirm(
        available +
          " sürümü kurulsun mu? Geçişte panel kısa süre yeniden başlatılır.",
      )
    )
      return;
    button.disabled = true;
    try {
      await api(action, { version: available });
      el("feedback").textContent = "İstek alındı.";
      await refresh();
    } catch (err) {
      report(err);
    } finally {
      button.disabled = false;
    }
  };
api("session")
  .then((s) => {
    csrf = s.csrf;
    if (s.authenticated) return openPanel();
    el("login").hidden = false;
  })
  .catch(report);
