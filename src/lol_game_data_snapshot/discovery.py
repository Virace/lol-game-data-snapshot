"""从固定历史归档或 Riot 当前投放记录提取分地区候选。"""

from __future__ import annotations

import re
import tarfile
import zlib
from collections.abc import Iterable
from dataclasses import asdict
from hashlib import sha256
from http.client import HTTPException
from io import BytesIO
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from riotmanifest.game.metadata import (
    PATCHLINES_URL,
    VERSION_SET_URL_TEMPLATE,
    fetch_game_data,
    fetch_lcu_data,
)
from riotmanifest.utils.http_client import HttpClientError

from .pairs import (
    MANIFEST_BASE,
    Candidate,
    failure_reason,
    normalize_build,
    normalize_patch,
    resolve_region,
    version_key,
)
from .storage import Cache, write_atomic

ARCHIVE_COMMIT = "6f3882ccb145a6ac5fafee2dd53d241276ff95e4"
ARCHIVE_URL = f"https://codeload.github.com/Morilli/riot-manifests/tar.gz/{ARCHIVE_COMMIT}"
SOURCE_URL = f"https://github.com/Morilli/riot-manifests/blob/{ARCHIVE_COMMIT}"
ARTIFACTS = {"league-client": "lcu", "lol-game-client": "game"}


class DiscoveryError(ValueError):
    def __init__(self, side: str, message: str):
        super().__init__(message)
        self.side = side


def _candidate(url: str, source: str, **fields) -> Candidate:
    match = re.fullmatch(re.escape(MANIFEST_BASE) + r"([0-9A-Fa-f]{16})\.manifest", url)
    if not match:
        raise ValueError("unexpected Riot manifest URL")
    return Candidate(id=match[1], sources=(url, source), **fields)


def discover_current(channel: str = "live", *, region: str | None = None) -> list[Candidate]:
    """使用 patchline 的 Windows GAME version-set 定位同区 LCU。主题版本不参与核验。"""
    region = resolve_region(channel, region)
    result = []
    side = "lcu"
    try:
        for config in fetch_lcu_data().get(channel, {}).values():
            if (
                config["game_version_set"] == region
                and config["game_platform"] == "windows"
                and config["game_artifact_type"] == "lol-game-client"
            ):
                source = f"{PATCHLINES_URL}#{channel}/win/{config['lcu_config_id']}"
                result.append(
                    _candidate(
                        config["url"],
                        source,
                        side=side,
                        build=None,
                        channel=channel,
                        region=region,
                        published=True,
                    )
                )

        side = "game"
        query = urlencode(
            {
                "q[artifact_type_id]": "lol-game-client",
                "q[platform]": "windows",
                "q[published]": "true",
            }
        )
        source = f"{VERSION_SET_URL_TEMPLATE.format(region=region)}?{query}"
        for release in fetch_game_data(region, published=True):
            result.append(
                _candidate(
                    release["url"],
                    source,
                    side=side,
                    build=release["version"],
                    channel=channel,
                    region=region,
                    published=True,
                )
            )
    except (HttpClientError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise DiscoveryError(side, f"Riot {side} discovery failed: {failure_reason(exc)}") from exc
    return result


def _read_archive(raw: bytes, region: str) -> dict[str, list[Candidate]]:
    root = f"riot-manifests-{ARCHIVE_COMMIT}/"
    prefix = f"{root}LoL/{region}/windows/"
    found: dict[str, list[Candidate]] = {}
    with tarfile.open(fileobj=BytesIO(raw), mode="r|gz") as archive:
        if archive.pax_headers.get("comment") != ARCHIVE_COMMIT:
            raise DiscoveryError("both", "archive commit mismatch")
        for member in archive:
            if not member.isfile() or not member.name.startswith(prefix):
                continue
            artifact, _, name = member.name[len(prefix) :].partition("/")
            if artifact not in ARTIFACTS:
                continue
            side = ARTIFACTS[artifact]
            try:
                match = re.fullmatch(r"([0-9.]+)(?:__[0-9]+)?\.txt", name)
                if not match or member.size > 1024:
                    raise ValueError("invalid manifest reference")
                build = normalize_build(match[1])
                patch = build.rsplit(".", 1)[0]
                # 只读取目标目录的短文本，绝不把远程归档路径解包到本机。
                with archive.extractfile(member) as stream:
                    url = stream.read().decode("ascii").strip()
                source = f"{SOURCE_URL}/{member.name[len(root) :]}"
                item = _candidate(url, source, side=side, build=build, region=region)
            except ValueError as exc:
                raise DiscoveryError(side, f"invalid {side} archive record") from exc
            found.setdefault(patch, []).append(item)
    return found


def _archive_index(raw: bytes, region: str, cache: Path | None) -> dict[str, list[Candidate]]:
    if cache is None:
        return _read_archive(raw, region)
    # 一次遍历包含所有地区的 tar；换补丁时沿用同一份短引用索引。
    store = Cache(cache)
    key = [ARCHIVE_COMMIT, sha256(raw).hexdigest(), region]
    saved = store.get("discovery", key)
    if saved is not None:
        return {patch: [Candidate(**entry) for entry in group] for patch, group in saved.items()}
    found = _read_archive(raw, region)
    store.put("discovery", key, {p: [asdict(c) for c in group] for p, group in found.items()})
    return found


def discover_archive(
    *,
    region: str = "NA1",
    patches: Iterable[str] | None = None,
    cache: Path | None = None,
    offline: bool = False,
) -> dict[str, list[Candidate]]:
    """固定提交只下载一次。显式请求但未收录的补丁保留空候选，供登记缺口。"""
    region = resolve_region("live", region)
    wanted = {normalize_patch(patch) for patch in patches} if patches is not None else None
    path = cache / f"riot-manifests-{ARCHIVE_COMMIT}.tar.gz" if cache else None
    found = None
    try:
        if path and path.is_file():
            try:
                found = _archive_index(path.read_bytes(), region, cache)
            except (DiscoveryError, EOFError, tarfile.TarError, zlib.error):
                if offline:
                    raise
        if found is None:
            if offline:
                raise DiscoveryError("both", "offline: archive not cached")
            request = Request(ARCHIVE_URL, headers={"User-Agent": "lol-game-data-snapshot"})
            with urlopen(request, timeout=90) as response:
                raw = response.read()
            found = _archive_index(raw, region, cache)
            if path:
                write_atomic(path, raw)
        keys = found.keys() if wanted is None else wanted
        return {patch: found.get(patch, []) for patch in sorted(keys, key=version_key)}
    except (OSError, EOFError, HTTPException, tarfile.TarError, zlib.error) as exc:
        raise DiscoveryError("both", f"archive discovery failed: {failure_reason(exc)}") from exc
