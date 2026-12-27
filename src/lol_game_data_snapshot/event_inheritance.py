"""在同一份语音快照中为 BIN 空事件列表查找可追溯的直接声明。"""

from __future__ import annotations

from collections import Counter, defaultdict
from hashlib import sha256

_EMPTY_EVENTS = sha256(b"[]").hexdigest()


def _bank(ref: dict) -> tuple:
    return ref["championId"], ref["archive"], ref["pathHash"]


def _paths(refs: list[dict]) -> tuple | None:
    # unitSha256 含事件列表，空列表与来源的摘要必然不同。单独比较完整路径组合。
    if {r["role"] for r in refs} != {"audio", "events"}:
        return None
    if any(r.get("match") not in ("local", "en_US") or not r["pathHash"] for r in refs):
        return None
    if len({r["pathHash"] for r in refs if r["role"] == "events"}) != 1:
        return None
    return tuple(sorted((r["category"], r["role"], r["declared"], r["pathHash"]) for r in refs))


def _signature(ref: dict) -> tuple:
    return ref.get("eventCount"), ref["eventsSha256"]


def _evidence(status: str, source: dict, witness: dict | None = None) -> dict:
    result = {
        "status": status,
        "sourceSkinId": source["skinId"],
        "sourceBin": source["bin"],
        "sourceUnitSha256": source["unitSha256"],
        "eventCount": source["eventCount"],
        "eventsSha256": source["eventsSha256"],
    }
    if witness:
        result["witnessSkinId"] = witness["skinId"]
    return result


def _positive(refs: list[dict]) -> bool:
    count, digest = _signature(refs[0])
    return (
        type(count) is int
        and count > 0
        and digest != _EMPTY_EVENTS
        and all(_signature(r) == (count, digest) for r in refs)
    )


def _separate_declaration(
    other: dict, paths: tuple, base: dict, base_paths: tuple, siblings: list, banks: set
) -> bool:
    """异议必须有可区分的声明环境。只换音频路径或漏掉一个引用不能消除冲突。"""
    different_count = other["eventCount"] != base["eventCount"]
    if other["category"].casefold() != base["category"].casefold():
        # 另一类别可能复用整套 VO 路径，连事件数量也不同时才能分开。
        return different_count and [p[1:] for p in paths] == [p[1:] for p in base_paths]
    if paths != base_paths:
        return False
    for refs in siblings:
        first = refs[0]
        if first["bin"] != other["bin"] or first["unitSha256"] == other["unitSha256"]:
            continue
        if not _positive(refs):
            continue
        companion = _paths(refs)
        if not companion:
            continue
        # 同一 BIN 并列保留基础声明和另一份数量不同的声明。
        if different_count and companion == base_paths and _signature(first) == _signature(base):
            return True
        # 另一份声明只出现在还带独立语音库的 BIN 中。
        event = next(r for r in refs if r["role"] == "events")
        if (
            event["category"].casefold() != base["category"].casefold()
            and event["pathHash"] != base["pathHash"]
            and (event["archive"], event["pathHash"]) in banks
        ):
            return True
    return False


def _base_contexts(snapshot: dict, units: dict, contested: dict, parents: dict) -> dict:
    """只处理确有分歧的库。基础皮肤和目标都必须只有一个语音单元。"""
    if not contested:
        return {}
    bases, quests = {}, set()
    for hero in snapshot["champions"]:
        ids = [s["id"] for s in hero["skins"] if s.get("isBase") is True]
        if len(ids) == 1:
            bases[hero["id"]] = ids[0]
        quests.update((hero["id"], s["id"]) for s in hero["skins"] if "questParentId" in s)
    # 筛选时主查询只读取目标的媒体。这里还要核对其他身份的附加事件库。
    positions = Counter((b["archive"], b["pathHash"]) for b in snapshot["containers"])
    banks = {
        (b["archive"], b["pathHash"])
        for b in snapshot["containers"]
        if positions[b["archive"], b["pathHash"]] == 1
        and b["kind"] == "bnk"
        and not b.get("issues")
        and type(b.get("eventCount")) is int
        and b["eventCount"] > 0
    }
    archives = {(hero, wad) for hero, wad, _ in contested}
    by_owner = defaultdict(list)
    for (hero, skin, wad, _, _), refs in units.items():
        if (hero, wad) in archives:
            by_owner[hero, wad, skin].append(refs)

    results = {}
    for key, group in contested.items():
        hero, wad, _ = key
        candidates = by_owner.get((hero, wad, bases.get(hero)), ())
        if len(candidates) != 1 or not _positive(candidates[0]):
            continue
        (refs,) = candidates
        paths = _paths(refs)
        if not paths:
            continue
        base = next(r for r in refs if r["role"] == "events")
        if _bank(base) != key:
            continue
        dissent = set()
        targets = []
        for rows in group:
            row = rows[0]
            skin = row["skinId"]
            owner = by_owner[hero, wad, skin]
            if all(_signature(r) == (0, _EMPTY_EVENTS) for r in rows):
                if (
                    len(owner) == 1
                    and row["bin"] != base["bin"]
                    and (hero, skin) not in quests
                    and _paths(rows) == paths
                ):
                    targets.append(row)
                continue
            if not _positive(rows) or not (other_paths := _paths(rows)):
                break
            if _signature(row) == _signature(base):
                continue
            if row["bin"] == base["bin"] or not _separate_declaration(
                row, other_paths, base, paths, owner, banks
            ):
                break
            dissent.add(skin)
        else:
            # 母皮肤本身持有异议时，不能跳过它把基础声明分配给炫彩。
            for target in targets:
                skin = target["skinId"]
                if dissent and parents.get((hero, skin)) not in dissent:
                    results[key, skin] = base
    return results


