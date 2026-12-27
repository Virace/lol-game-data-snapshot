"""v1 语音快照的数据契约。构建与离线回读共用覆盖口径。"""

from __future__ import annotations

import gzip
import json
import re
import zlib
from collections import Counter, defaultdict
from collections.abc import Iterable
from hashlib import sha256
from operator import itemgetter

from league_tools import WAD

from .pairs import validate_pair
from .storage import RULES_REVISION, SCHEMA_VERSION, compress, encode

DIGEST = re.compile("[0-9a-f]{64}")
_HEX_ID = re.compile("[0-9A-F]{16}")


def scope_for(language: str, aliases: Iterable[str] = ()) -> dict:
    if not re.fullmatch("[a-z]{2}_[A-Z]{2}", language):
        raise ValueError("language must be a locale such as zh_CN")
    names = sorted({name.casefold() for name in aliases})
    if any(not re.fullmatch("[a-z0-9_-]+", name) for name in names):
        raise ValueError("expected champion aliases, e.g. Annie")
    return {"language": language, "aliases": names}


def canonical(snapshot: dict) -> dict:
    """按对象、资源角色和原件事实规范排序，保留重复出现的每条记录。"""
    champions = sorted(snapshot["champions"], key=itemgetter("id"))
    for hero in champions:
        hero["skins"].sort(key=itemgetter("id"))
        for skin in hero["skins"]:
            if "chromas" in skin:
                skin["chromas"].sort(key=itemgetter("id"))
    archives = sorted(snapshot["archives"], key=itemgetter("path"))
    for archive in archives:
        archive["entries"].sort(key=lambda e: (e["pathHash"], encode(e)))
    containers = sorted(snapshot["containers"], key=itemgetter("archive", "pathHash", "sha256"))
    for container in containers:
        container["media"].sort(
            key=lambda m: (int(m["id"]), m["length"], m["sha256"] or "", m["state"])
        )
    pair = snapshot["pair"]
    for side in ("lcu", "game"):
        pair[side]["sources"] = sorted(set(pair[side]["sources"]))
    return {
        **snapshot,
        "champions": champions,
        "archives": archives,
        "references": sorted(
            snapshot["references"],
            key=lambda r: (r["championId"] or -1, r["skinId"] or -1, r["role"], encode(r)),
        ),
        "containers": containers,
        "issues": sorted(snapshot["issues"], key=encode),
    }


def measure(snapshot: dict) -> dict:
    champions = snapshot["champions"]
    archives = snapshot["archives"]
    issues = snapshot["issues"]
    entries = sum(len(a["entries"]) for a in archives)
    containers = snapshot["containers"]
    refs = snapshot["references"]
    owners = defaultdict(set)
    for ref in refs:
        if ref["pathHash"] and ref["skinId"] is not None:
            owners[ref["archive"], ref["pathHash"]].add(ref["skinId"])
    counts = Counter(m["state"] for c in containers for m in c["media"])
    problems = Counter(i["code"] for i in issues)
    matched = sum(bool(r["pathHash"]) and r["skinId"] is not None for r in refs)
    if problems["language-unavailable"]:
        status = "unavailable"
    elif not containers:
        status = "failed"
    elif (
        issues
        or not counts["complete"]
        or counts["unknown"]
        or matched != len(refs)
        or len(owners) != entries
        or len(containers) != entries
        or any(c.get("issues") or c["kind"] == "unknown" for c in containers)
    ):
        status = "partial"
    else:
        status = "ready"
    return {
        "status": status,
        "catalog": {
            "champions": len(champions),
            "skins": sum(len(c["skins"]) for c in champions),
            "chromas": sum(len(s.get("chromas", [])) for c in champions for s in c["skins"]),
            "issues": sum(i["code"].startswith("catalog-") for i in issues),
        },
        "media": {
            "archives": len(archives) + problems["missing-localized-wad"],
            "readArchives": sum(bool(a["entries"]) for a in archives),
            "entries": entries,
            "containers": len(containers),
            "sharedContainers": sum(len(ids) > 1 for ids in owners.values()),
            "references": len(refs),
            "matchedReferences": matched,
            "complete": counts["complete"],
            "preload": counts["preload"],
            "unknown": counts["unknown"],
        },
        "issues": len(issues),
    }


def _natural(value: int) -> bool:
    return type(value) is int and value >= 0


def _check_catalog(champions: list[dict]) -> dict[int, set[int]]:
    owners = {}
    for hero in champions:
        key = hero["id"]
        if not _natural(key) or key == 0 or key in owners or not hero["alias"]:
            raise ValueError("invalid or duplicate champion")
        owners[key] = set()
        for skin in hero["skins"]:
            for item in (skin, *skin.get("chromas", ())):
                if not _natural(item["id"]) or not item["id"]:
                    raise ValueError("invalid skin ID")
                owners[key].add(item["id"])
    return owners


