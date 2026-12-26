"""离线构建只含指定正式服快照的站点，选版表由独立的静态资源提供。"""

from __future__ import annotations

import argparse
import json
from hashlib import sha256
from pathlib import Path

from lol_game_data_snapshot.library import PREFIX, Library, validate_index
from lol_game_data_snapshot.snapshot import unpack
from lol_game_data_snapshot.storage import encode, write_atomic

INDEX = PREFIX.lstrip("/") + "index.json"


def validate_candidate(index: dict) -> None:
    validate_index(index)
    if not index["live"] or index["pbe"] is not None:
        raise ValueError("expected a nonempty live selection without PBE")
    if len({entry["rulesRevision"] for entry in index["live"]}) != 1:
        raise ValueError("cannot compare snapshots from different rules")
    for entry in index["live"]:
        if entry["stale"] or "snapshot" not in entry:
            raise ValueError(f"no current snapshot for {entry['pair']['patch']}")


def check(site: Path) -> str:
    """只校验目录列出的对象，返回同一次读取的目录摘要供切换前复核。"""
    raw = (site / INDEX).read_bytes()
    index = json.loads(raw.decode("utf-8"))
    validate_candidate(index)
    for entry in index["live"]:
        unpack((site / entry["snapshot"]["url"].lstrip("/")).read_bytes(), entry)
    return sha256(raw).hexdigest()


def build(source: Library, site: Path, patches: list[str]) -> str:
    index = source.read()
    # 保留来源目录的顺序和 dataRevision，不能因文件缺失而静默缩小请求范围。
    wanted = set(patches)
    live = [entry for entry in index["live"] if entry["pair"]["patch"] in wanted]
    if len(live) != len(patches):
        raise ValueError("expected distinct live patches")
    candidate = {**index, "live": live, "pbe": None, "gaps": []}
    validate_candidate(candidate)

    # 每次使用新目录。写完并回读全部对象后才让 index.json 可见。
    site.mkdir(parents=True, exist_ok=False)
    for entry in live:
        path = site / entry["snapshot"]["url"].lstrip("/")
        write_atomic(path, source.object_path(entry).read_bytes())
        unpack(path.read_bytes(), entry)
    raw = encode(candidate) + b"\n"
    write_atomic(site / INDEX, raw)
    return sha256(raw).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("build", help="从指定库构建新的候选站点")
    prepare.add_argument("root", type=Path, help="包含 site/ 的源库")
    prepare.add_argument("site", type=Path, help="尚不存在的候选站点根目录")
    prepare.add_argument("patches", nargs="+", help="需要的正式服补丁号")
    verify = commands.add_parser("check", help="核对候选目录及每一份快照")
    verify.add_argument("site", type=Path)
    args = parser.parse_args()
    if args.command == "build":
        print(build(Library(args.root), args.site, args.patches))
    else:
        print(check(args.site))


if __name__ == "__main__":
    main()