class EventSources:
    """只为选中的空列表建索引。来源和异议取自整份快照，不受查询筛选影响。"""

    def __init__(self, snapshot: dict, selected: dict):
        self.parents = {}
        self.base_contexts = {}
        self.signatures = defaultdict(set)
        self.sources = defaultdict(list)
        wanted = {
            _bank(r)
            for owner in selected.values()
            for r in owner
            if r["role"] == "events" and r.get("eventCount") == 0 and r["pathHash"]
        }
        if not wanted:
            return

        self.parents = {
            (hero["id"], chroma["id"]): skin["id"]
            for hero in snapshot["champions"]
            for skin in hero["skins"]
            for chroma in skin.get("chromas", ())
            if (hero["id"], chroma["id"]) in selected
        }
        archives = {(hero, wad) for hero, wad, _ in wanted}
        units = defaultdict(list)
        for r in snapshot["references"]:
            if r["skinId"] is None or (r["championId"], r["archive"]) not in archives:
                continue
            if r["language"] == snapshot["scope"]["language"]:
                unit = r["championId"], r["skinId"], r["archive"], r["bin"], r["unitSha256"]
                units[unit].append(r)

        groups = defaultdict(list)
        for refs in units.values():
            keys = {_bank(r) for r in refs if r["role"] == "events"} & wanted
            if not keys:
                continue
            for key in keys:
                groups[key].append(refs)
            signatures = {_signature(r) for r in refs}
            if signatures == {(0, _EMPTY_EVENTS)}:
                continue
            # 同一物理库可能服务于不同的事件列表。即使另一组路径不同，异议也要保留。
            for key in keys:
                self.signatures[key].update(signatures)
            if len(keys) != 1 or len(signatures) != 1:
                continue
            (key,) = keys
            count, digest = _signature(refs[0])
            if type(count) is not int or count <= 0 or digest == _EMPTY_EVENTS:
                continue
            paths = _paths(refs)
            if paths:
                self.sources[key, paths].append(refs[0])

        # 当多份声明相同，选择稳定的佐证，不能按出现次数投票。
        for rows in self.sources.values():
            rows.sort(key=lambda r: (r["skinId"], r["bin"], r["unitSha256"]))
        contested = {key: rows for key, rows in groups.items() if len(self.signatures[key]) > 1}
        self.base_contexts = _base_contexts(snapshot, units, contested, self.parents)

    def resolve(self, refs: list[dict], bank_count: int | None) -> dict:
        """只解释原始空列表，推断结果不会成为下一次查询的来源。"""
        paths = _paths(refs)
        if not paths or any(r["eventsSha256"] != _EMPTY_EVENTS for r in refs):
            return {"status": "unresolved"}
        event = next(r for r in refs if r["role"] == "events")
        key = _bank(event)
        if len(self.signatures[key]) > 1:
            base = self.base_contexts.get((key, event["skinId"]))
            if base and type(bank_count) is int and base["eventCount"] == bank_count:
                return _evidence("base-context", base)
            return {"status": "conflict"}
        sources = self.sources.get((key, paths))
        if not sources:
            return {"status": "no-source"}
        if type(bank_count) is not int or bank_count <= 0:
            return {"status": "unresolved"}
        if sources[0]["eventCount"] != bank_count:
            return {"status": "count-mismatch"}

        skin, path = event["skinId"], event["bin"]
        for source in sources:
            if source["skinId"] == skin and source["bin"] == path:
                return _evidence("same-bin", source)
        parent = self.parents.get((event["championId"], skin))
        matches = [s for s in sources if s["skinId"] == parent and s["bin"] != path]
        if len(matches) != 1:
            return {"status": "no-parent"}
        (source,) = matches
        # 母皮肤与炫彩确有同库同事件数、列表却不同的反例，还需不同身份的独立 BIN。
        for witness in sources:
            if witness["skinId"] in (skin, parent) or witness["bin"] in (path, source["bin"]):
                continue
            return _evidence("parent", source, witness)
        return {"status": "no-witness"}


def event_attribution(owner: dict) -> str:
    """每个空单元都有证据才能解释整个身份。明确缺库优先于局部推断。"""
    direct = owner["eventDeclarationsComplete"]
    if direct is not None:
        return "direct" if direct else "missing-bank"
    pending = [u for u in owner["units"] if u["eventStatus"] != "complete"]
    proved = sum(
        u.get("eventInheritance", {}).get("status") in ("same-bin", "parent", "base-context")
        for u in pending
    )
    if not proved:
        return "unknown"
    return "inferred" if proved == len(pending) else "partial"
