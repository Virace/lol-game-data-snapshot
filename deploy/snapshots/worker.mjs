// 只读入口。选版表继续走原有静态资源，不依赖历史存储。
const prefix = "/audio-data/v1/";
const objectPath = /^\/audio-data\/v1\/snapshots\/([a-f0-9]{64})\/[a-z]{2}_[A-Z]{2}\.json\.gz$/;

async function digest(data) {
  const bytes = new Uint8Array(await crypto.subtle.digest("SHA-256", data));
  return Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
}

function respond(request, data, hash, immutable) {
  const etag = '"' + hash + '"';
  const headers = new Headers({
    "Cache-Control": immutable ? "public, max-age=31536000, immutable" : "no-cache",
    "ETag": etag,
    "X-Content-Type-Options": "nosniff",
  });
  const tags = request.headers.get("If-None-Match") || "";
  if (tags.split(",").some(s => ["*", etag, "W/" + etag].includes(s.trim()))) {
    return new Response(null, {status: 304, headers});
  }
  headers.set("Content-Type", immutable ? "application/gzip" : "application/json; charset=utf-8");
  headers.set("Content-Length", String(data.byteLength));
  return new Response(request.method === "HEAD" ? null : data, {headers});
}

function unavailable() {
  return new Response(null, {status: 503, headers: {"Cache-Control": "no-store"}});
}

export default {
  async fetch(request, env) {
    if (!["GET", "HEAD"].includes(request.method)) {
      return new Response(null, {status: 405, headers: {Allow: "GET, HEAD"}});
    }
    const path = new URL(request.url).pathname;
    if (path === prefix + "versions.json") return env.ASSETS.fetch(request);
    const match = objectPath.exec(path);
    if (!match && path !== prefix + "index.json") return new Response(null, {status: 404});

    try {
      // 目录和旧会话可读取的对象清单来自同一次切换，暂存对象不对外开放。
      const active = await env.HISTORY.get("active");
      if (!active) return unavailable();
      const {index, grace} = await active.json();
      if (!match) {
        const data = new TextEncoder().encode(JSON.stringify(index) + "\n");
        return respond(request, data, await digest(data), false);
      }
      const current = index.live.find(entry => entry.snapshot.url === path);
      const old = grace[path];
      if (!current && !(old?.until > Date.now())) return new Response(null, {status: 404});
      const obj = await env.HISTORY.get(path.slice(1));
      if (!obj || obj.size !== (current?.snapshot.bytes ?? old.bytes)) return unavailable();
      const data = await obj.arrayBuffer();
      if (await digest(data) !== match[1]) return unavailable();
      return respond(request, data, match[1], true);
    } catch {
      return unavailable();
    }
  },
};
