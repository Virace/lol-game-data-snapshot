"""本地发布目录。正式服按补丁寻址，PBE 只有一个可变指针。"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

from .pairs import normalize_patch, validate_pair, version_key
from .snapshot import DIGEST, descriptor, pack, scope_for, unpack, validate_rules
from .storage import RULES_REVISION, SCHEMA_VERSION, encode, write_atomic, write_json

PREFIX = "/audio-data/v1/"
AVAILABLE = {"ready", "partial"}


class RetainedEntryError(ValueError):
    """当前补丁不能替换已有条目，允许继续处理批次中其他补丁。"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def entries(index: dict) -> Iterator[dict]:
    yield from index["live"]
    if index["pbe"] is not None:
        yield index["pbe"]


def versions_for(index: dict) -> dict:
    """从已核验的目录提取选版数据。三字段无法标注过期，旧对只留在完整目录。"""

    def row(item: dict) -> dict:
        pair = item["pair"]
        return {"patch": pair["patch"], "gameId": pair["game"]["id"], "lcuId": pair["lcu"]["id"]}

    pbe = index["pbe"]
    return {
        "live": [row(item) for item in index["live"] if not item["stale"]],
        "pbe": row(pbe) if pbe is not None and not pbe["stale"] else None,
    }


def read_versions(path: Path, index: dict) -> bytes:
    """核对实际交付文件，返回同一次读取的字节供 HTTP 响应使用。"""
    data = path.read_bytes()
    if json.loads(data.decode("utf-8")) != versions_for(index):
        raise ValueError("versions.json disagrees with index.json")
    return data


def find_entry(index: dict, selector: str) -> dict:
    if selector == "pbe":
        item = index["pbe"]
    elif selector == "latest":
        item = index["live"][-1] if index["live"] else None
    else:
        patch = normalize_patch(selector)
        item = next((e for e in index["live"] if e["pair"]["patch"] == patch), None)
    if not item:
        raise ValueError(f"no verified pair for {selector}")
    return item


def validate_index(index: dict) -> None:
    if (
        type(index["schemaVersion"]) is not int
        or index["schemaVersion"] != SCHEMA_VERSION
        or type(index["revision"]) is not int
        or index["revision"] < 0
        or not isinstance(index["live"], list)
        or not isinstance(index["gaps"], list)
        or (index["pbe"] is not None and not isinstance(index["pbe"], dict))
    ):
        raise ValueError("unsupported or invalid index")
    scope = index["scope"]
    if scope is not None and scope != scope_for(scope["language"], scope["aliases"]):
        raise ValueError("invalid index scope")
    last = None
    region = None
    for item in entries(index):
        pair = item["pair"]
        validate_pair(pair)
        if (item is index["pbe"]) != (pair["channel"] == "pbe"):
            raise ValueError("channel mismatch")
        if pair["channel"] == "live":
            patch = version_key(pair["patch"])
            if last is not None and (patch <= last or region != pair["region"]):
                raise ValueError("expected one live region in ascending patch order")
            last, region = patch, pair["region"]
        if (
            item["scope"] != scope
            or scope is None
            or item["verification"] != "verified"
            or not item["discoveredAt"]
            or not item["verifiedAt"]
            or type(item["stale"]) is not bool
        ):
            raise ValueError("invalid pair verification or scope")
        validate_rules(item["rulesRevision"])
        status = item["coverage"]["status"]
        if status not in AVAILABLE | {"pending", "unavailable", "failed"}:
            raise ValueError("invalid analysis status")
        if (status in AVAILABLE) != ("snapshot" in item):
            raise ValueError("snapshot and analysis status disagree")
        if "snapshot" in item:
            obj = item["snapshot"]
            digest = obj["sha256"]
            if (
                not DIGEST.fullmatch(digest)
                or type(item["dataRevision"]) is not int
                or not 0 < item["dataRevision"] <= index["revision"]
                or type(obj["bytes"]) is not int
                or obj["bytes"] <= 0
                or obj["url"] != f"{PREFIX}snapshots/{digest}/{scope['language']}.json.gz"
                or type(obj["schemaVersion"]) is not int
                or obj["schemaVersion"] != SCHEMA_VERSION
                or type(obj["rulesRevision"]) is not int
                or obj["rulesRevision"] != item["rulesRevision"]
            ):
                raise ValueError("invalid snapshot descriptor")


def read_index(path: Path) -> dict:
    index = json.loads(path.read_bytes())
    validate_index(index)
    return index


@contextmanager
def _lock(path: Path) -> Iterator[None]:
    # 锁只覆盖最后的比较和切换。进程退出由操作系统释放，无需按文件时间猜测死锁。
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt

            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        yield


