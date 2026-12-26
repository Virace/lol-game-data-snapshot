"""GitHub Actions 的正式服批次。一次只持有一个补丁的临时库和相邻比较所需的资料。"""

from __future__ import annotations

import logging
import os
import shutil
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path

from history_git import History

from lol_game_data_snapshot.compare import compare_snapshots
from lol_game_data_snapshot.discovery import (
    ARCHIVE_COMMIT,
    DiscoveryError,
    discover_archive,
    discover_current,
)
from lol_game_data_snapshot.library import Library, find_entry, now
from lol_game_data_snapshot.pairs import normalize_patch, select_pair, version_key
from lol_game_data_snapshot.records import export_records, pack_records
from lol_game_data_snapshot.refresh import refresh
from lol_game_data_snapshot.scan import ScanCheckpoint
from lol_game_data_snapshot.snapshot import pack, scope_for, unpack
from lol_game_data_snapshot.sources import ManifestStore
from lol_game_data_snapshot.storage import RULES_REVISION, SCHEMA_VERSION, write_atomic, write_json

SCOPE = scope_for("zh_CN")
SOURCE = [ARCHIVE_COMMIT, SCHEMA_VERSION, RULES_REVISION]
MAX_ATTEMPTS = 3
MIB = 1 << 20
LOGGER = logging.getLogger("history")


class Paused(Exception):
    """已写入持久断点，可交给新的 runner。"""


def watch_disk(scratch: Path, stop: threading.Event) -> None:
    minimum = shutil.disk_usage(scratch).free
    while not stop.wait(1):
        minimum = min(minimum, shutil.disk_usage(scratch).free)
    summary(f"\nMinimum free disk (1 s samples): {minimum // MIB} MiB.")


def preview(history: History, cache: Path) -> None:
    """PBE 仅在本次运行与正式服基线对比，禁止写入正式服分支。"""
    index = history.index
    if index is None:
        raise ValueError("missing live baseline")
    entry = find_entry(index, "latest")
    if entry["stale"]:
        raise ValueError("stale live baseline")
    if "snapshot" not in entry:
        raise ValueError(
            f"latest live snapshot {entry['pair']['patch']}: {entry['coverage']['status']}"
        )
    if entry["rulesRevision"] != RULES_REVISION:
        raise ValueError("live baseline uses different rules; run live before PBE")
    live = history.snapshot(entry)
    lib = Library(history.root / "preview")
    write_json(lib.path, {**index, "live": [entry], "gaps": []})
    write_atomic(lib.object_path(entry), pack(live))
    (result,) = refresh(lib, ManifestStore(cache), SCOPE, current="pbe")
    if "gap" in result or "error" in result:
        raise ValueError("PBE discovery failed")
    current = lib.load(result["entry"])
    lib.verify()
    report = compare_snapshots(live, current, summary_only=True)
    # 预览产物只含两个经验证的端点和目录，不包含工作库、缓存或客户端资源。
    shutil.copytree(lib.site, Path(os.environ["RUNNER_TEMP"]) / "audio-preview" / "site")
    summary(f"Live {entry['pair']['patch']} → PBE {current['pair']['patch']}")
    summary(f"\nCoverage `{current['coverage']}`")
    summary(f"\nComparison `{report['summary']}`")


def candidates(cache: Path, first: str, last: str) -> list[str]:
    low, high = version_key(normalize_patch(first)), version_key(normalize_patch(last))
    retries = iter((4, 12))
    while True:
        try:
            archive = discover_archive(cache=cache)
            break
        except DiscoveryError as exc:
            delay = next(retries, None)
            if not exc.__cause__ or delay is None:
                raise
            LOGGER.warning("Retrying archive after %d s", delay)
            time.sleep(delay)
    patches = [patch for patch in archive if version_key("10.11") <= version_key(patch)]
    if first not in patches or last not in patches or low > high:
        raise ValueError("expected two ordered endpoints in the pinned NA1 archive")
    return patches


def queue(history: History, patches: list[str], *, pairs_only: bool) -> list[str]:
    """先恢复中断项，再做新版本，最后有限重试缺口和传输失败。"""
    rows = history.progress["patches"]
    running, pending, retry = [], [], []
    live = history.index["live"] if history.index is not None else []
    by_patch = {e["pair"]["patch"]: e for e in live}
    revisions = history.read("revisions.json")
    for patch in patches:
        row = rows.get(patch, {})
        entry = by_patch.get(patch)
        # 归档和选版格式不变时，只需重做语音分析。
        if pairs_only and entry and not entry["stale"] and row.get("source", [])[:2] == SOURCE[:2]:
            continue
        if row.get("source") != SOURCE:
            pending.append(patch)
            continue
        if row["status"] == "running":
            running.append(patch)
        elif row.get("retry"):
            if row["attempts"] < MAX_ATTEMPTS:
                retry.append(patch)
        elif row["status"] == "pending":
            pending.append(patch)
        elif row["status"] in {"ready", "partial"}:
            if entry and entry["rulesRevision"] != RULES_REVISION:
                pending.append(patch)
                continue
            revision = revisions.get(patch, {})
            if (
                not entry
                or entry["stale"]
                or entry["scope"] != SCOPE
                or entry["coverage"]["status"] != row["status"]
                or entry["snapshot"]["sha256"] != revision.get("sha256")
                or not revision.get("commit")
            ):
                raise ValueError(f"inconsistent checkpoint for {patch}")
    return running + pending + retry


