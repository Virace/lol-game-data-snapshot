// 同源读取示例。浏览器可直接 import，Node 24+ 也能从命令行验证本机样本。
const prefix = "/audio-data/v1/";
const supportedRules = new Set([1, 2, 3]);

function check(ok, message) {
  if (!ok) throw new Error(message);
}

async function get(origin, path) {
  const url = new URL(path, origin);
  if (globalThis.location) check(url.origin === location.origin, "Cross-origin request");
  const response = await fetch(url, { redirect: "error" });
  check(response.ok, "HTTP " + response.status);
  return response;
}

function checkEntry(entry, channel, scope) {
  const pair = entry.pair;
  check(pair.channel === channel && pair.platform === "windows", "Wrong source");
  check(entry.verification === "verified" && typeof entry.stale === "boolean" &&
    typeof entry.verifiedAt === "string" && Number.isFinite(Date.parse(entry.verifiedAt)),
    "Unverified pair");
  check(typeof pair.region === "string" && /^[A-Z0-9]+$/.test(pair.region) &&
    (channel === "pbe" ? pair.region === "PBE1" : !pair.region.startsWith("PBE")), "Wrong region");
  check(typeof pair.patch === "string" && /^\d+\.\d+$/.test(pair.patch), "Invalid patch");
  check(scope && same(entry.scope, scope), "Wrong scope");
  check(supportedRules.has(entry.rulesRevision), "Unsupported rules");
  const status = entry.coverage.status;
  check(["pending", "failed", "unavailable", "partial", "ready"].includes(status) &&
    (["partial", "ready"].includes(status) === Boolean(entry.snapshot)), "Bad analysis status");
  for (const side of [pair.game, pair.lcu]) {
    check(typeof side.id === "string" && /^[0-9A-F]{16}$/.test(side.id) &&
      Array.isArray(side.sources) && side.sources.length &&
      side.sources.every(url => typeof url === "string" && url.trim()), "Invalid manifest");
    check(typeof side.build === "string" && /^\d+\.\d+\.\d+$/.test(side.build) &&
      side.build.slice(0, side.build.lastIndexOf(".")) === pair.patch, "Build mismatch");
  }
  check(pair.game.id !== pair.lcu.id, "Duplicate manifest");
}

export async function readIndex(origin = location.origin) {
  const index = await (await get(origin, prefix + "index.json")).json();
  check(index.schemaVersion === 1 && Array.isArray(index.live) && Array.isArray(index.gaps) &&
    Number.isSafeInteger(index.revision) && index.revision >= 0, "Unsupported index");
  if (index.scope !== null) {
    const {language, aliases} = index.scope;
    check(typeof language === "string" && /^[a-z]{2}_[A-Z]{2}$/.test(language) &&
      Array.isArray(aliases) && aliases.every((alias, i) => typeof alias === "string" &&
        /^[a-z0-9_-]+$/.test(alias) && (i === 0 || aliases[i - 1] < alias)), "Invalid scope");
  }
  let previous;
  for (const entry of index.live) {
    checkEntry(entry, "live", index.scope);
    const [major, minor] = entry.pair.patch.split(".").map(Number);
    if (previous) {
      check(major > previous.major || (major === previous.major && minor > previous.minor),
        "Unordered or duplicate patch");
      check(entry.pair.region === previous.region, "Different live regions");
    }
    previous = {major, minor, region: entry.pair.region};
  }
  if (index.pbe !== null) checkEntry(index.pbe, "pbe", index.scope);
  return index;
}

export function select(index, key) {
  const entry = key === "pbe" ? index.pbe : key === "latest" ? index.live.at(-1)
    : index.live.find(e => e.pair.patch === key);
  check(entry, "Pair unavailable: " + key);
  return entry;
}

function same(a, b) {
  if (a === b) return true;
  if (!a || !b || typeof a !== "object" || typeof b !== "object") return false;
  return Array.isArray(a) === Array.isArray(b) && Object.keys(a).length === Object.keys(b).length &&
    Object.keys(a).every(k => Object.hasOwn(b, k) && same(a[k], b[k]));
}

export async function readSnapshot(entry, origin = location.origin) {
  const obj = entry.snapshot;
  check(obj && ["ready", "partial"].includes(entry.coverage.status),
    "Analysis: " + entry.coverage.status);
  check(obj.schemaVersion === 1 && supportedRules.has(obj.rulesRevision) &&
    obj.rulesRevision === entry.rulesRevision,
    "Unsupported snapshot");
  const language = entry.scope.language;
  check(/^[a-z]{2}_[A-Z]{2}$/.test(language) && /^[a-f0-9]{64}$/.test(obj.sha256), "Bad address");
  check(obj.url === prefix + "snapshots/" + obj.sha256 + "/" + language + ".json.gz", "Bad path");
  const response = await get(origin, obj.url);
  check(response.headers.get("content-type")?.split(";")[0] === "application/gzip" &&
    !response.headers.has("content-encoding"), "Expected raw gzip");
  const data = await response.arrayBuffer();
  check(data.byteLength === obj.bytes, "Length mismatch");
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", data));
  check(Array.from(digest, byte => byte.toString(16).padStart(2, "0")).join("") === obj.sha256,
    "Digest mismatch");
  const stream = new Blob([data]).stream().pipeThrough(new DecompressionStream("gzip"));
  const snapshot = await new Response(stream).json();
  check(snapshot.schemaVersion === 1 && snapshot.rulesRevision === entry.rulesRevision &&
    same(snapshot.pair, entry.pair) && same(snapshot.scope, entry.scope) &&
    same(snapshot.coverage, entry.coverage), "Index and snapshot disagree");
  return snapshot;
}

export async function readEndpoints(index, left = "latest", right = "pbe", origin = location.origin) {
  const endpoints = [select(index, left), select(index, right)];
  check(same(endpoints[0].scope, endpoints[1].scope) && same(endpoints[0].scope, index.scope),
    "Different scopes");
  check(endpoints[0].rulesRevision === endpoints[1].rulesRevision, "Different rules");
  return Promise.all(endpoints.map(e => readSnapshot(e, origin)));
}

if (import.meta.main && globalThis.process?.versions?.node) {
  const [, , origin = "http://127.0.0.1:8765", left = "latest", right = "pbe"] = process.argv;
  const index = await readIndex(origin);
  const data = await readEndpoints(index, left, right, origin);
  const result = data.map(({pair, coverage}, i) => {
    const {verifiedAt, stale} = select(index, [left, right][i]);
    return {pair, coverage, verifiedAt, stale};
  });
  console.log(JSON.stringify(result, null, 2));
}
