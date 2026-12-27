"""在同一份语音快照中为 BIN 空事件列表查找可追溯的直接声明。"""

from __future__ import annotations

from collections import defaultdict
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


def _evidence(source: dict, witness: dict | None = None) -> dict:
    result = {
        "status": "parent" if witness else "same-bin",
        "sourceSkinId": source["skinId"],
        "sourceBin": source["bin"],
        "sourceUnitSha256": source["unitSha256"],
        "eventCount": source["eventCount"],
        "eventsSha256": source["eventsSha256"],
    }
    if witness:
        result["witnessSkinId"] = witness["skinId"]
    return result


class EventSources:
    """只为选中的空列表建索引。来源和异议取自整份快照，不受查询筛选影响。"""

    def __init__(self, snapshot: dict, selected: dict):
        self.parents = {}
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

        for refs in units.values():
            keys = {_bank(r) for r in refs if r["role"] == "events"} & wanted
            if not keys:
                continue
            signatures = {(r.get("eventCount"), r["eventsSha256"]) for r in refs}
            if signatures == {(0, _EMPTY_EVENTS)}:
                continue
            # 同一物理库可能服务于不同的事件列表。即使另一组路径不同，异议也要保留。
            for key in keys:
                self.signatures[key].update(signatures)
            if len(keys) != 1 or len(signatures) != 1:
                continue
            (key,) = keys
            count = refs[0].get("eventCount")
            if type(count) is not int or count <= 0 or refs[0]["eventsSha256"] == _EMPTY_EVENTS:
                continue
            paths = _paths(refs)
            if paths:
                self.sources[key, paths].append(refs[0])

        # 当多份声明相同，选择稳定的佐证，不能按出现次数投票。
        for rows in self.sources.values():
            rows.sort(key=lambda r: (r["skinId"], r["bin"], r["unitSha256"]))

    def resolve(self, refs: list[dict], bank_count: int | None) -> dict:
        """只解释原始空列表，推断结果不会成为下一次查询的来源。"""
        paths = _paths(refs)
        if not paths or any(r["eventsSha256"] != _EMPTY_EVENTS for r in refs):
            return {"status": "unresolved"}
        event = next(r for r in refs if r["role"] == "events")
        key = _bank(event)
        if len(self.signatures[key]) > 1:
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
                return _evidence(source)
        parent = self.parents.get((event["championId"], skin))
        matches = [s for s in sources if s["skinId"] == parent and s["bin"] != path]
        if len(matches) != 1:
            return {"status": "no-parent"}
        (source,) = matches
        # 母皮肤与炫彩确有同库同事件数、列表却不同的反例，还需不同身份的独立 BIN。
        for witness in sources:
            if witness["skinId"] in (skin, parent) or witness["bin"] in (path, source["bin"]):
                continue
            return _evidence(source, witness)
        return {"status": "no-witness"}


def event_attribution(owner: dict) -> str:
    """每个空单元都有证据才能解释整个身份。明确缺库优先于局部推断。"""
    direct = owner["eventDeclarationsComplete"]
    if direct is not None:
        return "direct" if direct else "missing-bank"
    pending = [u for u in owner["units"] if u["eventStatus"] != "complete"]
    proved = sum(
        u.get("eventInheritance", {}).get("status") in ("same-bin", "parent") for u in pending
    )
    if not proved:
        return "unknown"
    return "inferred" if proved == len(pending) else "partial"