def unchanged_live(
    history: History, current: list, patch: str, *, pairs_only: bool = False
) -> bool:
    if history.index is None:
        return False
    entry = next((e for e in history.index["live"] if e["pair"]["patch"] == patch), None)
    return bool(
        entry
        and (pairs_only or "snapshot" in entry)
        and not entry["stale"]
        and (pairs_only or entry["rulesRevision"] == RULES_REVISION)
        and entry["scope"] == SCOPE
        and (pairs_only or not history.progress["patches"][patch].get("retry"))
        and all(
            {c.id for c in current if c.side == side} == {entry["pair"][side]["id"]}
            for side in ("game", "lcu")
        )
        and all(not c.build or c.build == entry["pair"][c.side]["build"] for c in current)
    )


def refresh_live_pairs(history: History, cache: Path) -> None:
    """只处理当前投放。固定历史归档可能还没有这个补丁。"""
    index = history.index
    if not index or not index["live"] or index["live"][-1]["pair"]["region"] != "NA1":
        raise ValueError("missing NA1 live history")
    started = now()
    current = discover_current()
    builds = [c.patch for c in current if c.side == "game" and c.patch]
    if not builds:
        raise ValueError("missing current GAME patch")
    patch = max(builds, key=version_key)
    if version_key(patch) < version_key(index["live"][-1]["pair"]["patch"]):
        raise ValueError("refusing an older current patch")
    if unchanged_live(history, current, patch, pairs_only=True):
        summary(f"Current verified live pair {patch} is unchanged.")
        return

    store = ManifestStore(cache)
    with store.pair_session():
        result = select_pair(current, store.open, patch=patch)
    lib = Library(history.root / "library")
    write_json(lib.path, index)
    if result.gap:
        updated = lib.gap(index, result.gap)
        row = {"status": "gap", "reason": result.gap["reason"], "retry": True}
        print(f"::warning::{patch} {result.gap['side']} {row['reason']}")
    else:
        updated = lib.accept(
            index,
            result.pair,
            SCOPE,
            discovered_at=started,
            failures=result.failures,
            current=True,
            pairs_only=True,
        )
        row = {"status": find_entry(updated, patch)["coverage"]["status"], "retry": False}
    row = {
        **row,
        "source": SOURCE,
        "run": os.environ["GITHUB_RUN_ID"],
        "started": started,
        "attempts": 0,
    }
    history.record_progress(updated, patch, row, pairs_only=True)
    history.save(updated, f"chore(state): 核验当前正式服 {patch} 清单对")
    summary(f"Live {patch}: {row['status']}. Manifest reads: {dict(store.stats)}")


def refresh_timeline(
    history: History, index: dict, snapshot: dict, patches: list[str], *, unchanged: bool = False
) -> None:
    """仅重算和本次数据相连的区间，未采集的补丁不能被相邻采样掩盖。"""
    patch = snapshot["pair"]["patch"]
    intervals = history.read("timeline.json")
    ordered = sorted(set(patches) | {e["pair"]["patch"] for e in index["live"]}, key=version_key)
    pos = ordered.index(patch)
    for i in (pos - 1, pos):
        if i < 0 or i + 1 >= len(ordered):
            continue
        left, right = ordered[i : i + 2]
        key = f"{left}..{right}"
        if unchanged and key in intervals:
            continue
        intervals.pop(key, None)
        adjacent = right if left == patch else left
        entry = next((e for e in index["live"] if e["pair"]["patch"] == adjacent), None)
        if (
            not entry
            or "snapshot" not in entry
            or entry["stale"]
            or entry["rulesRevision"] != snapshot["rulesRevision"]
        ):
            continue
        other = history.snapshot(entry)
        before, after = (snapshot, other) if left == patch else (other, snapshot)
        report = compare_snapshots(before, after, summary_only=True)
        intervals[key] = report
        LOGGER.info("%s %s %s", key, report["status"], report["summary"]["originals"])
    write_json(history.state / "timeline.json", intervals)


