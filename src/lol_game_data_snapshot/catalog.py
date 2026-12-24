"""从同一份 LCU 清单提取英雄、皮肤与炫彩的历史身份。"""

from __future__ import annotations

import json
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

from league_tools import WAD
from riotmanifest import Manifest, ManifestError

_PLUGIN = "Plugins/rcp-be-lol-game-data"
_IDENTITY = ("contentId", "relatedPrimeItemId", "relatedPrimeContentId")
_READ_ERRORS = (ManifestError, OSError, EOFError, ValueError, KeyError)


def _failure(path: str, error: Exception) -> dict:
    reason = error.code if isinstance(error, ManifestError) else type(error).__name__
    return {"code": "catalog-read-failed", "path": path, "reason": reason}


def _bundles(meta: dict, locale: str) -> list[str]:
    if locale == "default":
        names = meta.get("globalAssetBundles")
    else:
        languages = meta.get("perLocaleAssetBundles")
        if not isinstance(languages, dict):
            return []
        names = next((v for k, v in languages.items() if k.casefold() == locale.casefold()), None)
    if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
        return []
    return sorted(set(names))


def _read_json(wads: list[WAD], path: str) -> dict | list:
    matches = [(wad, entry) for wad in wads for entry in wad.find_entries(path)]
    if not matches:
        raise KeyError(path)
    if len(matches) != 1:
        raise ValueError("LCU 资源路径不唯一")
    wad, entry = matches[0]
    return json.loads(wad.read_entry(entry))


def _by_id(rows: list, path: str, issues: list[dict]) -> dict[int, dict]:
    result = {}
    duplicates = set()
    for row in rows:
        item_id = row.get("id") if isinstance(row, dict) else None
        if type(item_id) is not int or item_id <= 0:
            if item_id != -1:
                issues.append({"code": "catalog-invalid-id", "path": path})
            continue
        if item_id in result:
            duplicates.add(item_id)
        result[item_id] = row
    for item_id in sorted(duplicates):
        issues.append({"code": "catalog-duplicate-id", "path": path, "id": item_id})
        del result[item_id]
    return result


def _select_ids(summaries: Iterable[dict[int, dict]], aliases: set[str] | None) -> set[int]:
    ids = set()
    for summary in summaries:
        if aliases is None:
            ids.update(summary)
            continue
        # 同名仅用于缩小详情读取范围。Jade_Wukong 和 MonkeyKing 等共享关系由详情核验。
        names = {
            row["name"]
            for row in summary.values()
            if row["alias"].casefold() in aliases and isinstance(row.get("name"), str)
        }
        ids.update(
            key
            for key, row in summary.items()
            if row["alias"].casefold() in aliases
            or (isinstance(row.get("name"), str) and row["name"] in names)
        )
    return ids


def _compatible(default: dict, local: dict) -> bool:
    return all(
        default[k] == local[k]
        for k in ("id", "alias", "questParentId", *_IDENTITY)
        if k in default and k in local
    )


def _quest_forms(skins: dict[int, dict], path: str, issues: list[dict]) -> None:
    """任务皮肤的其他形态有独立的皮肤 ID 和 BIN，首个形态通常重复外层 ID。"""
    forms = []
    for parent, skin in skins.items():
        quest = skin.get("questSkinInfo")
        if not isinstance(quest, dict) or not quest.get("tiers"):
            continue
        if not isinstance(quest["tiers"], list):
            issues.append({"code": "catalog-invalid-list", "path": f"{path}/{parent}/tiers"})
            continue
        for key, tier in _by_id(quest["tiers"], f"{path}/{parent}/tiers", issues).items():
            if key != parent and key not in skins:
                forms.append({**tier, "questParentId": parent})
    skins.update(_by_id(forms, path, issues))


def _read_champion(wads: list[WAD], path: str, summary: dict) -> tuple[dict, dict | None]:
    try:
        data = _read_json(wads, path)
        if (
            not isinstance(data, dict)
            or type(data.get("id")) is not int
            or not _compatible(data, summary)
            or not isinstance(data.get("skins"), list)
            or not data["skins"]
        ):
            return summary, {"code": "catalog-invalid-detail", "path": path}
        return summary | data, None
    except _READ_ERRORS as exc:
        return summary, _failure(path, exc)


def _merge(default: dict, local: dict, kind: str, issues: list[dict]) -> dict:
    item_id = (default or local)["id"]
    if not _compatible(default, local):
        issues.append({"code": "catalog-identity-conflict", "kind": kind, "id": item_id})
        local = {}
    base = default | local
    record = {"id": item_id, "name": local.get("name"), "defaultName": default.get("name")}
    if any(
        src and (not isinstance(src.get("name"), str) or not src["name"])
        for src in (default, local)
    ):
        issues.append({"code": "catalog-missing-name", "kind": kind, "id": item_id})
    for key in _IDENTITY:
        if base.get(key):
            record[key] = base[key]
    if kind == "champion":
        record.update(
            alias=base["alias"], title=local.get("title"), defaultTitle=default.get("title")
        )
        child, field = "skin", "skins"
    elif kind == "skin":
        if "isBase" in base:
            record["isBase"] = base["isBase"]
        if "questParentId" in base:
            record["questParentId"] = base["questParentId"]
        child, field = "chroma", "chromas"
    else:
        return record

    def children(source: dict, locale: str) -> dict[int, dict]:
        rows = source.get(field) or []
        path = f"{locale}/{kind}/{item_id}/{field}"
        if not isinstance(rows, list):
            issues.append({"code": "catalog-invalid-list", "path": path})
            return {}
        result = _by_id(rows, path, issues)
        if child == "skin":
            _quest_forms(result, path, issues)
        return result

    first = children(default, "default")
    second = children(local, "localized")
    if default and local and first.keys() != second.keys():
        issues.append({"code": "catalog-incomplete-list", "kind": kind, "id": item_id})
    record[field] = [
        _merge(first.get(key, {}), second.get(key, {}), child, issues)
        for key in sorted(first.keys() | second.keys())
    ]
    return record


