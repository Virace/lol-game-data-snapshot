// 本机联调入口。只操作当前 Miniflare 实例的内存桶，不读取 Wrangler 账号配置。
import {execFile} from "node:child_process";
import {createHash} from "node:crypto";
import {readFile} from "node:fs/promises";
import {createRequire} from "node:module";
import {join, resolve} from "node:path";
import {createInterface} from "node:readline";
import {promisify} from "node:util";

const {Miniflare} = createRequire(import.meta.url)("miniflare");
const root = resolve(import.meta.dirname, "../..");
const hash = data => createHash("sha256").update(data).digest("hex");

export async function preview(assets, port = 0) {
  const contents = await readFile(new URL("./worker.mjs", import.meta.url), "utf8");
  return new Miniflare({
    host: "127.0.0.1", port, cf: false, enableDevRegistry: false, telemetry: {enabled: false},
    workers: [{config: {
      name: "history-preview",
      compatibilityDate: "2026-12-01",
      manifest: {mainModule: "worker.mjs", modules: {"worker.mjs": {type: "esm", contents}}},
      env: {HISTORY: {type: "r2", name: "history"}, ASSETS: {type: "assets"}},
      assets: {
        directory: resolve(assets), hasUserWorker: true, runWorkerFirst: true,
        htmlHandling: "none", notFoundHandling: "none",
      },
    }}],
  });
}

async function readCandidate(site) {
  // 用仓库的完整校验器确认来源与覆盖，再固定同一份目录和压缩字节。
  const {stdout} = await promisify(execFile)("uv", [
    "run", "--offline", "--locked", "python", "scripts/snapshot_candidate.py", "check", site,
  ], {cwd: root});
  const data = await readFile(join(site, "audio-data/v1/index.json"));
  if (hash(data) !== stdout.trim()) throw new Error("candidate changed after validation");
  return JSON.parse(data);
}

async function matches(bucket, key, snapshot) {
  const object = await bucket.get(key);
  return object && object.size === snapshot.bytes &&
    hash(new Uint8Array(await object.arrayBuffer())) === snapshot.sha256;
}

export async function activate(bucket, site) {
  site = resolve(site);
  const index = await readCandidate(site);
  const previous = await (await bucket.get("active"))?.json();
  for (const {snapshot} of index.live) {
    const key = snapshot.url.slice(1);
    // 复用已核验的内容地址。只在对象缺失或损坏时由候选恢复。
    if (await matches(bucket, key, snapshot)) continue;
    const data = await readFile(join(site, key));
    if (hash(data) !== snapshot.sha256) throw new Error("candidate object changed: " + key);
    await bucket.put(key, data, {sha256: snapshot.sha256});
    if (!await matches(bucket, key, snapshot)) {
      throw new Error("object verification failed: " + key);
    }
  }

  // 与本地 serve 的 900 秒过渡期一致。快速连续切换不能提前撤销仍有效的旧地址。
  const grace = {};
  if (previous) {
    const now = Date.now();
    index.revision = Math.max(index.revision, previous.index.revision + 1);
    for (const [url, row] of Object.entries(previous.grace)) {
      if (row.until > now) grace[url] = row;
    }
    for (const {snapshot} of previous.index.live) {
      grace[snapshot.url] = {bytes: snapshot.bytes, until: now + 900_000};
    }
    for (const {snapshot} of index.live) delete grace[snapshot.url];
  }
  // 本机仅从标准输入串行切换，所有对象回读成功后才替换单个入口。
  await bucket.put("active", JSON.stringify({index, grace}));
  console.log("revision", index.revision, index.live.map(e => e.pair.patch).join(", "));
}

if (import.meta.main) {
  const [, , site, assets, port = "8787"] = process.argv;
  if (!site || !assets) throw new Error("usage: node preview.mjs SITE VERSIONS_SITE [PORT]");
  const mf = await preview(assets, Number(port));
  try {
    const bucket = await mf.getR2Bucket("HISTORY");
    await activate(bucket, site);
    console.log((await mf.ready).origin, "输入候选站点目录切换，输入 exit 退出");
    const input = createInterface({input: process.stdin});
    for await (const line of input) {
      if (line.trim() === "exit") break;
      if (!line.trim()) continue;
      try {
        await activate(bucket, line.trim());
      } catch (error) {
        console.error(error.message);
      }
    }
  } finally {
    await mf.dispose();
  }
}