def publish_snapshot(
    history: History, lib: Library, entry: dict, row: dict, patches: list[str]
) -> str:
    patch = entry["pair"]["patch"]
    folder = history.root / "records"
    snapshot = lib.load(entry)
    export_records(snapshot, folder)
    # 重建后与压缩包地址、完整清单、统计、采集范围逐一核对，再允许推送。
    data, _ = pack_records(folder)
    unpack(data, entry)
    problems = Counter(issue["code"] for issue in snapshot["issues"])
    row["issues"] = dict(problems)
    row["bytes"] = entry["snapshot"]["bytes"]
    row["jsonlBytes"] = sum(f.stat().st_size for f in folder.rglob("*") if f.is_file())
    # 已读到真实字节的非皮肤 BIN 等格式问题持续保留，重传相同文件无法补齐。
    row["retry"] = any(
        (issue["code"].startswith("unreadable-") or issue["code"] == "catalog-read-failed")
        and issue.get("reason") not in {"FormatError", "KeyError"}
        for issue in snapshot["issues"]
    )
    LOGGER.info("coverage %s", entry["coverage"])
    LOGGER.info("issues %s", problems)
    LOGGER.info("package %d B, JSONL tree %d B", row["bytes"], row["jsonlBytes"])
    revisions = history.read("revisions.json")
    digest = entry["snapshot"]["sha256"]
    if revisions.get(patch, {}).get("sha256") == digest:
        # 过期时相邻区间已被撤下，重试拿回同一包也要补齐缺失的区间。
        refresh_timeline(history, lib.read(), snapshot, patches, unchanged=True)
        return ""
    commit = history.commit(folder, history.data_head, f"chore(data): 保存 {patch} 中文语音快照")
    revisions[patch] = {
        "commit": commit,
        "sha256": digest,
        "generator": entry["generator"],
        "revision": entry["dataRevision"],
    }
    write_json(history.state / "revisions.json", revisions)
    refresh_timeline(history, lib.read(), snapshot, patches)
    LOGGER.info("data %s at %s", patch, commit)
    return commit


def process(
    history: History,
    cache: Path,
    patches: list[str],
    patch: str,
    *,
    task: str,
    pause: bool,
    deadline: float,
    started: float,
) -> dict:
    lib = Library(history.root / "library")
    if history.index is not None:
        write_json(lib.path, history.index)
    rows = history.progress["patches"]
    old = rows.get(patch, {})
    attempts = old.get("attempts", 0) if old.get("source") == SOURCE else 0
    row = {
        "status": "running",
        "attempts": attempts,
        "source": SOURCE,
        "run": os.environ["GITHUB_RUN_ID"],
        "started": now(),
    }
    checkpoint_dir = history.state / "inflight" / patch

    def save_group(done: int, count: int) -> None:
        LOGGER.info(
            "%s %d/%d archives after %.1f s", patch, done, count, time.monotonic() - started
        )
        if done == count:
            return
        row["archives"] = [done, count]
        rows[patch] = row
        history.save(lib.read(), f"chore(state): 保存 {patch} 扫描断点 {done}/{count}")
        if pause or time.monotonic() >= deadline:
            raise Paused

    store = ManifestStore(cache)
    (result,) = refresh(
        lib,
        store,
        SCOPE,
        patches=[patch] if task != "live" else None,
        current="live" if task == "live" else None,
        pairs_only=task == "discover",
        rebuild=task == "retry",
        checkpoint=ScanCheckpoint(checkpoint_dir, save_group),
    )
    index = lib.read()
    data = ""
    row.pop("archives", None)
    row.update(
        attempts=attempts + 1,
        resumed=store.stats["resumedArchives"],
        reused=store.stats["reusedContainers"],
        retry=False,
    )
    if "gap" in result or "error" in result:
        reason = result["gap"]["reason"] if "gap" in result else result["error"]
        row.update(status="gap" if "gap" in result else "failed", reason=reason, retry=True)
    else:
        entry = result["entry"]
        if entry["pair"]["patch"] != patch:
            raise ValueError("current patch changed during discovery")
        row["status"] = entry["coverage"]["status"]
        if "snapshot" in entry and task != "discover":
            data = publish_snapshot(history, lib, entry, row, patches)
        elif row["status"] == "failed":
            row.update(reason=entry.get("error", "no readable containers"), retry=True)
        elif row["status"] == "pending":
            row["attempts"] = 0
    if checkpoint_dir.exists() and (not row["retry"] or row["attempts"] >= MAX_ATTEMPTS):
        shutil.rmtree(checkpoint_dir)
    row["seconds"] = round(time.monotonic() - started, 1)
    history.record_progress(index, patch, row, pairs_only=task == "discover")
    history.save(index, f"chore(state): 登记 {patch} {row['status']} 及相邻比较", data)
    return row


