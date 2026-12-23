"""离线比较两份独立语音快照，时间线只消费相邻的正式服快照。"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from .pairs import normalize_patch, version_key
from .storage import SCHEMA_VERSION, encode


def _difference(before: Iterable[dict], after: Iterable[dict]) -> dict:
    """取消两端完全相同的记录，保留重复次数，不受遍历顺序影响。"""
    if before == after:
        return {}
    old = Counter(map(encode, before))
    new = Counter(map(encode, after))
    if old == new:
        return {}
    return {
        "before": [json.loads(row) for row in sorted((old - new).elements())],
        "after": [json.loads(row) for row in sorted((new - old).elements())],
    }


def _catalog(snapshot: dict) -> Iterable[dict]:
    for champion in snapshot["champions"]:
        yield {key: value for key, value in champion.items() if key != "skins"}
        for skin in champion["skins"]:
            yield {
                "championId": champion["id"],
                **{k: v for k, v in skin.items() if k != "chromas"},
            }
            for chroma in skin.get("chromas", ()):
                yield {"championId": champion["id"], "skinId": skin["id"], **chroma}


def _directory(snapshot: dict) -> Iterable[dict]:
    keys = ("pathHash", "length", "storedLength", "type", "subchunks", "duplicate", "checksum")
    for archive in snapshot["archives"]:
        if not archive["entries"]:
            yield {"archive": archive["path"], "empty": True}
        for entry in archive["entries"]:
            yield {"archive": archive["path"], **{key: entry[key] for key in keys}}


@dataclass
class _Group:
    paths: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    bindings: list[dict] = field(default_factory=list)
    fragments: list[dict] = field(default_factory=list)
    sources: dict[tuple[str, str], dict] = field(default_factory=dict)
    units: set[tuple[str, str]] = field(default_factory=set)
    incomplete: bool = False

    def add_reference(self, ref: dict) -> None:
        fields = ("archive", "bin", "declared", "path", "pathHash", "category")
        self.paths.append({k: ref.get(k) for k in fields})
        # 同一个单元可以同时声明 BNK 和 WPK。单元摘要含路径，只用于端内去重。
        unit = (ref["bin"], ref.get("unitSha256") or ref.get("eventsSha256"))
        if ref.get("eventsSha256"):
            self.bindings.append(
                {k: ref.get(k) for k in ("bin", "declared", "category", "eventsSha256")}
            )
        if ref.get("eventsSha256") and unit not in self.units:
            self.units.add(unit)
            self.events.append({k: ref.get(k) for k in ("eventsSha256", "eventCount")})

    def add_container(self, container: dict, role: str) -> None:
        # 同一皮肤的多个 BIN 引用可能指到同一容器，原件次数按物理媒体记录计。
        source = (container["archive"], container["pathHash"])
        if source in self.sources:
            return
        self.sources[source] = container
        if role == "events":
            self.events.append({"bankSha256": container["sha256"]})
            self.bindings.append({"pathHash": source[1], "bankSha256": container["sha256"]})
        # HIRC 解析失败不影响已经从 DIDX 中独立核实的原件。
        media_issues = set(container.get("issues", ())) - {"invalid-hirc"}
        if container["kind"] not in {"bnk", "wpk"} or media_issues:
            self.incomplete = True
        for record in container["media"]:
            if record["state"] != "complete" or not record.get("sha256"):
                self.fragments.append(record)
                if record["state"] != "preload":
                    self.incomplete = True

    def count_media(self) -> Counter:
        # 只为正在比较的归属计数，避免共享同一语音的每个皮肤常驻一份媒体表。
        return Counter(
            (row["id"], row["sha256"], row["length"])
            for container in self.sources.values()
            for row in container["media"]
            if row["state"] == "complete" and row.get("sha256")
        )


def _group(snapshot: dict) -> tuple[dict, list[dict]]:
    containers = defaultdict(list)
    for container in snapshot["containers"]:
        containers[container["archive"], container["pathHash"]].append(container)
    groups = defaultdict(_Group)
    unresolved = []
    bound = set()
    for ref in snapshot["references"]:
        owner = (ref["championId"], ref["skinId"], ref["role"])
        if None in owner or ref["language"] != snapshot["scope"]["language"]:
            unresolved.append({"reason": "unknown-owner", "reference": ref})
            continue
        if ref["role"] not in {"audio", "events"}:
            unresolved.append({"reason": "unknown-role", "reference": ref})
            continue
        group = groups[owner]
        group.add_reference(ref)
        source = (ref["archive"], ref["pathHash"])
        matches = containers.get(source, ())
        if ref["pathHash"] is None or len(matches) != 1:
            group.incomplete = True
            unresolved.append({"reason": "unresolved-container", "reference": ref})
            continue
        bound.add(source)
        group.add_container(matches[0], ref["role"])

    for source in containers.keys() - bound:
        for item in containers[source]:
            unresolved.append(
                {
                    "reason": "unassigned",
                    **{key: item[key] for key in ("archive", "pathHash", "sha256")},
                }
            )
    return groups, sorted(unresolved, key=encode)


def _media_rows(records: Counter) -> list[dict]:
    return [
        {"id": media_id, "sha256": digest, "length": size, "count": count}
        for (media_id, digest, size), count in sorted(records.items())
    ]


def _index_media(records: Counter) -> tuple[Counter, Counter]:
    ids = Counter()
    originals = Counter()
    for (media_id, digest, size), count in records.items():
        ids[media_id] += count
        originals[digest, size] += count
    return ids, originals


def _media(before: _Group, after: _Group, *, details: bool) -> dict:
    left, right = before.count_media(), after.count_media()
    old, new = left - right, right - left
    observed = {"before": _media_rows(old), "after": _media_rows(new)} if details else {}
    if (
        before.incomplete
        or after.incomplete
        or (before.fragments and not left)
        or (after.fragments and not right)
    ):
        return {"status": "unknown", **observed}
    if not old and not new:
        return {"status": "unchanged"}

    # 内容和编号是两个独立维度。两个 ID 对调时，原件增删为零，两种关联都改变。
    old_ids, old_content = _index_media(old)
    new_ids, new_content = _index_media(new)
    return {
        "status": "changed",
        **observed,
        "added": (new_content - old_content).total(),
        "removed": (old_content - new_content).total(),
        "sameIdChanged": [
            {"id": key, "count": count} for key, count in sorted((old_ids & new_ids).items())
        ],
        "renumbered": [
            {"sha256": digest, "length": size, "count": count}
            for (digest, size), count in sorted((old_content & new_content).items())
        ],
    }


def _scope(snapshot: dict) -> tuple:
    scope = snapshot["scope"]
    return (
        snapshot["rulesRevision"],
        snapshot["pair"]["platform"],
        scope["language"],
        frozenset(alias.casefold() for alias in scope["aliases"]),
    )


def _inventory(snapshot: dict) -> tuple[Counter, set[str]]:
    originals = Counter()
    ids = set()
    for container in snapshot["containers"]:
        for row in container["media"]:
            if row["state"] == "complete" and row.get("sha256"):
                originals[row["sha256"], row["length"]] += 1
                ids.add(row["id"])
    return originals, ids


def _originals(left: dict, right: dict, uncertain: bool) -> dict:
    """物理容器只计一次。证据不足时保留实际交集，不把未采集算成原件移除。"""
    old, old_ids = _inventory(left)
    new, new_ids = _inventory(right)
    common = old & new
    status = "partial" if uncertain else "complete"
    if not old or not new:
        status = "unknown"

    def difference(a: Counter, b: Counter) -> dict | None:
        if status != "complete":
            return None
        return {"records": a.total() - common.total(), "unique": len(a.keys() - b.keys())}

    return {
        "status": status,
        "left": {"records": old.total(), "unique": len(old), "uniqueIds": len(old_ids)},
        "right": {"records": new.total(), "unique": len(new), "uniqueIds": len(new_ids)},
        "shared": {
            "records": common.total(),
            "unique": len(common),
            "uniqueIds": len(old_ids & new_ids),
        },
        "added": difference(new, old),
        "removed": difference(old, new),
    }


def _reference_changes(before: _Group, after: _Group) -> dict:
    changes = {}
    for field_name in ("paths", "events", "fragments"):
        delta = _difference(getattr(before, field_name), getattr(after, field_name))
        if delta:
            changes[field_name] = delta
    # 路径集合、事件集合不变时，仍可能只是两条引用交换了关联。
    if "paths" not in changes and "events" not in changes:
        bindings = _difference(before.bindings, after.bindings)
        if bindings:
            changes["bindings"] = bindings
    return changes


def compare_snapshots(left: dict, right: dict, *, summary_only: bool = False) -> dict:
    """按已确认的英雄、皮肤、角色比较同范围的快照，只返回变化或未决的分组。

    originals 统计容器实存的完整原件，byOwner 按每个归属内的媒体记录次数计数。
    资料、路径、事件、预加载片段和目录的变化不计入完整原件增删。
    """
    if (
        left["schemaVersion"] != SCHEMA_VERSION
        or right["schemaVersion"] != SCHEMA_VERSION
        or _scope(left) != _scope(right)
    ):
        raise ValueError("incompatible snapshot format, rules, platform, language or selection")

    old, left_unknown = _group(left)
    new, right_unknown = _group(right)
    left_partial = left["coverage"]["status"] != "ready" or bool(left_unknown or left["issues"])
    right_partial = right["coverage"]["status"] != "ready" or bool(right_unknown or right["issues"])
    by_owner = dict.fromkeys(("added", "removed", "sameIdChanged", "renumbered", "unknown"), 0)
    groups = []
    catalog = _difference(_catalog(left), _catalog(right))
    comparable = all(s["coverage"]["status"] in {"ready", "partial"} for s in (left, right))
    archives = _difference(_directory(left), _directory(right)) if comparable else {}
    changed = bool(catalog or archives) and not (left_partial or right_partial)
    for key in sorted(old.keys() | new.keys()):
        missing = (
            not comparable
            or (key not in old and left_partial)
            or (key not in new and right_partial)
        )
        before, after = old.get(key, _Group()), new.get(key, _Group())
        media = (
            {"status": "unknown"} if missing else _media(before, after, details=not summary_only)
        )
        extra = {} if missing else _reference_changes(before, after)
        if media["status"] == "unchanged" and not extra:
            continue
        known = media["status"] != "unknown"
        changed |= known
        by_owner["unknown"] += int(media["status"] == "unknown")
        for name in ("added", "removed"):
            by_owner[name] += media.get(name, 0)
        for name in ("sameIdChanged", "renumbered"):
            by_owner[name] += sum(row["count"] for row in media.get(name, ()))
        if summary_only:
            continue
        groups.append(
            {
                "championId": key[0],
                "skinId": key[1],
                "role": key[2],
                "status": "changed" if known else "unknown",
                "media": media,
                **extra,
            }
        )

    uncertain = left_partial or right_partial or bool(by_owner["unknown"])
    result = {
        "left": left["pair"],
        "right": right["pair"],
        "status": "changed" if changed else "unknown" if uncertain else "unchanged",
        "summary": {"originals": _originals(left, right, uncertain), "byOwner": by_owner},
    }
    if summary_only:
        return result
    return {
        **result,
        "rulesRevision": left["rulesRevision"],
        "scope": left["scope"],
        "coverage": {"left": left["coverage"], "right": right["coverage"]},
        "groups": groups,
        "catalog": catalog,
        "archives": archives,
        "unresolved": {"left": left_unknown, "right": right_unknown},
        "issues": {"left": left["issues"], "right": right["issues"]},
    }


def timeline(
    snapshots: Iterable[dict], *, gaps: Iterable[str] = (), summary_only: bool = False
) -> list[dict]:
    """按传入的递增采样顺序生成相邻区间。gaps 仅列明已知缺口。"""
    known_gaps = sorted({normalize_patch(patch) for patch in gaps}, key=version_key)
    previous = None
    intervals = []
    for snapshot in snapshots:
        pair = snapshot["pair"]
        if pair["channel"] != "live":
            raise ValueError("timeline accepts only live snapshots")
        if previous is not None:
            start = version_key(previous["pair"]["patch"])
            end = version_key(pair["patch"])
            if previous["pair"]["region"] != pair["region"] or start >= end:
                raise ValueError("timeline requires increasing patches in one region")
            interval = compare_snapshots(previous, snapshot, summary_only=summary_only)
            interval["gaps"] = [patch for patch in known_gaps if start < version_key(patch) < end]
            intervals.append(interval)
        previous = snapshot
    return intervals