def prime_aliases(champions: Iterable[dict]) -> dict[str, str]:
    """只有同版详情同时确认数字 ID 和内容 ID 时，才把关联角色归入基础包。"""
    by_id = {row["id"]: row for row in champions}
    aliases = {}
    for row in by_id.values():
        alias = row["alias"]
        prime_id = row.get("relatedPrimeItemId")
        prime = by_id.get(prime_id) if type(prime_id) is int else None
        if (
            prime
            and not prime.get("relatedPrimeItemId")
            and isinstance(prime.get("contentId"), str)
            and prime["contentId"]
            and prime["contentId"] == row.get("relatedPrimeContentId")
        ):
            aliases[alias] = prime["alias"]
        else:
            aliases[alias] = alias
    return aliases


def _read_summary(wads: list[WAD], lang: str, issues: list[dict]) -> dict[int, dict]:
    path = f"{_PLUGIN}/global/{lang}/v1/champion-summary.json"
    try:
        rows = _read_json(wads, path)
    except _READ_ERRORS as exc:
        issues.append(_failure(path, exc))
        return {}
    summary = _by_id(rows, path, issues) if isinstance(rows, list) else {}
    for key, row in list(summary.items()):
        if not isinstance(row.get("alias"), str) or not row["alias"]:
            issues.append({"code": "catalog-invalid-alias", "path": path, "id": key})
            del summary[key]
    if not summary:
        issues.append({"code": "catalog-empty-summary", "path": path})
    return summary


def read_catalog(
    manifest: Manifest, language: str, aliases: Iterable[str] | None = None
) -> tuple[list[dict], list[dict]]:
    """只读选中英雄及其同版关联对象。缺少本地化资料时保留默认身份和明确缺口。"""
    if isinstance(aliases, str):
        aliases = [aliases]
    wanted = None if aliases is None else {alias.casefold() for alias in aliases}
    locale = "default" if language.casefold() in ("default", "en_us") else language
    issues = []
    description = f"{_PLUGIN}/description.json"
    try:
        with manifest.open(description) as source:
            data = json.loads(source.read())
    except _READ_ERRORS as exc:
        return [], [_failure(description, exc)]
    if not isinstance(data, dict) or not isinstance(data.get("riotMeta"), dict):
        return [], [{"code": "catalog-invalid-description", "path": description}]

    catalogs = {}
    archives = {}
    with ExitStack() as stack, ThreadPoolExecutor(max_workers=6) as pool:
        for lang in dict.fromkeys(("default", locale)):
            names = _bundles(data["riotMeta"], lang)
            if not names:
                issues.append({"code": "catalog-language-unavailable", "language": lang})
                continue
            archives[lang] = []
            for name in names:
                path = f"{_PLUGIN}/{name}"
                try:
                    source = stack.enter_context(manifest.open(path))
                    archives[lang].append(stack.enter_context(WAD.from_source(source, name=path)))
                except _READ_ERRORS as exc:
                    issues.append(_failure(path, exc))
            summary = _read_summary(archives[lang], lang, issues)
            if summary:
                catalogs[lang] = summary

        ids = _select_ids(catalogs.values(), wanted)
        jobs = {}
        for lang, summary in catalogs.items():
            for key in sorted(ids):
                if key not in summary:
                    issues.append({"code": "catalog-missing-id", "language": lang, "id": key})
                    continue
                path = f"{_PLUGIN}/global/{lang}/v1/champions/{key}.json"
                jobs[lang, key] = pool.submit(_read_champion, archives[lang], path, summary[key])
        for (lang, key), job in jobs.items():
            catalogs[lang][key], problem = job.result()
            if problem:
                issues.append(problem)

    default = catalogs.get("default", {})
    local = catalogs.get(locale, {})
    champions = [
        _merge(default.get(key, {}), local.get(key, {}), "champion", issues) for key in sorted(ids)
    ]
    primes = prime_aliases(champions)
    for row in champions:
        if (row.get("relatedPrimeItemId") or row.get("relatedPrimeContentId")) and primes[
            row["alias"]
        ] == row["alias"]:
            issues.append({"code": "catalog-unconfirmed-prime", "id": row["id"]})
    if wanted is not None:
        found = {alias.casefold() for alias in primes}
        for alias in sorted(wanted - found):
            issues.append({"code": "catalog-missing-alias", "alias": alias})
        groups = {prime for alias, prime in primes.items() if alias.casefold() in wanted}
        selected = {row["id"] for row in champions if row["alias"] in groups}
        champions = [
            row
            for row in champions
            if primes[row["alias"]] in groups
            or (
                type(row.get("relatedPrimeItemId")) is int and row["relatedPrimeItemId"] in selected
            )
        ]
    return champions, issues
