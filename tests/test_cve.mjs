import test from "node:test";
import assert from "node:assert/strict";
import {
  matches,
  draft,
  messageFile,
  installedVersion,
} from "../static/cve-data.mjs";

const pg = { major: "16", fixed: "16.10" };
const helper = {
  affected: "≥ 1.24.0 ve < 1.26.2",
  versionStartIncluding: "1.24.0",
  versionEndExcluding: "1.26.2",
  fixed: "1.26.2",
};

test("GitLab CE filters package revisions and excludes the fixed release", () => {
  const version = (s) => installedVersion("GitLab CE", s);
  const branch = {
    versionStartIncluding: "19.5",
    versionEndExcluding: "19.5.6",
  };
  for (const input of ["19.5.5", "v19.5.5", "19.5.5-ce.0", "19.5.5-ce.0.el9"]) {
    assert.equal(version(input), "19.5.5");
    assert.ok(matches(branch, version(input)));
  }
  assert.ok(!matches(branch, version("19.5.6-ce.0")));
  assert.ok(!matches(branch, version("19.4.9")));
  for (const input of ["19.5.5-ee.0", "19.5", "19.5.5-rc1"])
    assert.equal(version(input), null);
  assert.equal(installedVersion("PostgreSQL", "16"), "16");
  assert.equal(installedVersion("etcd", "19.5.5-ce.0"), null);
});

test("a patch excludes the fixed version and never spans PostgreSQL series", () => {
  for (const v of ["16", "16.0", "16.9"]) assert.ok(matches(pg, v));
  for (const v of ["15", "16.10", "16.11", "17.0"]) assert.ok(!matches(pg, v));
  assert.ok(!matches(helper, "1.23.9"));
  assert.ok(matches(helper, "1.24.0"));
  assert.ok(!matches(helper, "1.26.2"));
  assert.ok(!matches({ versionStartExcluding: "1.1" }, "1.1"));
  assert.ok(matches({ versionEndIncluding: "1.1.0" }, "1.1.0"));
  assert.ok(!matches({ version: "3.4.10" }, "3.4.1"));
});

test("drafts preserve per-series fixes, unknown patches, EOL and access conditions", () => {
  const item = {
    id: "CVE-2026-1234",
    service: "PostgreSQL",
    component: "client",
    tr: "Örnek uyarı",
    score: 9,
    url: "https://www.postgresql.org/support/security/CVE-2026-1234/",
    extra: true,
    pr: "H",
    matrix: [pg, { major: "13", fixed: "13.9" }],
  };
  const versions = {
    16: { latest: "16.12" },
    13: { supported: false, latest: "13.22" },
  };
  const single = draft([item], versions);
  assert.match(single.subject, /CVE-2026-1234 \(Kritik\)/);
  for (const s of [
    "16.10",
    "istemci araçları",
    "16.12",
    "13.9",
    "Destek sona erdi",
    "Yüksek yetkili",
    "ek işlemleri",
    "https://www.cve.org/CVERecord?id=CVE-2026-1234",
    item.url,
  ])
    assert.ok(single.body.includes(s), s);
  assert.ok(!single.body.includes("13.22"));
  const batch = draft(
    [
      item,
      {
        ...item,
        id: "CVE-2026-1235",
        service: "PgBouncer",
        url: "https://nvd.nist.gov/vuln/detail/CVE-2026-1235",
        fix_url: "https://www.pgbouncer.org/changelog.html",
        score: 8.9,
        pr: "N",
        matrix: [{ ...helper, fixed: "" }],
      },
    ],
    versions,
  );
  assert.match(batch.subject, /2 CVE/);
  assert.match(batch.subject, /1 kritik/);
  assert.match(batch.body, /PgBouncer · CVE-2026-1235 · Yüksek/);
  assert.match(batch.body, /üreticiden doğrulayın/);
  assert.match(batch.body, /başarısız girişleri/);
  for (const url of [
    item.url,
    "https://www.cve.org/CVERecord?id=CVE-2026-1235",
    "https://nvd.nist.gov/vuln/detail/CVE-2026-1235",
    "https://www.pgbouncer.org/changelog.html",
  ])
    assert.ok(batch.body.includes(url));
});

test("end-of-life branches direct users to migrate without inventing a fix", () => {
  const item = {
    id: "CVE-2023-40225",
    service: "HAProxy",
    score: 7.5,
    url: "https://nvd.nist.gov/vuln/detail/CVE-2023-40225",
    matrix: [{ affected: "2.5.x", fixed: "", unsupported: true }],
  };
  const { body } = draft([item], {});
  assert.match(body, /2\.5\.x → Seri desteği sona erdi/);
  assert.match(body, /https:\/\/www\.haproxy\.org\//);
  assert.doesNotMatch(body, /üreticiden doğrulayın/);
});

test("EML preserves Turkish text and cannot add recipients through a subject line", () => {
  const message = "Güncelleme ve giriş işlemleri\n".repeat(4000);
  const subject = "Güvenlik bildirimi · Şirket\r\nBcc: nobody@example.org";
  const [headers, body] = messageFile(subject, message).split("\r\n\r\n");
  assert.doesNotMatch(headers, /^(to|bcc|cc):/im);
  const decoded = Array.from(
    headers.matchAll(/=\?UTF-8\?B\?([^?]+)\?=/g),
    (m) => Buffer.from(m[1], "base64").toString(),
  ).join("");
  assert.equal(decoded, subject.replace(/\r\n/g, ""));
  assert.equal(
    Buffer.from(body, "base64").toString(),
    message.replace(/\n/g, "\r\n"),
  );
});
