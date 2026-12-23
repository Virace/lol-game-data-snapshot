"""独立核验两个 Windows 清单，按地区证据选择一个可打开的补丁。"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from http.client import HTTPException
from typing import Any

from riotmanifest import Manifest, ManifestError
from riotmanifest.game import LeagueManifestError, LeagueManifestInspector

ManifestOpener = Callable[[str], AbstractContextManager[Manifest]]
MANIFEST_BASE = "https://lol.secure.dyn.riotcdn.net/channels/public/releases/"
PLATFORM = "windows"
SIDES = ("game", "lcu")
READ_ERRORS = (ManifestError, LeagueManifestError, ValueError, OSError, RuntimeError, HTTPException)


class PairError(ValueError):
    """允许写入公开缺口清单的受控原因，不接收外部异常的原始文本。"""


def failure_reason(exc: Exception) -> str:
    if isinstance(exc, PairError):
        return str(exc)
    kind = type(exc).__name__
    # 网络或文件异常的原文可能带本机路径、签名地址和请求参数。
    if isinstance(exc, ManifestError) and re.fullmatch(r"[a-zA-Z0-9_]+", exc.code):
        return f"{kind}: {exc.code}"
    code = getattr(exc, "code", None) or getattr(exc, "status", None) or getattr(exc, "errno", None)
    return f"{kind}: {code}" if isinstance(code, int) else kind


def normalize_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-fA-F]{16}", value):
        raise ValueError("expected a 16-digit hexadecimal manifest ID")
    return value.upper()


def normalize_patch(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+", value):
        raise ValueError("expected a major.minor patch")
    return ".".join(str(int(part)) for part in value.split("."))


def normalize_build(value: str) -> str:
    """LCU 四段版本的末段固定占四位，例如 16.24.847.876 对应 16.24.8470876。"""
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]+(?:\.[0-9]+){2}(?:\.[0-9]{1,4})?", value
    ):
        raise ValueError("expected a numeric build")
    major, minor, build, *revision = value.split(".")
    if revision:
        build += revision[0].zfill(4)
    return f"{int(major)}.{int(minor)}.{int(build)}"


def resolve_region(channel: str, region: str | None) -> str:
    if channel not in ("live", "pbe"):
        raise ValueError("expected live or pbe")
    if region is None:
        return "PBE1" if channel == "pbe" else "NA1"
    if not isinstance(region, str) or not re.fullmatch(r"[a-zA-Z0-9]+", region):
        raise ValueError("invalid region")
    region = region.upper()
    if (channel == "pbe" and region != "PBE1") or (channel == "live" and region.startswith("PBE")):
        raise ValueError("channel and region disagree")
    return region


@dataclass(frozen=True)
class Candidate:
    """build 是待核实的来源声明。published 仅表示同区的 Riot 当前投放证据。"""

    side: str
    id: str
    build: str | None
    sources: tuple[str, ...]
    channel: str = "live"
    region: str = "NA1"
    platform: str = PLATFORM
    published: bool = False

    def __post_init__(self) -> None:
        if self.side not in SIDES:
            raise ValueError("expected game or lcu")
        object.__setattr__(self, "id", normalize_id(self.id))
        if self.build is not None:
            object.__setattr__(self, "build", normalize_build(self.build))
        if (
            not isinstance(self.sources, (tuple, list))
            or not self.sources
            or not all(isinstance(item, str) and item.strip() for item in self.sources)
        ):
            raise ValueError("missing manifest sources")
        object.__setattr__(self, "sources", tuple(sorted(set(self.sources))))

    @property
    def patch(self) -> str | None:
        return self.build.rsplit(".", 1)[0] if self.build else None


@dataclass(frozen=True)
class PairResult:
    pair: dict[str, Any] | None
    gap: dict[str, Any] | None
    failures: list[dict[str, Any]]


def candidates_for_ids(
    game_id: str, lcu_id: str, *, channel: str = "live", region: str | None = None
) -> list[Candidate]:
    """手填 ID 不推测构建号。地区和渠道按调用方提供的上下文保留。"""
    region = resolve_region(channel, region)
    return [
        Candidate(side, token, None, (f"{MANIFEST_BASE}{token}.manifest",), channel, region)
        for side, token in (("game", normalize_id(game_id)), ("lcu", normalize_id(lcu_id)))
    ]


def validate_pair(pair: dict[str, Any]) -> None:
    """只检查持久化结构。首次接纳候选还需核验两份真实清单。"""
    if not isinstance(pair, dict) or pair.get("platform") != PLATFORM:
        raise ValueError("expected a Windows pair")
    region = resolve_region(pair.get("channel"), pair.get("region"))
    if region != pair.get("region"):
        raise ValueError("expected a canonical region")
    patch = normalize_patch(pair.get("patch"))
    if patch != pair["patch"]:
        raise ValueError("expected a canonical patch")
    for side in SIDES:
        item = pair.get(side)
        if (
            not isinstance(item, dict)
            or not item.get("sources")
            or not isinstance(item["sources"], list)
        ):
            raise ValueError(f"missing {side} source")
        candidate = Candidate(side, item.get("id"), item.get("build"), item["sources"])
        if candidate.id != item["id"] or not candidate.build or candidate.build != item["build"]:
            raise ValueError(f"invalid {side} ID or build")
        if candidate.patch != patch:
            raise ValueError(f"{side} patch mismatch")
        if any(key in item and item[key] != pair[key] for key in ("channel", "platform", "region")):
            raise ValueError(f"{side} source scope mismatch")
    if pair["lcu"]["id"] == pair["game"]["id"]:
        raise ValueError("a single manifest cannot supply both sides")


def inspect_build(manifest: Manifest, side: str, manifest_id: str) -> str:
    """从已按 expected_id 打开的 RMAN 再核对 ID、Windows 文件特征及构建。"""
    if f"{manifest.manifest_id:016X}" != normalize_id(manifest_id):
        raise PairError("manifest ID mismatch")
    # 3.0 的公开 inspect_manifest 会重新按路径打开清单，绕过已绑定的区间源。
    # 只在这里复用它的单侧解析，配对规则由本项目控制。
    inspector = LeagueManifestInspector()
    if side not in SIDES or inspector._detect_artifact_group(manifest) != side:
        raise PairError(f"not a {side} manifest")
    executable = "LeagueClient.exe" if side == "lcu" else "League of Legends.exe"
    if executable not in manifest.files:
        raise PairError(f"missing Windows {executable}")
    if side == "lcu":
        version = inspector._lcu_version_resolver._resolve_from_manifest(manifest)
    else:
        version = inspector._resolve_game_version(manifest)
    return normalize_build(version.normalized_build)


def verify_pair(pair: dict[str, Any], opener: ManifestOpener) -> None:
    validate_pair(pair)
    for side in SIDES:
        item = pair[side]
        try:
            with opener(item["id"]) as manifest:
                if inspect_build(manifest, side, item["id"]) != item["build"]:
                    raise PairError("build mismatch")
        except READ_ERRORS as exc:
            raise PairError(f"{side}: {failure_reason(exc)}") from exc


def version_key(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


def _merge_sources(candidates: Iterable[Candidate]) -> list[Candidate]:
    unique: dict[str, Candidate] = {}
    for item in candidates:
        previous = unique.get(item.id)
        if previous:
            if previous.build and item.build and previous.build != item.build:
                raise PairError(f"conflicting builds for {item.id}")
            item = replace(
                item,
                build=previous.build or item.build,
                sources=previous.sources + item.sources,
                published=previous.published or item.published,
            )
        unique[item.id] = item
    return list(unique.values())


def _choose_side(
    candidates: list[Candidate],
    opener: ManifestOpener,
    patch: str | None,
    game_build: str | None,
    failures: list[dict[str, Any]],
) -> Candidate:
    def check(item: Candidate) -> Candidate | None:
        try:
            with opener(item.id) as manifest:
                actual = inspect_build(manifest, item.side, item.id)
            if item.build and item.build != actual:
                raise PairError(f"build mismatch: {item.build} != {actual}")
            if patch and actual.rsplit(".", 1)[0] != patch:
                raise PairError(f"patch mismatch: {patch} != {actual}")
            return replace(item, build=actual)
        except READ_ERRORS as exc:
            reason = failure_reason(exc)
            failures.append({"side": item.side, "id": item.id, "reason": reason})
            if item.channel == "pbe" or item.published:
                raise PairError(reason) from exc
            return None

    # 未知构建（当前 LCU、手填 ID）必须先查明。归档已有版本声明，按需读最高候选。
    before = len(failures)
    groups: dict[str, list[Candidate]] = {}
    verified: set[str] = set()
    for item in _merge_sources(candidates):
        if item.build is None:
            result = check(item)
            if result is None:
                continue
            item = result
            verified.add(item.id)
        if item.build and (not patch or item.patch == patch):
            groups.setdefault(item.build, []).append(item)

    for build in sorted(groups, key=lambda b: (b == game_build, version_key(b)), reverse=True):
        group = groups[build]
        choices = [item for item in group if item.published] or group
        if len(choices) > 1:
            for item in sorted(choices, key=lambda item: item.id):
                failures.append({"side": item.side, "id": item.id, "reason": f"ambiguous {build}"})
            raise PairError("multiple IDs without unique regional release evidence")
        item = choices[0]
        if item.id in verified or check(item) is not None:
            return item
    if len(failures) > before:
        raise PairError(failures[-1]["reason"])
    raise PairError("no candidate for patch")


def select_pair(
    candidates: Iterable[Candidate],
    opener: ManifestOpener,
    *,
    patch: str | None = None,
    channel: str = "live",
    region: str | None = None,
) -> PairResult:
    """按 GAME 数值降序、LCU 精确匹配优先核验。请求失败和未决项可独立重试。"""
    region = resolve_region(channel, region)
    patch = normalize_patch(patch) if patch is not None else None
    scope = {"channel": channel, "region": region, "platform": PLATFORM}
    failures: list[dict[str, Any]] = []
    pool = [
        item
        for item in candidates
        if (item.channel, item.region, item.platform) == (channel, region, PLATFORM)
    ]

    def gap(side: str, reason: str) -> PairResult:
        record = dict(scope, patch=patch, side=side, reason=reason, failures=failures)
        return PairResult(None, record, failures)

    if not pool:
        return gap("both", "no candidates for this region, channel and platform")
    if channel == "pbe":
        # 即使有多条 published 记录或指定了旧补丁，也不把旧记录当作当前预览。
        patches = [item.patch for item in pool if item.side == "game" and item.patch]
        if patches:
            latest = max(patches, key=version_key)
            if patch is not None and patch != latest:
                return gap("game", "requested patch is not the latest PBE")
            patch = latest
    if not patch:
        known = {item.patch for item in pool if item.patch}
        if len(known) == 1:
            patch = known.pop()
    sides = {side: [item for item in pool if item.side == side] for side in SIDES}
    for side, items in sides.items():
        if not items:
            return gap(side, "missing candidate")

    selected: dict[str, Any] = {}
    for side, items in sides.items():
        game_build = selected.get("game", {}).get("build")
        try:
            item = _choose_side(items, opener, patch, game_build, failures)
        except PairError as exc:
            return gap(side, str(exc))
        selected[side] = {"id": item.id, "build": item.build, "sources": list(item.sources)}
        patch = item.patch
    pair = dict(scope, patch=patch, **selected)
    validate_pair(pair)
    return PairResult(pair, None, failures)