class Library:
    def __init__(self, root: Path):
        self.root = root
        self.site = root / "site"
        self.path = self.site / PREFIX.lstrip("/") / "index.json"
        self.versions_path = self.path.with_name("versions.json")
        self.previous = root / "previous-index.json"

    def read(self) -> dict:
        return read_index(self.path)

    def read_or_empty(self) -> dict:
        """只有首次写入可以从空目录开始。"""
        try:
            return self.read()
        except FileNotFoundError:
            return {
                "schemaVersion": SCHEMA_VERSION,
                "revision": 0,
                "scope": None,
                "live": [],
                "pbe": None,
                "gaps": [],
            }

    def load(self, item: dict) -> dict:
        if "snapshot" not in item:
            raise ValueError(f"snapshot {item['pair']['patch']}: {item['coverage']['status']}")
        return unpack(self.object_path(item).read_bytes(), item)

    def object_path(self, item: dict) -> Path:
        digest = item["snapshot"]["sha256"]
        language = item["scope"]["language"]
        if not DIGEST.fullmatch(digest) or scope_for(language)["language"] != language:
            raise ValueError("invalid object path")
        return self.path.parent / "snapshots" / digest / f"{language}.json.gz"

    def _verify_packages(self, index: dict) -> None:
        for item in entries(index):
            if "snapshot" in item:
                self.load(item)

    def verify(self) -> dict:
        index = self.read()
        read_versions(self.versions_path, index)
        self._verify_packages(index)
        return index

    def _write_versions(self, index: dict) -> dict:
        versions = versions_for(index)
        data = encode(versions) + b"\n"
        if not self.versions_path.is_file() or self.versions_path.read_bytes() != data:
            write_atomic(self.versions_path, data)
        return versions

    def rebuild_versions(self) -> dict:
        """只读取已有目录，离线补建选版文件，不改变目录修订和回滚点。"""
        if not self.path.is_file():
            raise ValueError("no index to build versions.json from")
        with _lock(self.root / "index.lock"):
            return self._write_versions(self.read())

    def _write_index(self, index: dict) -> None:
        # 两个文件在同一写锁内分别原子替换。完整目录始终是重建依据。
        write_json(self.path, index)
        self._write_versions(index)

    def _save(
        self, old: dict, new: dict, *, backup: bool = True, record: dict | None = None
    ) -> dict:
        new["revision"] = old["revision"] + 1
        validate_index(new)
        with _lock(self.root / "index.lock"):
            if self.read_or_empty() != old:
                raise ValueError(
                    "index changed while this job was running; retry with a fresh index"
                )
            if backup and old["revision"]:
                write_json(self.previous, old)
            if record and record["pair"]["channel"] == "live":
                pair = record["pair"]
                revision = record["dataRevision"]
                folder = self.root / "history" / pair["region"] / pair["patch"]
                path = folder / f"{revision}.json"
                if path.exists() and json.loads(path.read_bytes()) != record:
                    raise ValueError("data revision already exists")
                write_json(path, record)
            self._write_index(new)
        return new

    def rollback(self) -> dict:
        """当前目录截断或丢包时也可恢复，坏目录不能覆盖可用备份。"""
        with _lock(self.root / "index.lock"):
            previous = read_index(self.previous)
            self._verify_packages(previous)
            revision = previous["revision"]
            try:
                current = self.read()
                revision = max(revision, current["revision"])
                self._verify_packages(current)
            except (ValueError, LookupError, TypeError, AttributeError, FileNotFoundError):
                current = None
            if not current or not current["revision"]:
                # 当前目录缺失时，避免后续重用已经登记过的正式服修订号。
                for path in (self.root / "history").glob("*/*/*.json"):
                    if path.stem.isdecimal():
                        revision = max(revision, int(path.stem))
            previous["revision"] = revision + 1
            self._write_index(previous)
            if current and current["revision"]:
                write_json(self.previous, current)
            return previous

    def gap(self, old: dict, gap: dict) -> dict:
        """未配齐时只记录新失败。PBE 原指针和原核验时间仍属于上一对。"""
        new = deepcopy(old)
        new["gaps"] = [g for g in old["gaps"] if not _same_slot(g, gap)]
        new["gaps"].append({**gap, "checkedAt": now()})
        for item in entries(new):
            if _same_slot(item["pair"], gap):
                item["stale"] = True
        return self._save(old, new)

    def accept(
        self,
        old: dict,
        pair: dict,
        scope: dict,
        *,
        discovered_at: str,
        failures: list,
        current: bool = False,
        pairs_only: bool = False,
    ) -> dict:
        """先登记可打开的清单对，未完成分析的新来源不能挂载旧地址。"""
        validate_pair(pair)
        if old["scope"] is not None and old["scope"] != scope:
            raise ValueError("scope differs from this index; use a separate root")
        new = deepcopy(old)
        new["scope"] = scope
        new["gaps"] = [
            g
            for g in old["gaps"]
            if not _same_slot(g, pair)
            and not (current and g["patch"] is None and pair["region"] == g["region"])
        ]
        previous = next((e for e in entries(old) if _same_slot(e["pair"], pair)), None)
        if previous and pair["channel"] == "live" and _older_build(pair, previous["pair"]):
            raise RetainedEntryError("refusing to replace a verified patch with an older build")
        # 选版只核验清单。分析规则升级不能让同一对已交付的快照从目录消失。
        reusable = previous and (pairs_only or previous["rulesRevision"] == RULES_REVISION)
        # 当前投放与归档可指向同一对。保留快照内的来源证据，避免仅 URL 变化就摘掉包。
        if (
            (current or pairs_only)
            and reusable
            and "snapshot" in previous
            and pair["channel"] == "live"
            and all(
                pair[side][key] == previous["pair"][side][key]
                for side in ("game", "lcu")
                for key in ("id", "build")
            )
        ):
            pair = previous["pair"]
        same = reusable and previous["pair"] == pair
        item = (
            deepcopy(previous)
            if same
            else {
                "pair": pair,
                "scope": scope,
                "rulesRevision": RULES_REVISION,
                "discoveredAt": discovered_at,
                "coverage": {"status": "pending"},
            }
        )
        item.update(verifiedAt=now(), verification="verified", stale=False, failures=failures)
        if pair["channel"] == "pbe":
            new["pbe"] = item
        else:
            new["live"] = [e for e in new["live"] if not _same_slot(e["pair"], pair)] + [item]
            new["live"].sort(key=lambda e: version_key(e["pair"]["patch"]))
        return self._save(old, new, backup=not same)

    def finish(
        self,
        old: dict,
        pair: dict,
        snapshot: dict | None,
        *,
        generator: dict,
        error: str | None = None,
    ) -> dict:
        new = deepcopy(old)
        item = find_entry(new, "pbe" if pair["channel"] == "pbe" else pair["patch"])
        if item["pair"] != pair or item["rulesRevision"] != RULES_REVISION:
            raise ValueError("job no longer belongs to this pair")
        if item["coverage"]["status"] == "ready" and (
            snapshot is None or snapshot["coverage"]["status"] != "ready"
        ):
            reason = error or (snapshot["coverage"]["status"] if snapshot else "failed")
            raise RetainedEntryError(f"keeping ready snapshot after incomplete rescan ({reason})")
        prior = item.pop("snapshot", None)
        item.pop("error", None)
        item.pop("issues", None)
        if snapshot is None:
            item["coverage"] = {"status": "failed"}
            item["error"] = error or "analysis failed"
        else:
            if (
                snapshot["pair"] != pair
                or snapshot["scope"] != item["scope"]
                or snapshot["rulesRevision"] != item["rulesRevision"]
            ):
                raise ValueError("unexpected analysis source")
            item["coverage"] = snapshot["coverage"]
            if item["coverage"]["status"] in AVAILABLE:
                data = pack(snapshot)
                item["snapshot"] = descriptor(
                    data, item["scope"]["language"], item["rulesRevision"]
                )
                path = self.object_path(item)
                if not path.exists() or path.read_bytes() != data:
                    write_atomic(path, data)
                self.load(item)
            else:
                item["issues"] = sorted(snapshot["issues"], key=encode)
        if prior and prior == item.get("snapshot"):
            return old
        if prior and "snapshot" not in item:
            raise RetainedEntryError("keeping previous snapshot after failed rescan")
        item["generator"] = generator
        item["dataRevision"] = old["revision"] + 1
        return self._save(old, new, backup=bool(prior), record=item if "snapshot" in item else None)


def _same_slot(left: dict, right: dict) -> bool:
    return (
        left["channel"] == right["channel"]
        and left["region"] == right["region"]
        and (left["channel"] == "pbe" or left["patch"] == right["patch"])
    )


def _older_build(new: dict, old: dict) -> bool:
    game, prior = version_key(new["game"]["build"]), version_key(old["game"]["build"])
    if game != prior:
        return game < prior

    # LCU 完整构建一致优先，其次按数字比较修订。
    def rank(pair: dict) -> tuple:
        return pair["game"]["build"] == pair["lcu"]["build"], version_key(pair["lcu"]["build"])

    return rank(new) < rank(old)
