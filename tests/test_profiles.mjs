import test from "node:test";
import assert from "node:assert/strict";
import {
  parseInventory,
  packageCompare,
  compareProfile,
  locationMatches,
  majorFits,
} from "../static/profile-data.mjs";

test("Debian package revisions preserve epoch, tilde, punctuation, numeric runs and binNMUs", () => {
  const vectors = [
    ["1:14-3", "16.9-1", 1],
    ["16.16~rc1-1", "16.16-1", -1],
    ["16.9-1", "16.12-1", -1],
    ["1.0", "1.0-0", 0],
    ["0:1.0002-001", "1.2-1", 0],
    ["16.12-1+deb12u9", "16.12-1+deb12u10", -1],
    ["16.12-1+b1", "16.12-1", 1],
    ["1.0a", "1.0+", -1],
    ["1.0~", "1.0~~", 1],
    ["1.0a0", "1.0a", 0],
  ];
  for (const [a, b, sign] of vectors)
    assert.equal(packageCompare(a, b, "deb"), sign, a + " vs " + b);
});
test("RPM EVR preserves epoch, caret snapshot, tilde prerelease and numeric segments", () => {
  for (const [a, b, sign] of [
    ["2:1-1", "1:20-2", 1],
    ["1.0~rc-1", "1.0-1", -1],
    ["1.0^git-1", "1.0-1", 1],
    ["1.0^git-1", "1.0.1-1", -1],
    ["1.0-1.el9_10", "1.0-1.el9_9", 1],
    ["1.0-01", "0:1.0-1", 0],
    ["1.0a-1", "1.0.1-1", -1],
    ["1.0+1-1", "1.0.1-1", 0],
  ])
    assert.equal(packageCompare(a, b, "rpm"), sign);
});
test("package and extension inventory text preserves source version and rejects conflicting entries", () => {
  assert.deepEqual(
    parseInventory(
      "postgresql-16\t16.16-1+b1\tpostgresql-16\t16.16-1\n",
      "packages",
    ),
    [
      {
        name: "postgresql-16",
        version: "16.16-1+b1",
        source: "postgresql-16",
        sourceVersion: "16.16-1",
      },
    ],
  );
  assert.deepEqual(
    parseInventory("postgis 3.7.0\nprivate_extension\n", "extensions"),
    [
      { name: "postgis", version: "3.7.0" },
      { name: "private_extension", version: "" },
    ],
  );
  assert.throws(() => parseInventory("postgis 3\npostgis 4", "extensions"));
  assert.throws(() => parseInventory("<bad> 1", "extensions"));
  assert.throws(() => parseInventory("a 1 a 1 other", "packages"));
});
const profile = {
  name: "p",
  distro: "debian",
  repo: "vendor",
  release: "12",
  arch: "arm64",
  pg: "16.12",
  stream: "",
  extensions: [{ name: "postgis" }],
  packages: [
    {
      name: "postgresql-16",
      version: "16.12-1+b1",
      source: "postgresql-16",
      sourceVersion: "16.12-1",
    },
  ],
};
const base = {
  distro: "debian",
  release: "12",
  repo: "vendor",
  arch: "arm64",
  pg: "16",
  stream: "",
  checked: 1234,
  stale: false,
};
const pkg = {
  ...base,
  kind: "packages",
  package: "postgresql-16",
  source_package: "postgresql-16",
  version: "16.12-1+deb12u2",
  source_version: "16.12-1+deb12u2",
  extensions: ["pgtap"],
};
const alert = {
  ...base,
  kind: "advisories",
  package_role: "source",
  package: "postgresql-16",
  status: "fixed",
  fixed: "16.12-1+deb12u1",
  cve: "CVE-2026-0001",
};
test("backported CVE and architecture evidence evaluated separately; full source revision wins", () => {
  const [issue] = compareProfile(profile, [pkg, alert]);
  assert.equal(issue.level, "risk");
  assert.equal(issue.released, true);
  const [noArch] = compareProfile(profile, [{ ...pkg, arch: "amd64" }, alert]);
  assert.equal(noArch.released, false);
  assert.equal(noArch.level, "risk");
  const [already] = compareProfile(profile, [
    pkg,
    { ...alert, fixed: "16.12-1" },
  ]);
  assert.equal(already.level, "ok");
  assert.equal(
    compareProfile(profile, [pkg, { ...alert, repo: "pgdg" }]).length,
    0,
  );
  const [partial] = compareProfile({ ...profile, packages: [] }, [pkg, alert]);
  assert.equal(partial.level, "unknown");
  const [stale] = compareProfile(profile, [pkg, { ...alert, stale: true }]);
  assert.equal(stale.level, "unknown");
  for (const version of ["16.99-1.pgdg12+1", "16.99-1PGDG.rhel9"]) {
    const mixed = {
      ...profile,
      packages: [
        {
          name: "postgresql-16",
          version,
          source: "postgresql-16",
          sourceVersion: version,
        },
      ],
    };
    assert.equal(compareProfile(mixed, [pkg, alert])[0].level, "unknown");
  }
});
test("six distributions and two architectures keep coverage isolated, unknown RPM stream cannot prove fixed", () => {
  for (const distro of ["debian", "ubuntu", "rhel", "rocky", "alma", "fedora"])
    for (const arch of ["amd64", "arm64"]) {
      const p = { ...profile, distro, arch, stream: "postgresql:16" };
      const mix = { ...pkg, distro, arch, stream: p.stream };
      assert.equal(locationMatches(mix, p), true);
      assert.equal(
        locationMatches({ ...mix, stream: "postgresql:15" }, p),
        false,
      );
      assert.equal(
        compareProfile(p, [
          mix,
          { ...alert, distro, arch, stream: p.stream },
        ])[0].released,
        true,
      );
    }
  const [uncertain] = compareProfile(profile, [
    pkg,
    { ...alert, stream: "postgresql:16" },
  ]);
  assert.equal(uncertain.level, "unknown");
});
test("extension names use confirmed package owners and declared compatibility only", () => {
  const extra = {
    ...pkg,
    package: "geo-lib",
    source_package: "geos-bundle",
    extensions: ["postgis"],
  };
  const extIssue = { ...alert, package: "geos-bundle" };
  assert.equal(compareProfile(profile, [extra, extIssue])[0].level, "unknown");
  assert.equal(
    compareProfile({ ...profile, extensions: [] }, [extra, extIssue]).length,
    0,
  );
  assert.equal(majorFits({ range: "Test sürümleri" }, 19), null);
  assert.equal(majorFits({ min_major: 14, max_major: 19 }, 19), true);
  assert.equal(majorFits({ majors: [15, 17] }, 16), false);
});
test("RHEL VEX selects the corrected build for a confirmed stream without re-flagging the broad product claim", () => {
  const target = {
    ...profile,
    pg: "15.10",
    distro: "rhel",
    release: "9",
    stream: "postgresql:15",
    packages: [
      { name: "postgresql-server", version: "15.10-2.module+el9.5.0" },
    ],
  };
  const broad = {
    ...alert,
    distro: "rhel",
    release: "9",
    pg: "",
    arch: "",
    stream: "",
    key: "vex:CVE-2024-10979",
    package: "postgresql-server",
    package_role: "binary",
    fixed: "",
    status: "affected",
  };
  const scoped = {
    ...broad,
    arch: "arm64",
    stream: "postgresql:15",
    fixed: "15.10-1.module+el9.5.0",
    status: "fixed",
  };
  assert.deepEqual(
    compareProfile(target, [broad, scoped]).map((r) => r.level),
    ["ok"],
  );
  assert.ok(
    compareProfile({ ...target, stream: "" }, [broad, scoped]).every(
      (r) => r.level === "unknown",
    ),
  );
  assert.deepEqual(
    compareProfile({ ...target, arch: "amd64" }, [broad, scoped]).map(
      (r) => r.level,
    ),
    ["risk"],
  );
});