def clean_cache(cache: Path) -> None:
    """清单和目录不跨补丁。限制可复用的分析结果占用，Git 和临时库另随补丁退出。"""
    for name in ("manifests", "catalog"):
        path = cache / name
        if path.exists():
            shutil.rmtree(path)
    facts = [(p.stat().st_mtime_ns, p) for p in cache.rglob("*.json.gz")]
    total = 0
    for _, path in sorted(facts, reverse=True):
        total += path.stat().st_size
        if total > 256 * MIB:
            path.unlink()


def summary(message: str) -> None:
    LOGGER.info("%s", message)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as stream:
        print(message, file=stream)


def run() -> bool:
    task = os.environ["HISTORY_TASK"]
    first, last = os.environ["FIRST"], os.environ["LAST"]
    batch = int(os.environ["BATCH_SIZE"])
    tasks = {"backfill", "retry", "discover", "live", "pbe", "live-pairs"}
    if not 1 <= batch <= 156 or task not in tasks:
        raise ValueError("invalid batch or task")
    if task == "retry" and first != last:
        raise ValueError("explicit retry requires a single patch")
    scratch = Path(os.environ["RUNNER_TEMP"])
    cache = scratch / "history-facts"
    remote = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}.git"
    start = time.monotonic()
    if task == "live-pairs":
        with tempfile.TemporaryDirectory(prefix="pairs-", dir=scratch) as path:
            root = Path(path)
            refresh_live_pairs(History(root, remote, state_only=True), root / "cache")
        return False
    if task == "pbe":
        with tempfile.TemporaryDirectory(prefix="preview-", dir=scratch) as path:
            try:
                preview(History(Path(path), remote), cache)
            finally:
                clean_cache(cache)
        summary(f"\nElapsed {time.monotonic() - start:.1f} s.")
        return False
    deadline = start + 4 * 3600
    patches = candidates(cache, first, last)
    selected = patches[patches.index(first) : patches.index(last) + 1]
    if task == "live":
        current = discover_current()
        selected = [max((c.patch for c in current if c.side == "game"), key=version_key)]
    summary(
        "| Patch | Status | Seconds | Package (MiB) | Resumed WAD | Reused containers | Free before → after (MiB) |"
    )
    summary("|---|---|---:|---:|---:|---:|---:|")
    tried = set()
    failures = 0
    more = False
    for _ in range(batch):
        started = time.monotonic()
        free = shutil.disk_usage(scratch).free // MIB
        if free < 2048:
            raise RuntimeError("less than 2 GiB free before starting a patch")
        with tempfile.TemporaryDirectory(prefix="history-", dir=scratch) as path:
            history = History(Path(path), remote)
            history.progress["candidates"] = patches
            if task == "live" and unchanged_live(history, current, selected[0]):
                summary(f"\nCurrent verified live pair {selected[0]} is unchanged.")
                return False
            if task in {"retry", "live"}:
                todo = selected
            else:
                todo = queue(history, selected, pairs_only=task == "discover")
            patch = next((p for p in todo if p not in tried), None)
            if not patch:
                break
            tried.add(patch)
            try:
                row = process(
                    history,
                    cache,
                    patches,
                    patch,
                    task=task,
                    pause=os.environ["PAUSE"] == "true",
                    deadline=deadline,
                    started=started,
                )
            except Paused:
                summary(f"| {patch} | paused | {time.monotonic() - started:.1f} | | | | |")
                return True
            finally:
                clean_cache(cache)
            more = task not in {"retry", "live"} and bool(
                queue(history, selected, pairs_only=task == "discover")
            )
        after = shutil.disk_usage(scratch).free // MIB
        seconds = time.monotonic() - started
        summary(
            f"| {patch} | {row['status']} | {seconds:.1f} | {row.get('bytes', 0) / MIB:.2f} | "
            f"{row['resumed']} | {row['reused']} | {free} → {after} |"
        )
        if row["status"] not in {"ready", "pending"}:
            print(f"::warning::{patch} {row['status']} {row.get('reason', row.get('issues'))}")
        failures = failures + 1 if row["status"] in {"failed", "gap"} else 0
        if failures >= MAX_ATTEMPTS:
            raise RuntimeError("three consecutive source failures, pause backfill")
        if not more or time.monotonic() + seconds >= deadline:
            break
    summary(f"\nElapsed {time.monotonic() - start:.1f} s. More work: {more}.")
    return more


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if os.environ.get("GITHUB_ACTIONS") != "true":
        raise SystemExit("Run with the GitHub Actions history workflow")
    stop = threading.Event()
    watcher = threading.Thread(target=watch_disk, args=(Path(os.environ["RUNNER_TEMP"]), stop))
    watcher.start()
    try:
        more = run()
    finally:
        stop.set()
        watcher.join()
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"more={str(more).lower()}", file=output)
