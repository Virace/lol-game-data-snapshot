"""正式服的固定路径文本快照。物理容器只保存一次，引用保留多对多关系。"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from pathlib import Path

from .snapshot import canonical, descriptor, pack, scope_for, validate_snapshot
from .storage import encode, write_atomic, write_json

_SECTIONS = ("champions", "archives", "references", "containers", "issues")


def _lines(rows: Iterable[dict]) -> bytes:
    return b"".join(encode(row) + b"\n" for row in rows)


def _groups(snapshot: dict) -> dict[str, str]:
    # 分区按外层 WAD 的基础英雄归档，皮肤的实际归属仍在每条引用中。
    ids = {c["alias"].casefold(): str(c["id"]) for c in snapshot["champions"]}
    return {a["path"]: ids.get(a["alias"].casefold(), "unknown") for a in snapshot["archives"]}


def export_records(snapshot: dict, root: Path) -> None:
    validate_snapshot(snapshot)
    if snapshot["pair"]["channel"] != "live":
        raise ValueError("PBE has no historical data tree")
    if root.exists() and any(root.iterdir()):
        raise ValueError("export needs an empty directory to prevent mixing revisions")
    snapshot = canonical(snapshot)
    base = root / "audio" / snapshot["scope"]["language"]
    write_atomic(root / ".gitattributes", b"*.json text eol=lf\n*.jsonl text eol=lf\n")
    write_atomic(root / "catalog/champions.jsonl", _lines(snapshot["champions"]))
    write_atomic(base / "archives.jsonl", _lines(snapshot["archives"]))
    write_atomic(base / "issues.jsonl", _lines(snapshot["issues"]))
    groups = _groups(snapshot)
    refs = defaultdict(list)
    containers = defaultdict(list)
    media = defaultdict(list)
    for ref in snapshot["references"]:
        refs[groups[ref["archive"]]].append(ref)
    counts = Counter()
    for row in snapshot["containers"]:
        key = row["archive"], row["pathHash"]
        group = groups[row["archive"]]
        link = {"archive": key[0], "pathHash": key[1], "occurrence": counts[key]}
        counts[key] += 1
        containers[group].append({**link, **{k: v for k, v in row.items() if k != "media"}})
        media[group].extend({**link, **record} for record in row["media"])
    for group in sorted(set(groups.values())):
        folder = base / "champions" / group
        write_atomic(folder / "references.jsonl", _lines(refs[group]))
        write_atomic(folder / "containers.jsonl", _lines(containers[group]))
        write_atomic(folder / "media.jsonl", _lines(media[group]))
    write_json(root / "snapshot.json", {k: v for k, v in snapshot.items() if k not in _SECTIONS})


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def pack_records(root: Path) -> tuple[bytes, dict]:
    """还原文本分区，由 pack 统一校验和排序，保留发布时的规则号。"""
    snapshot = json.loads((root / "snapshot.json").read_bytes())
    if snapshot["pair"]["channel"] != "live":
        raise ValueError("expected a live snapshot")
    language = scope_for(snapshot["scope"]["language"])["language"]
    base = root / "audio" / language
    snapshot.update(
        champions=_rows(root / "catalog/champions.jsonl"),
        archives=_rows(base / "archives.jsonl"),
        issues=_rows(base / "issues.jsonl"),
        references=[],
        containers=[],
    )
    groups = _groups(snapshot)
    for group in sorted(set(groups.values())):
        if group != "unknown" and not group.isdecimal():
            raise ValueError("invalid champion partition")
        folder = base / "champions" / group
        snapshot["references"].extend(_rows(folder / "references.jsonl"))
        records = {}
        for container in _rows(folder / "containers.jsonl"):
            key = container["archive"], container["pathHash"], container.pop("occurrence")
            if key in records or groups[key[0]] != group:
                raise ValueError("duplicate or misplaced container")
            container["media"] = []
            records[key] = container
            snapshot["containers"].append(container)
        for row in _rows(folder / "media.jsonl"):
            key = row.pop("archive"), row.pop("pathHash"), row.pop("occurrence")
            if key not in records:
                raise ValueError("WEM lacks a matching container")
            records[key]["media"].append(row)
    data = pack(snapshot)
    return data, descriptor(data, language, snapshot["rulesRevision"])
