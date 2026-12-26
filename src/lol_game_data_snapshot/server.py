"""面向本机联调的只读服务器，只暴露目录和已确认的对象。"""

from __future__ import annotations

from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from time import time
from urllib.parse import urlsplit

from .library import PREFIX, Library, entries, read_index, read_versions
from .storage import encode


def _published(library: Library, index: dict, path: str) -> dict | None:
    if not path.startswith(PREFIX + "snapshots/"):
        return None
    for item in entries(index):
        if item.get("snapshot", {}).get("url") == path:
            return item
    # 已读取旧目录的会话有一段时间取回原对象，旧目录本身不提供浏览入口。
    if library.previous.is_file() and time() - library.previous.stat().st_mtime < 900:
        previous = read_index(library.previous)
        for item in entries(previous):
            if item.get("snapshot", {}).get("url") == path:
                return item
    return None


def open_server(library: Library, port: int) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def do_HEAD(self) -> None:
            self._respond(body=False)

        def do_GET(self) -> None:
            self._respond(body=True)

        def _respond(self, *, body: bool) -> None:
            path = urlsplit(self.path).path
            try:
                index = library.read()
                if index["revision"] and path in (PREFIX + "index.json", PREFIX + "versions.json"):
                    payload = (
                        read_versions(library.versions_path, index)
                        if path == PREFIX + "versions.json"
                        else encode(index) + b"\n"
                    )
                    mime = "application/json; charset=utf-8"
                    policy = "no-cache"
                else:
                    item = _published(library, index, path)
                    if item is None:
                        self.send_error(404)
                        return
                    payload = library.object_path(item).read_bytes()
                    obj = item["snapshot"]
                    if len(payload) != obj["bytes"] or sha256(payload).hexdigest() != obj["sha256"]:
                        raise ValueError("damaged snapshot")
                    mime = "application/gzip"
                    policy = "public, max-age=31536000, immutable"
            except (ValueError, OSError, LookupError, TypeError, AttributeError):
                self.send_error(503, "Object unavailable")
                return
            etag = f'"{sha256(payload).hexdigest()}"'
            fresh = self.headers.get("If-None-Match") == etag
            self.send_response(304 if fresh else 200)
            self.send_header("Cache-Control", policy)
            self.send_header("ETag", etag)
            if not fresh:
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            if body and not fresh:
                self.wfile.write(payload)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)
