"""单次更新一个候选批次，不持有 Git 或云端写入权限。"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from . import __version__
from .discovery import DiscoveryError, discover_archive, discover_current
from .library import Library, find_entry, now
from .pairs import (
    READ_ERRORS,
    failure_reason,
    normalize_patch,
    resolve_region,
    select_pair,
    version_key,
)
from .scan import build_snapshot
from .sources import ManifestStore

LOGGER = logging.getLogger(__name__)


def generator_info() -> dict:
    """源码有未提交的改动时不把 HEAD 声称为实际运行的版本。"""
    repo = Path(__file__).resolve().parents[2]
    info = {"version": __version__, "commit": None}
    if not (repo / ".git").exists():
        return info

    def git(*args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=repo, text=True, stderr=subprocess.DEVNULL
        ).strip()

    try:
        if not git("status", "--porcelain", "--", "src", "pyproject.toml", "uv.lock"):
            info["commit"] = git("rev-parse", "HEAD")
    except (OSError, subprocess.CalledProcessError):
        pass
    return info


def refresh(
    library: Library,
    store: ManifestStore,
    scope: dict,
    *,
    patches: list[str] | None = None,
    current: str | None = None,
    region: str | None = None,
    pairs_only: bool = False,
    rebuild: bool = False,
    game_dir: Path | None = None,
) -> list[dict]:
    """每个补丁各自保存状态。重跑时继续未决项，同一已完成来源只复核清单。"""
    if bool(patches) == bool(current):
        raise ValueError("choose an explicit archive batch or one current channel")
    if store.offline and current:
        raise ValueError("current releases require online discovery")
    channel = current or "live"
    region = resolve_region(channel, region)
    index = library.read()
    if index["scope"] is not None and index["scope"] != scope:
        raise ValueError("scope differs from this index; use a separate root")
    if channel == "live" and index["live"] and index["live"][0]["pair"]["region"] != region:
        raise ValueError("live region differs from this index; use a separate root")
    started = now()
    try:
        if current:
            batches = {None: discover_current(channel, region=region)}
        else:
            batches = discover_archive(
                region=region, patches=patches, cache=store.cache, offline=store.offline
            )
    except DiscoveryError as exc:
        results = []
        for patch in dict.fromkeys(patches or [None]):
            gap = {
                "channel": channel,
                "platform": "windows",
                "region": region,
                "patch": normalize_patch(patch) if patch else None,
                "side": exc.side,
                "reason": str(exc),
                "failures": [],
            }
            index = library.gap(index, gap)
            results.append({"gap": gap})
        return results

    generator = generator_info()
    results = []
    for patch, candidates in batches.items():
        with store.pair_session():
            LOGGER.info("Checking %s %s %s", region, channel, patch or "current")
            selected = select_pair(
                candidates, store.open, patch=patch, channel=channel, region=region
            )
            if selected.gap:
                index = library.gap(index, selected.gap)
                results.append({"gap": selected.gap})
                continue

            pair = selected.pair
            previous = index["pbe"]
            if (
                channel == "pbe"
                and previous
                and (
                    version_key(pair["game"]["build"])
                    < version_key(previous["pair"]["game"]["build"])
                )
            ):
                gap = {
                    "channel": channel,
                    "platform": "windows",
                    "region": region,
                    "patch": pair["patch"],
                    "side": "game",
                    "reason": "older PBE candidate",
                    "failures": selected.failures,
                }
                index = library.gap(index, gap)
                results.append({"gap": gap})
                continue
            index = library.accept(
                index,
                pair,
                scope,
                discovered_at=started,
                failures=selected.failures,
                current=bool(current),
            )
            selector = "pbe" if channel == "pbe" else pair["patch"]
            entry = find_entry(index, selector)
            reuse = False
            if (
                not pairs_only
                and not rebuild
                and game_dir is None
                and entry["coverage"]["status"] == "ready"
            ):
                try:
                    library.load(entry)
                    reuse = True
                except (ValueError, OSError):
                    LOGGER.warning("Damaged or missing snapshot, rebuilding %s", selector)
            if not pairs_only and not reuse:
                LOGGER.info("Analyzing %s %s", selector, scope["language"])
                try:
                    snapshot = build_snapshot(pair, store, scope, game_dir=game_dir)
                except READ_ERRORS as exc:
                    index = library.finish(
                        index, pair, None, generator=generator, error=failure_reason(exc)
                    )
                else:
                    index = library.finish(index, pair, snapshot, generator=generator)
                entry = find_entry(index, selector)
            results.append({"entry": entry, "reusedSnapshot": reuse})
    return results
