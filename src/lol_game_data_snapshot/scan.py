"""按同版清单提取身份、BIN 引用和本地化 WAD，不把目录签名用作原件摘要。"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from league_tools import WAD
from league_tools.formats.wad.parser import WADSection
from riotmanifest import File, Manifest, ManifestError

from .catalog import prime_aliases, read_catalog
from .media import confirm_preloads, is_short_record, parse_container
from .pairs import inspect_build, validate_pair
from .references import annotate_bank_copies, read_declarations, resolve_references
from .snapshot import measure
from .sources import ManifestStore, open_wad
from .storage import RULES_REVISION, SCHEMA_VERSION, Cache, encode, write_atomic

_CHAMPION = re.compile(
    r"DATA/FINAL/Champions/([^/.]+)(?:\.([a-z]{2}_[a-z]{2}))?\.wad\.client", re.IGNORECASE
)
_READ_ERRORS = (ManifestError, OSError, ValueError, EOFError, KeyError)


def _failure(code: str, name: str, error: Exception, **fields) -> dict:
    reason = error.code if isinstance(error, ManifestError) else type(error).__name__
    return {"code": code, "archive": name, "reason": reason, **fields}


def _identity(file: File) -> tuple:
    return file.hash_type, file.size, file.hexdigest()


def _entry_key(file: File, row: WADSection) -> list | None:
    if not row.sha256 or not row.compressed_size or row.type not in (0, 1, 3):
        # 类型 4 另依赖子块表。没有完整依据时，必须重读逻辑内容。
        return None
    plan = file.plan([(row.offset, row.compressed_size)])
    parts = [(p.chunk.id, p.chunk.size, p.offset, p.length) for p in plan.parts]
    if not parts or not all(part[0] for part in parts):
        return None
    return [plan.hash_type, parts, row.type, row.size, row.sha256]


def _signature(row: WADSection) -> dict:
    # 此版本 league-tools 的 WADSection.sha256 是目录里的 64 位存储校验值。
    return {
        "pathHash": f"{row.path_hash:016X}",
        "length": row.size,
        "storedLength": row.compressed_size,
        "type": row.type,
        "subchunks": row.subchunk_count,
        "duplicate": row.duplicate,
        "checksum": f"{row.sha256:016X}" if row.sha256 is not None else None,
    }


def _cacheable(container: dict) -> bool:
    # 短段的实读摘要和 RIFF 长度属于容器。缓存时仍为 unknown，预读归属每版重判。
    return not container.get("issues") and all(
        row["state"] == "complete"
        or (container["kind"] == "bnk" and row["sha256"] is not None and is_short_record(row))
        for row in container["media"]
    )


def _read_container(file: File, wad: WAD, row: WADSection, cache: Cache, stats: Counter) -> dict:
    key = _entry_key(file, row)
    if key:
        digest = cache.get("ranges", key)
        if digest:
            result = cache.get("containers", digest)
            if result and result["sha256"] == digest and result["length"] == row.size:
                stats["reusedContainers"] += 1
                return result

    data = wad.read_entry(row)
    digest = sha256(data).hexdigest()
    stats["readContainers"] += 1
    result = cache.get("containers", digest)
    if not result or result["sha256"] != digest:
        result = parse_container(data)
        stats["parsedContainers"] += 1
        if _cacheable(result):
            cache.put("containers", digest, result)
        else:
            return result
    if key:
        cache.put("ranges", key, digest)
    return result


@dataclass
class _Archive:
    alias: str
    base: File | None
    voice: File | None
    champions: list[dict]
    entries: list[dict] = field(default_factory=list)
    containers: list[dict] = field(default_factory=list)
    references: list[dict] = field(default_factory=list)
    issues: list[dict] = field(default_factory=list)
    stats: Counter = field(default_factory=Counter)

    def _declarations(self, cache: Cache, game_dir: Path | None) -> dict:
        if self.base is None:
            return {"skins": [], "issues": [{"code": "missing-base-wad", "alias": self.alias}]}
        names = sorted({c["alias"] for c in self.champions} | {self.alias})
        key = [_identity(self.base), names]
        result = cache.get("declarations", key) if game_dir is None else None
        if result is None:
            with open_wad(self.base, game_dir) as (wad, source):
                result = read_declarations(wad, names, source=source)
            if not result["issues"]:
                cache.put("declarations", key, result)
        return result

    def _scan_voice(self, cache: Cache, game_dir: Path | None) -> None:
        file = self.voice
        assert file is not None
        key = _identity(file)
        # 只有整份文件的有序分片一致时才可跳过目录。跨算法或缺少对象时回到逐条读取。
        saved = cache.get("archives", key) if game_dir is None else None
        if saved:
            records = [cache.get("containers", digest) for digest in saved["digests"]]
            if all(
                row and row["sha256"] == digest
                for row, digest in zip(records, saved["digests"], strict=True)
            ):
                self.entries = saved["entries"]
                self.containers = [
                    dict(row, archive=file.name, pathHash=entry["pathHash"])
                    for row, entry in zip(records, self.entries, strict=True)
                ]
                self.stats["reusedContainers"] += len(records)
                return

        with open_wad(file, game_dir) as (wad, _):
            for row in wad.files:
                entry = _signature(row)
                self.entries.append(entry)
                try:
                    result = _read_container(file, wad, row, cache, self.stats)
                except _READ_ERRORS as exc:
                    self.issues.append(
                        _failure("unreadable-container", file.name, exc, pathHash=entry["pathHash"])
                    )
                    continue
                self.containers.append(dict(result, archive=file.name, pathHash=entry["pathHash"]))

        if (
            self.entries
            and len(self.entries) == len(self.containers)
            and all(
                e["checksum"] not in (None, "0000000000000000") and _cacheable(c)
                for e, c in zip(self.entries, self.containers, strict=True)
            )
        ):
            cache.put(
                "archives",
                key,
                {"entries": self.entries, "digests": [c["sha256"] for c in self.containers]},
            )

    def scan(self, cache: Cache, language: str, game_dir: Path | None) -> None:
        if self.voice is None:
            self.issues.append({"code": "missing-localized-wad", "alias": self.alias})
            return
        name = self.voice.name
        try:
            declarations = self._declarations(cache, game_dir)
        except _READ_ERRORS as exc:
            self.issues.append(_failure("unreadable-base-wad", self.base.name, exc))
            declarations = {"skins": [], "issues": []}
        empty_archive = False
        try:
            self._scan_voice(cache, game_dir)
            empty_archive = not self.entries
        except _READ_ERRORS as exc:
            self.issues.append(_failure("unreadable-localized-wad", name, exc))
        self.references, issues = resolve_references(
            declarations,
            self.champions,
            name,
            (int(e["pathHash"], 16) for e in self.entries),
            language,
        )
        if not self.champions:
            issues.append({"code": "unknown-champion", "archive": name, "alias": self.alias})
        if empty_archive:
            for issue in issues:
                issue["emptyArchive"] = True
        self.issues.extend(issues)
        self.containers = confirm_preloads(self.containers, self.references)
        matched = {r["pathHash"] for r in self.references if r["skinId"] is not None}
        for item in self.containers:
            codes = list(item.get("issues", ()))
            if item["pathHash"] not in matched:
                codes.append("unassigned-container")
            if any(record["state"] == "unknown" for record in item["media"]):
                codes.append("unknown-media")
            for code in codes:
                self.issues.append({"code": code, "archive": name, "pathHash": item["pathHash"]})


def _archives(
    manifest: Manifest, scope: dict, champions: list[dict]
) -> tuple[list[_Archive], bool]:
    groups = defaultdict(list)
    primes = {a.casefold(): p.casefold() for a, p in prime_aliases(champions).items()}
    for champion in champions:
        groups[primes[champion["alias"].casefold()]].append(champion)
    base, voices = {}, {}
    for path in manifest.files:
        match = _CHAMPION.fullmatch(path)
        if match is None:
            continue
        alias, locale = match.groups()
        if locale and locale.casefold() != scope["language"].casefold():
            continue
        target = voices if locale else base
        key = alias.casefold()
        if key in target:
            raise ValueError(f"ambiguous champion WAD: {alias}")
        target[key] = manifest.files[path]
    if scope["aliases"]:
        wanted = {primes.get(name, name) for name in scope["aliases"]}
    else:
        wanted = groups.keys() | voices.keys()
    archives = []
    for key in sorted(wanted):
        file = voices.get(key) or base.get(key)
        name = _CHAMPION.fullmatch(file.name)[1] if file else key
        archives.append(_Archive(name, base.get(key), voices.get(key), groups[key]))
    return archives, bool(voices)


def _catalog(manifest: Manifest, scope: dict, cache: Cache) -> tuple[list[dict], list[dict]]:
    key = [f"{manifest.manifest_id:016X}", scope]
    cached = cache.get("catalog", key)
    if cached is not None:
        return cached, []
    champions, issues = read_catalog(manifest, scope["language"], scope["aliases"] or None)
    if champions and not issues:
        cache.put("catalog", key, champions)
    return champions, issues


@dataclass
class ScanCheckpoint:
    """仅保存已扫描的事实。发布回调成功返回后才开始下一组。"""

    directory: Path
    publish: Callable[[int, int], None]
    group_size: int = 32

    def restore(self, scan: _Archive, key: str) -> bool:
        try:
            (path,) = self.directory.glob(f"{key}-*.json")
            data = path.read_bytes()
            if path.name != self._name(key, data):
                return False
            scan.entries, scan.containers, scan.references, scan.issues = json.loads(data)
        except (OSError, ValueError, KeyError, TypeError):
            return False
        scan.stats["resumedArchives"] += 1
        return True

    @staticmethod
    def _name(key: str, data: bytes) -> str:
        # 来源身份与摘要仅放入文件名，让相邻补丁中未改变的归档事实共享 Git 对象。
        return f"{key}-{sha256(key.encode() + data).hexdigest()}.json"

    def save(self, scan: _Archive, key: str) -> None:
        if any(issue["code"].startswith("unreadable-") for issue in scan.issues):
            return
        data = encode([scan.entries, scan.containers, scan.references, scan.issues]) + b"\n"
        write_atomic(self.directory / self._name(key, data), data)


def _scan_archives(
    scans: list[_Archive],
    store: ManifestStore,
    cache: Cache,
    pair: dict,
    scope: dict,
    game_dir: Path | None,
    checkpoint: ScanCheckpoint | None,
) -> None:
    pending = []
    for scan in scans:
        # 清单 ID 固定实际文件，另绑定本次 LCU 归属。资料重读后不沿用缺失资料时的分析。
        key = sha256(
            encode([SCHEMA_VERSION, RULES_REVISION, pair, scope, scan.alias, scan.champions])
        ).hexdigest()
        if not checkpoint or not checkpoint.restore(scan, key):
            pending.append((scan, key))
    size = checkpoint.group_size if checkpoint else max(len(scans), 1)
    with ThreadPoolExecutor(max_workers=store.workers) as pool:
        for start in range(0, len(pending), size):
            group = pending[start : start + size]
            jobs = [pool.submit(a.scan, cache, scope["language"], game_dir) for a, _ in group]
            for (archive, key), job in zip(group, jobs, strict=True):
                job.result()
                if checkpoint:
                    checkpoint.save(archive, key)
            if checkpoint:
                done = len(scans) - len(pending) + start + len(group)
                checkpoint.publish(done, len(scans))
    for scan in scans:
        store.stats.update(scan.stats)


def build_snapshot(
    pair: dict,
    store: ManifestStore,
    scope: dict,
    *,
    game_dir: Path | None = None,
    checkpoint: ScanCheckpoint | None = None,
) -> dict:
    """以两份实际清单重新核验来源。缓存只返回分离的事实，归属始终由当版输入确认。"""
    validate_pair(pair)
    cache = Cache(store.cache)
    with store.open(pair["lcu"]["id"]) as lcu:
        if inspect_build(lcu, "lcu", pair["lcu"]["id"]) != pair["lcu"]["build"]:
            raise ValueError("LCU build changed")
        champions, issues = _catalog(lcu, scope, cache)
    with store.open(pair["game"]["id"]) as game:
        if inspect_build(game, "game", pair["game"]["id"]) != pair["game"]["build"]:
            raise ValueError("GAME build changed")
        scans, available = _archives(game, scope, champions)
        if not available:
            issues.append({"code": "language-unavailable", "language": scope["language"]})
        _scan_archives(scans, store, cache, pair, scope, game_dir, checkpoint)
        for archive in scans:
            issues.extend(archive.issues)

    snapshot = {
        "schemaVersion": SCHEMA_VERSION,
        "rulesRevision": RULES_REVISION,
        "pair": pair,
        "scope": scope,
        "champions": champions,
        "archives": [
            {"path": a.voice.name, "alias": a.alias, "entries": a.entries} for a in scans if a.voice
        ],
        "references": [r for a in scans for r in a.references],
        "containers": [c for a in scans for c in a.containers],
        "issues": issues,
    }
    # 同一归档可能在不同范围内复用。跨包证据须在恢复所有断点后重新核对。
    annotate_bank_copies(snapshot)
    snapshot["coverage"] = measure(snapshot)
    return snapshot
