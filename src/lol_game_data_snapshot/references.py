"""提取同版 GAME 皮肤声明，在本地化 WAD 内逐条核验 VO 路径。"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from hashlib import sha256

from league_tools import BIN, WAD, FormatError
from riotmanifest import FileSource, ManifestError

_VO = re.compile(r"(?:^|/)VO/([a-z]{2}_[a-z]{2})/", re.IGNORECASE)


def _digest(value: object) -> str:
    data = json.dumps(value, separators=(",", ":"), ensure_ascii=False)
    return sha256(data.encode("utf-8")).hexdigest()


def _role(path: str) -> str:
    if path.endswith("_events.bnk"):
        return "events"
    if path.endswith(("_audio.bnk", ".wpk")):
        return "audio"
    return "other"


def _bank_declarations(skin: BIN) -> dict:
    banks = []
    refs = []
    for group in skin.data:
        for unit in group.bank_units:
            # 只比较 VO 会把使用同一套基础语音、音效不同的皮肤混在一起。
            events = sorted((event.string, event.hash) for event in unit.events)
            signature = _digest(events)
            all_paths = sorted(unit.bank_path)
            banks.append((unit.category, signature, all_paths))
            paths = [p for p in all_paths if "vo" in p.replace("\\", "/").lower().split("/")]
            if not paths:
                continue
            # 排除遍历顺序，保留重复声明。跨版本的事件变化与路径变化分别判断。
            unit_id = _digest([unit.category, signature, paths])
            for declared in paths:
                refs.append(
                    {
                        "declared": declared,
                        "role": _role(declared.lower()),
                        "category": unit.category,
                        "eventCount": len(events),
                        "eventsSha256": signature,
                        "unitSha256": unit_id,
                    }
                )
    if refs:
        refs.sort(key=lambda row: (row["role"], row["declared"], row["unitSha256"]))
        return {"refs": refs, "bankUnitsSha256": _digest(sorted(banks))}
    # 分组名可能写着 VO，实际路径却全部指向 SFX。留存原声明供核查。
    units = [{"category": name, "paths": paths} for name, _, paths in sorted(banks)]
    return {"refs": [], "bankUnits": units}


def read_declarations(
    wad: WAD, alias: str | Iterable[str], *, source: FileSource | None = None
) -> dict:
    """读取基础包中的皮肤 BIN。可按基础包内容、别名集合及规则缓存无错误的结果。

    皮肤序号是完整 ID 的末三位。遍历目录中的所有可能序号，避免仅查 LCU
    当前列出的款式。多个同版别名可以共用物理包，例如 Annie 和 Jade_Annie。
    """
    names = [alias] if isinstance(alias, str) else sorted(set(alias))
    aliases = {name.lower(): name for name in names}
    issues = []
    pending = []
    for name in aliases.values():
        for number in range(1000):
            path = f"data/characters/{name.lower()}/skins/skin{number}.bin"
            entries = wad.find_entries(path)
            if not entries:
                continue
            identity = {"alias": name, "skinNumber": number, "bin": path}
            if len(entries) != 1:
                issues.append({"code": "duplicate-bin", **identity, "count": len(entries)})
                continue
            pending.append((identity, entries[0]))
    if source is not None and len(pending) > 1:
        # 一次规划所有 BIN 的分片，随后仍由 WAD 解压、校验。单片失败时逐条定位。
        try:
            source.read_many((entry.offset, entry.compressed_size) for _, entry in pending)
        except ManifestError:
            pass
    skins = []
    for identity, entry in pending:
        try:
            skin = BIN(wad.read_entry(entry), source=identity["bin"])
            if not skin.is_skin:
                issues.append({"code": "unrecognized-skin-bin", **identity})
                continue
            skins.append({**identity, **_bank_declarations(skin)})
        except (FormatError, ManifestError, OSError) as exc:
            reason = exc.code if isinstance(exc, ManifestError) else type(exc).__name__
            issues.append({"code": "unreadable-bin", **identity, "reason": reason})
    if not pending and not issues:
        issues.append({"code": "no-skin-bins", "aliases": list(aliases.values())})
    return {"skins": skins, "issues": issues}


def _candidates(declared: str, language: str, counts: Counter[int]) -> list[dict]:
    path = declared.replace("\\", "/")
    match = _VO.search(path)
    if not match:
        return []
    start, stop = match.span(1)
    locales = [language] if language.lower() == "en_us" else [language, "en_US"]
    candidates = []
    for locale in locales:
        candidate = path[:start] + locale + path[stop:]
        key = WAD.get_hash(candidate)
        candidates.append(
            {"locale": locale, "path": candidate, "pathHash": f"{key:016X}", "count": counts[key]}
        )
    return candidates


def _match_paths(
    paths: set[str], language: str, counts: Counter[int], issues: list[dict]
) -> dict[str, dict]:
    candidates = {path: _candidates(path, language, counts) for path in sorted(paths)}
    matches = {}
    locales = set()
    for path, options in candidates.items():
        hits = [item for item in options if item["count"]]
        if not options:
            reason = "unsupported"
        elif not hits:
            reason = "missing"
        elif any(item["count"] > 1 for item in hits):
            reason = "duplicate"
        elif len(hits) > 1:
            reason = "ambiguous"
        else:
            locale = hits[0]["locale"]
            locales.add(locale)
            reason = "local" if locale == language else "en_US"
        matches[path] = {"match": reason, "path": None, "pathHash": None}
        if reason in ("local", "en_US"):
            matches[path].update(path=hits[0]["path"], pathHash=hits[0]["pathHash"])

    # 同一包中相互矛盾的单条命中不能用遍历到的第一条消歧。
    for path, row in matches.items():
        if row["pathHash"] and len(locales) > 1:
            row.update(match="conflict", path=None, pathHash=None)
        if not row["pathHash"]:
            issues.append(
                {"code": row["match"] + "-path", "declared": path, "candidates": candidates[path]}
            )
    return matches


def _identities(
    champions: list[dict], issues: list[dict]
) -> dict[str, tuple[int, dict[int, int | None]]]:
    """按别名返回英雄 ID 和已核实的序号表。只有炫彩的表值指向母皮肤。"""
    owners = defaultdict(list)
    for hero in champions:
        owners[hero["alias"].lower()].append(hero)
    result = {}
    for name, heroes in sorted(owners.items()):
        if len(heroes) != 1:
            issues.append({"code": "ambiguous-champion", "alias": name})
            continue
        hero = heroes[0]
        base = hero["id"] * 1000
        ids = Counter(
            item["id"] for skin in hero["skins"] for item in (skin, *(skin.get("chromas") or []))
        )
        numbers = {}
        for skin_id, count in sorted(ids.items()):
            if not base <= skin_id < base + 1000 or count > 1:
                issues.append({"code": "invalid-skin-id", "alias": name, "skinId": skin_id})
            else:
                numbers[skin_id - base] = None
        for skin in hero["skins"]:
            if skin["id"] - base in numbers:
                for chroma in skin.get("chromas") or []:
                    if chroma["id"] - base in numbers:
                        numbers[chroma["id"] - base] = skin["id"]
        result[name] = (hero["id"], numbers)
    return result


def _missing_voice(
    skin: dict, hero_id: int | None, skin_id: int | None, parent: int | None
) -> dict:
    units = skin.get("bankUnits", [])
    issue = {
        "code": "missing-voice-declaration",
        "alias": skin["alias"],
        "skinNumber": skin["skinNumber"],
        "bin": skin["bin"],
        "championId": hero_id,
        "skinId": skin_id,
        "bankUnits": units,
    }
    if parent is not None:
        issue["chromaParentId"] = parent
    paths = [path for unit in units for path in unit["paths"]]
    if paths and all("sfx" in p.replace("\\", "/").lower().split("/") for p in paths):
        vo = any(unit["paths"] and unit["category"].lower().endswith("_vo") for unit in units)
        issue["reason"] = "vo-category-with-sfx-paths" if vo else "sfx-only"
    return issue


def resolve_references(
    declarations: dict,
    champions: list[dict],
    archive: str,
    path_hashes: Iterable[int],
    language: str,
) -> tuple[list[dict], list[dict]]:
    """只用同版 LCU 确认归属。内层语言段是路径证据，不能覆盖外层包的有效语言。"""
    if not archive.lower().endswith(f".{language.lower()}.wad.client"):
        raise ValueError("language does not match the localized WAD")
    issues = list(declarations["issues"])
    identities = _identities(champions, issues)
    skins = declarations["skins"]
    paths = {ref["declared"] for skin in skins for ref in skin["refs"]}
    matches = _match_paths(paths, language, Counter(path_hashes), issues)
    for path in sorted(paths):
        if _role(path.lower()) == "other":
            issues.append({"code": "unknown-role", "declared": path})
    # 读失败与不存在的 BIN 分开，不能把解析错误误报为移除。
    observed = {
        (row["alias"].lower(), row["skinNumber"])
        for row in (*skins, *declarations["issues"])
        if "bin" in row
    }
    refs = []
    known_banks = defaultdict(set)
    unresolved = []
    for skin in skins:
        alias = skin["alias"].lower()
        number = skin["skinNumber"]
        hero_id, numbers = identities.get(alias, (None, {}))
        signature = skin.get("bankUnitsSha256")
        skin_id = None
        if number in numbers:
            skin_id = hero_id * 1000 + number
            if signature and all(matches[r["declared"]]["pathHash"] for r in skin["refs"]):
                known_banks[alias, signature].add(skin_id)
        else:
            issue = {
                "code": "unknown-skin",
                "alias": skin["alias"],
                "skinNumber": number,
                "bin": skin["bin"],
                "championId": hero_id,
            }
            issues.append(issue)
            if signature:
                unresolved.append((issue, (alias, signature)))
        if not skin["refs"]:
            issues.append(_missing_voice(skin, hero_id, skin_id, numbers.get(number)))
        for ref in skin["refs"]:
            refs.append(
                {
                    "championId": hero_id,
                    "skinId": skin_id,
                    "alias": skin["alias"],
                    "skinNumber": number,
                    "bin": skin["bin"],
                    "archive": archive,
                    "language": language,
                    **ref,
                    **matches[ref["declared"]],
                }
            )
    # 即使同一角色的所有库声明都相同，仍可能是多个不同皮肤。未知 ID 保持为空。
    for issue, key in unresolved:
        if key in known_banks:
            issue["matchingBankSkinIds"] = sorted(known_banks[key])
    for alias, (hero_id, numbers) in identities.items():
        for number in sorted(numbers):
            if (alias, number) in observed:
                continue
            issues.append(
                {"code": "missing-bin", "alias": alias, "skinId": hero_id * 1000 + number}
            )
    return refs, [{"archive": archive, **issue} for issue in issues]


def annotate_bank_copies(snapshot: dict) -> None:
    """给未归属容器列出本次扫描中有明确引用的同路径副本，保留原有归属缺口。"""
    targets = [i for i in snapshot["issues"] if i["code"] == "unassigned-container"]
    if not targets:
        return
    hashes = {i["pathHash"] for i in targets}
    counts = Counter(
        (a["path"], e["pathHash"])
        for a in snapshot["archives"]
        for e in a["entries"]
        if e["pathHash"] in hashes
    )
    # 目录校验值只描述存储。跨包核对用解压后的完整容器，并排除两端的重复键。
    banks = {
        (c["archive"], c["pathHash"]): (c["pathHash"], c["kind"], c["length"], c["sha256"])
        for c in snapshot["containers"]
        if counts[c["archive"], c["pathHash"]] == 1
        and c["kind"] in ("bnk", "wpk")
        and not c.get("issues")
    }
    sources = defaultdict(lambda: defaultdict(set))
    for ref in snapshot["references"]:
        bank = banks.get((ref["archive"], ref["pathHash"]))
        if bank is None or ref["skinId"] is None or ref["role"] == "other":
            continue
        key = (ref["archive"], ref["championId"], ref["path"], ref["category"], ref["role"])
        sources[bank][key].add(ref["skinId"])
    for issue in targets:
        bank = banks.get((issue["archive"], issue["pathHash"]))
        matches = [
            {
                "archive": archive,
                "championId": champion,
                "skinIds": sorted(ids),
                "path": path,
                "category": category,
                "role": role,
            }
            for (archive, champion, path, category, role), ids in sorted(
                sources.get(bank, {}).items()
            )
            if archive != issue["archive"]
        ]
        if matches:
            issue["matchingBanks"] = matches
        else:
            issue.pop("matchingBanks", None)
