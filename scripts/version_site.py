"""为独立静态 Worker 准备同一 state 修订的选版表。"""

from __future__ import annotations

import argparse
import json
import os
from hashlib import sha256
from http.client import HTTPSConnection
from pathlib import Path

from lol_game_data_snapshot.library import PREFIX, Library, read_index, read_versions, versions_for
from lol_game_data_snapshot.refresh import refresh
from lol_game_data_snapshot.snapshot import scope_for
from lol_game_data_snapshot.sources import ManifestStore
from lol_game_data_snapshot.storage import encode, write_atomic

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".tmp" / "versions-worker"
SITE = WORK / "site"
TABLE = PREFIX.lstrip("/") + "versions.json"
HOST = "lauw.oogoo.top"


def preview() -> dict | None:
    """只核验 PBE1 当前清单，失败不沿用上次预览，也不改正式服历史。"""
    library = Library(WORK / "preview")
    (result,) = refresh(
        library, ManifestStore(WORK / "cache"), scope_for("zh_CN"), current="pbe", pairs_only=True
    )
    if "gap" in result or "error" in result:
        print("PBE unavailable, publishing null:", result.get("gap", result.get("error")))
        return None
    return versions_for(library.read())["pbe"]


def prepare(state: Path, *, pbe: bool = False) -> bytes:
    index = read_index(state / "index.json")
    data = read_versions(state / "versions.json", index)
    if index["pbe"] is not None or any(e["pair"]["region"] != "NA1" for e in index["live"]):
        raise ValueError("expected NA1 live history without PBE")
    if pbe:
        data = encode({**versions_for(index), "pbe": preview()}) + b"\n"
    # 独立白名单，防止残留文件随静态站点公开。
    allowed = {SITE / TABLE, SITE / "_headers", *(SITE / TABLE).parents}
    for path in (SITE, *SITE.rglob("*")):
        if path.is_symlink() or path not in allowed:
            raise ValueError(f"unexpected Worker asset: {path}")
    write_atomic(SITE / "_headers", (ROOT / "deploy/versions/_headers").read_bytes())
    write_atomic(SITE / TABLE, data)
    return data


def request(method: str, etag: str | None = None) -> tuple[bytes, str]:
    headers = {"User-Agent": "lol-game-data-snapshot", "Cache-Control": "no-cache"}
    if etag:
        headers["If-None-Match"] = etag
    connection = HTTPSConnection(HOST, timeout=15)
    try:
        connection.request(method, "/" + TABLE, headers=headers)
        response = connection.getresponse()
        tag = response.getheader("ETag")
        if response.status != (304 if etag else 200):
            raise ValueError(f"{method} {TABLE}: HTTP {response.status}")
        if not tag or response.getheader("Cache-Control") != "no-cache":
            raise ValueError("invalid Worker cache headers")
        if not etag and response.headers.get_content_type() != "application/json":
            raise ValueError("expected JSON")
        return response.read(), tag
    finally:
        connection.close()


def check(data: bytes) -> None:
    payload, tag = request("GET")
    if payload != data:
        raise ValueError("the public version table differs from the prepared bytes")
    if request("HEAD") != (b"", tag) or request("GET", tag) != (b"", tag):
        raise ValueError("HEAD or conditional GET disagrees with GET")
    print(f"https://{HOST}/{TABLE}  GET 200, HEAD 200, conditional GET 304, ETag {tag}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="task", required=True)
    build = commands.add_parser("prepare", help="核验 state 两文件，生成静态站点")
    build.add_argument("state", type=Path)
    build.add_argument("--pbe", action="store_true", help="在线核验并合入当前预览")
    build.add_argument("--compare", action="store_true", help="将产物与公网内容逐字节比较")
    commands.add_parser("check", help="核对公网响应及本次产物")
    args = parser.parse_args()
    if args.task == "check":
        check((SITE / TABLE).read_bytes())
        return
    data = prepare(args.state, pbe=args.pbe)
    table = json.loads(data)
    print(f"{TABLE}  live={len(table['live'])} pbe={table['pbe']}  {len(data)} bytes")
    print(f"sha256={sha256(data).hexdigest()}")
    if args.compare:
        changed = request("GET")[0] != data
        print(f"changed={str(changed).lower()}")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                print(f"changed={str(changed).lower()}", file=output)


if __name__ == "__main__":
    main()
