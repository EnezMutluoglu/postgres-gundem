export const byId = (id) => document.getElementById(id);
export function node(tag, text, cls) {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}
export function link(url, label) {
  let parsed;
  try {
    parsed = new URL(url, location.origin);
  } catch {
    return node("span", label);
  }
  if (!["http:", "https:"].includes(parsed.protocol))
    return node("span", label);
  const a = node("a", label);
  a.href = parsed.href;
  if (parsed.origin !== location.origin) {
    a.rel = "noopener noreferrer";
    a.target = "_blank";
  }
  return a;
}
export function dateText(value) {
  if (!value) return "Henüz doğrulanmadı";
  const d = new Date(typeof value === "number" ? value * 1000 : value);
  return isNaN(d)
    ? "Tarih doğrulanamadı"
    : d.toLocaleDateString("tr-TR", { timeZone: "Europe/Istanbul" });
}
export async function getJSON(path, params = {}) {
  const url = new URL(path, location.origin);
  for (const [k, v] of Object.entries(params))
    if (v !== "" && v != null) url.searchParams.set(k, v);
  const res = await fetch(url, {
    signal: AbortSignal.timeout(30000),
    cache: "no-cache",
  });
  if (!res.ok) {
    const result = await res.json().catch(() => ({}));
    throw Error(result.error || "Veriler alınamadı (HTTP " + res.status + ").");
  }
  return res.json();
}
const cache = new Map();
export function expireIndexes() {
  cache.clear();
}
export async function publicPages(path, params) {
  const key = JSON.stringify([path, params]);
  const prev = cache.get(key);
  if (prev && Date.now() - prev.at < 15 * 60000) return prev.value;
  const value = (async () => {
    let all = [],
      page = 1;
    while (true) {
      const data = await getJSON(path, { ...params, page });
      if (!Array.isArray(data.items))
        throw Error("Katalog yanıtı doğrulanamadı.");
      all.push(...data.items);
      if (page >= data.pages || !data.items.length) break;
      page++;
    }
    return all;
  })();
  cache.set(key, { at: Date.now(), value });
  try {
    return await value;
  } catch (e) {
    if (cache.get(key)?.value === value) cache.delete(key);
    throw e;
  }
}
export function factsFor(distro, release) {
  // This is a shared OS release index; package lists, versions and profile IDs stay on the device.
  return publicPages("/api/catalog/facts", { distro, release });
}
export const extensionSummary = () =>
  publicPages("/api/catalog", { summary: 1 });
export function choices(select, values, empty = null) {
  select.replaceChildren();
  if (empty != null) select.add(new Option(empty, ""));
  for (const [v, name] of Object.entries(values))
    select.add(new Option(name, v));
}
export function dataTable(headers, rows) {
  const wrapper = node("div", undefined, "table-wrap"),
    table = node("table", undefined, "tool-table");
  const header = table.createTHead().insertRow();
  for (const label of headers) {
    const th = node("th", label);
    th.scope = "col";
    header.append(th);
  }
  const body = table.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    for (const v of row) {
      const td = tr.insertCell();
      if (v instanceof Node) td.append(v);
      else td.textContent = v || "—";
    }
  }
  wrapper.append(table);
  return wrapper;
}
export function coverage(item) {
  return (item.compatibility || []).map((v) => {
    const label =
      v.range ||
      (v.majors || []).join(", ") ||
      (v.min_major == null ? "" : v.min_major + " ve üzeri") +
        (v.max_major == null ? "" : " / en çok " + v.max_major);
    const line = node("div");
    line.append(
      node(
        "span",
        (v.relation === "prerequisite"
          ? "Projenin çalışma gereksinimi · "
          : "") + (label || "Aralık belirtilmemiş"),
      ),
    );
    if (v.source) line.append(" · ", link(v.source, "Proje kaynağı"));
    if (v.checked)
      line.append(
        " · ",
        v.stale ? "Son başarılı kontrol " : "",
        dateText(v.checked),
      );
    return line;
  });
}
export const friendlyError = (err) =>
  err.name === "TypeError" || err.name === "TimeoutError"
    ? "Kaynağa şu anda ulaşılamadı. Sayfayı yenileyerek tekrar deneyebilirsin."
    : err.message;