def _check_media(containers: list[dict], directory: Counter) -> None:
    remaining = directory.copy()
    for container in containers:
        key = (container["archive"], container["pathHash"], container["length"])
        remaining[key] -= 1
        if (
            remaining[key] < 0
            or not DIGEST.fullmatch(container["sha256"])
            or container["kind"] not in ("bnk", "wpk", "unknown")
        ):
            raise ValueError("container does not match WAD directory")
        for record in container["media"]:
            if (
                record["state"] not in ("complete", "preload", "unknown")
                or not re.fullmatch("[0-9]+", record["id"])
                or not _natural(record["length"])
                or record["length"] > container["length"]
            ):
                raise ValueError("invalid WEM identity, state or length")
            if record["state"] == "unknown" and record["sha256"] is None:
                continue
            if not DIGEST.fullmatch(record["sha256"]):
                raise ValueError("invalid WEM digest")


def validate_rules(rules: int) -> None:
    if type(rules) is not int or rules not in (1, 2, RULES_REVISION):
        raise ValueError("unsupported rules revision")


def validate_snapshot(snapshot: dict) -> None:
    """验证身份、范围、多重集、引用和统计，不据目录或原件摘要推断试听结果。"""
    if type(snapshot["schemaVersion"]) is not int or snapshot["schemaVersion"] != SCHEMA_VERSION:
        raise ValueError("unsupported snapshot schema")
    validate_rules(snapshot["rulesRevision"])
    validate_pair(snapshot["pair"])
    scope = snapshot["scope"]
    language = scope["language"]
    if scope != scope_for(language, scope["aliases"]):
        raise ValueError("invalid scope")
    owners = _check_catalog(snapshot["champions"])
    directory = Counter()
    hashes = Counter()
    paths = set()
    for archive in snapshot["archives"]:
        path = archive["path"]
        expected = f"DATA/FINAL/Champions/{archive['alias']}.{language}.wad.client"
        if (
            path in paths
            or path.casefold() != expected.casefold()
            or not re.fullmatch("[A-Za-z0-9_-]+", archive["alias"])
        ):
            raise ValueError("unexpected or duplicate WAD path")
        paths.add(path)
        for row in archive["entries"]:
            if (
                not _HEX_ID.fullmatch(row["pathHash"])
                or (row["checksum"] is not None and not _HEX_ID.fullmatch(row["checksum"]))
                or not all(
                    _natural(row[k]) for k in ("length", "storedLength", "type", "subchunks")
                )
                or type(row["duplicate"]) is not bool
            ):
                raise ValueError("invalid directory signature")
            directory[path, row["pathHash"], row["length"]] += 1
            hashes[path, row["pathHash"]] += 1
    _check_media(snapshot["containers"], directory)
    for ref in snapshot["references"]:
        if (
            ref["language"] != language
            or ref["archive"] not in paths
            or ref["role"] not in ("audio", "events", "other")
            or not DIGEST.fullmatch(ref["eventsSha256"])
            or not DIGEST.fullmatch(ref["unitSha256"])
        ):
            raise ValueError("invalid reference")
        if ref["skinId"] is not None and ref["skinId"] not in owners.get(ref["championId"], ()):
            raise ValueError("reference owner not in catalog")
        if ref["pathHash"] is not None:
            if (
                hashes[ref["archive"], ref["pathHash"]] != 1
                or ref["pathHash"] != f"{WAD.get_hash(ref['path']):016X}"
            ):
                raise ValueError("reference does not identify a unique directory entry")
        elif ref["path"] is not None:
            raise ValueError("unconfirmed reference path")
    if snapshot["coverage"] != measure(snapshot):
        raise ValueError("coverage mismatch")


def pack(snapshot: dict) -> bytes:
    validate_snapshot(snapshot)
    return compress(encode(canonical(snapshot)) + b"\n")


def descriptor(data: bytes, language: str, rules_revision: int) -> dict:
    digest = sha256(data).hexdigest()
    return {
        "url": f"/audio-data/v1/snapshots/{digest}/{language}.json.gz",
        "bytes": len(data),
        "sha256": digest,
        "schemaVersion": SCHEMA_VERSION,
        "rulesRevision": rules_revision,
    }


def unpack(data: bytes, entry: dict | None = None) -> dict:
    """先核对地址、压缩长度和摘要，再解压一次，最后核对目录与包内来源。"""
    if entry is not None and entry["snapshot"] != descriptor(
        data, entry["scope"]["language"], entry["rulesRevision"]
    ):
        raise ValueError("compressed snapshot descriptor mismatch")
    try:
        snapshot = json.loads(gzip.decompress(data))
        validate_snapshot(snapshot)
    except (OSError, EOFError, zlib.error, KeyError, TypeError, AttributeError) as exc:
        raise ValueError("invalid snapshot") from exc
    if entry is not None and any(
        snapshot[k] != entry[k] for k in ("pair", "scope", "coverage", "rulesRevision")
    ):
        raise ValueError("snapshot does not belong to this index entry")
    return snapshot
