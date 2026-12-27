"""从已核验的快照读取身份级语音证据，不改变采集覆盖或比较结果。"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from .event_inheritance import EventSources, event_attribution


@dataclass(frozen=True)
class _Bank:
    kind: str
    complete_media: int | None
    event_count: int | None


def _index_banks(containers: list[dict], positions: set | None) -> dict:
    # 共享容器只遍历一次媒体表。重复位置不能按最后一条覆盖。
    banks = {}
    for item in containers:
        key = item["archive"], item["pathHash"]
        if positions is not None and key not in positions:
            continue
        # 解析器可仅凭文件头给出 kind。容器结构无效时不能用它确认事件库。
        kind = item["kind"]
        issues = set(item.get("issues", ()))
        if key in banks or kind not in ("bnk", "wpk") or f"invalid-{kind}" in issues:
            banks[key] = None
            continue
        count = sum(row["state"] == "complete" and bool(row["sha256"]) for row in item["media"])
        # HIRC 失败不抹掉已读的原件。只有片段或读取失败时，不能断言音频库为空。
        unreadable = issues - {"invalid-hirc"}
        if not count and (item["media"] or unreadable):
            count = None
        banks[key] = _Bank(kind, count, None if issues else item.get("eventCount"))
    return banks


def _location(ref: dict) -> tuple[str, str] | None:
    if ref.get("match") in ("local", "en_US") and ref["pathHash"]:
        return ref["archive"], ref["pathHash"]
    return None


def _media(refs: list[dict], banks: dict) -> dict:
    # 单元之间也可能共用 WPK。按位置计一次，容器内部同号的记录仍分别计数。
    positions = {_location(r) for r in refs if r["role"] == "audio"}
    total = 0
    uncertain = not positions or any(r["role"] == "other" for r in refs)
    for key in positions:
        bank = banks.get(key)
        if bank is None or bank.complete_media is None:
            uncertain = True
        else:
            total += bank.complete_media
    return {
        "completeMedia": total,
        "hasCompleteMedia": None if not total and uncertain else bool(total),
    }


def _unit(refs: list[dict], banks: dict, sources: EventSources | None) -> dict:
    first = refs[0]
    audio = sum(r["role"] == "audio" for r in refs)
    events = [r for r in refs if r["role"] == "events"]
    signatures = {(r.get("eventCount"), r["eventsSha256"]) for r in refs}
    count = first.get("eventCount") if len(signatures) == 1 else None
    # BIN 的事件列表和事件库路径是不同的声明。共享库的 HIRC 数量也不等于
    # 本皮肤的声明数，不能用它补全空列表，或把计数不等直接判作缺失。
    if not audio or audio + len(events) != len(refs):
        status = "unresolved"
    elif not events:
        status = "missing-bank"
    elif (
        type(count) is not int
        or count < 0
        or not all((bank := banks.get(_location(r))) and bank.kind == "bnk" for r in events)
    ):
        status = "unresolved"
    else:
        status = "complete" if count else "empty-list"
    result = {
        **{k: first[k] for k in ("archive", "bin", "category", "unitSha256")},
        "audioReferences": audio,
        "eventReferences": len(events),
        "eventCount": count,
        "eventStatus": status,
        **_media(refs, banks),
    }
    if sources is not None and status == "empty-list":
        bank = banks[_location(events[0])]
        result["eventInheritance"] = sources.resolve(refs, bank.event_count)
    return result


def _assess_owner(refs: list[dict], banks: dict, sources: EventSources | None) -> dict:
    groups = defaultdict(list)
    for ref in refs:
        groups[ref["archive"], ref["bin"], ref["unitSha256"]].append(ref)
    units = [_unit(groups[key], banks, sources) for key in sorted(groups)]
    statuses = {unit["eventStatus"] for unit in units}
    # 一个专属单元齐备，不能代替同一身份下缺少事件库声明的基础单元。
    events = None
    if "missing-bank" in statuses:
        events = False
    elif statuses == {"complete"}:
        events = True
    if len(units) == 1:
        media = {k: units[0][k] for k in ("completeMedia", "hasCompleteMedia")}
    else:
        media = _media(refs, banks)
    return {
        "references": len(refs),
        "hasReferences": bool(refs),
        **media,
        "eventDeclarationsComplete": events,
        "units": units,
    }


def _select_owners(champions: list[dict], aliases: set[str], skin_ids: set[int]) -> dict:
    owners = {}
    for hero in champions:
        if aliases and hero["alias"].casefold() not in aliases:
            continue
        for skin in hero["skins"]:
            for item in (skin, *skin.get("chromas", ())):
                if not skin_ids or item["id"] in skin_ids:
                    owners[hero["id"], item["id"]] = hero["alias"]
    return owners


def assess_voices(
    snapshot: dict,
    *,
    aliases: Iterable[str] = (),
    skin_ids: Iterable[int] = (),
    summary_only: bool = False,
    infer_events: bool = False,
) -> dict:
    """按快照目录中的皮肤与炫彩分别核对引用、完整媒体和事件声明。

    输入为 Library.load 或 unpack 已校验的快照。筛选取别名和完整 ID 的交集，
    空筛选表示不限。summary 只统计选中的身份，coverage 保留整份快照的口径。
    未确认身份的引用不补配。媒体或事件证据不足时相应判断为 None。
    infer_events 另列空事件列表的来源及归属判断，保留原有事件声明和计数。
    """
    names = {name.casefold() for name in aliases}
    selected = set(skin_ids)
    targets = _select_owners(snapshot["champions"], names, selected)
    # 查询单个英雄或皮肤时，只遍历相关音频库的媒体记录。
    positions = set() if names or selected else None
    refs = defaultdict(list)
    for ref in snapshot["references"]:
        key = ref["championId"], ref["skinId"]
        if key in targets and ref["language"] == snapshot["scope"]["language"]:
            refs[key].append(ref)
            if positions is not None:
                positions.add(_location(ref))
    banks = _index_banks(snapshot["containers"], positions)
    sources = EventSources(snapshot, refs) if infer_events else None

    media = Counter()
    events = Counter()
    attribution = Counter()
    linked = 0
    owners = []
    for (hero, skin), alias in targets.items():
        result = _assess_owner(refs[hero, skin], banks, sources)
        if infer_events:
            result["eventAttribution"] = event_attribution(result)
            attribution[result["eventAttribution"]] += 1
        linked += result["hasReferences"]
        media[result["hasCompleteMedia"]] += 1
        events[result["eventDeclarationsComplete"]] += 1
        if not summary_only:
            owners.append({"alias": alias, "championId": hero, "skinId": skin, **result})
    report = {
        **{k: snapshot[k] for k in ("pair", "scope", "coverage", "rulesRevision")},
        "summary": {
            "identities": media.total(),
            "withReferences": linked,
            "media": {"available": media[True], "empty": media[False], "unknown": media[None]},
            "eventDeclarations": {
                "complete": events[True],
                "missingBank": events[False],
                "unknown": events[None],
            },
        },
    }
    if infer_events:
        report["summary"]["eventAttribution"] = {
            "direct": attribution["direct"],
            "inferred": attribution["inferred"],
            "partial": attribution["partial"],
            "missingBank": attribution["missing-bank"],
            "unknown": attribution["unknown"],
        }
    if not summary_only:
        report["owners"] = owners
    return report
