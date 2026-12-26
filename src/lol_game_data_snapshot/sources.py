"""绑定实际 RMAN，清单缓存和本地客户端文件都要先按来源核验。"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.request import Request, urlopen

from league_tools import WAD
from riotmanifest import File, FileSource, Manifest, ManifestError
from riotmanifest.update.verify import verify_file_chunks

from .pairs import MANIFEST_BASE, PairError, normalize_id
from .storage import write_atomic


class ManifestStore:
    """显式提供的本地清单或 Bundle 目录不可回退到 CDN。"""

    def __init__(
        self,
        cache: Path,
        *,
        bundles: Path | None = None,
        offline: bool = False,
        workers: int = 6,
    ):
        self.cache = cache
        self.bundles = bundles
        self.offline = offline
        self.workers = workers
        self.inputs: dict[str, Path] = {}
        self.stats: Counter[str] = Counter()
        self._idle: dict[str, Manifest] | None = None

    def register(self, value: str) -> str:
        """接收 16 位 ID 或本地 RMAN。文件名含 ID 时必须与头部一致。"""
        if re.fullmatch(r"[a-fA-F0-9]{16}", value):
            return normalize_id(value)
        path = Path(value)
        if not path.is_file():
            raise ValueError("expected a 16-digit manifest ID or an existing RMAN file")
        expected = int(path.stem, 16) if re.fullmatch(r"[a-fA-F0-9]{16}", path.stem) else None
        with Manifest(path, expected_id=expected) as manifest:
            token = f"{manifest.manifest_id:016X}"
        self.inputs[token] = path
        return token

    def _open(self, token: str) -> Manifest:
        token = normalize_id(token)
        options = {
            "expected_id": int(token, 16),
            "range_source": self.bundles,
            "concurrency": self.workers,
            "max_retries": 2,
            "timeout": 60.0,
        }
        if self.offline and self.bundles is None:
            raise PairError("offline manifest checks need a local bundle directory")
        if token in self.inputs:
            return Manifest(self.inputs[token], **options)
        path = self.cache / "manifests" / f"{token}.manifest"
        if path.is_file():
            try:
                return Manifest(path, **options)
            except ManifestError:
                if self.offline:
                    raise
        if self.offline:
            raise PairError(f"manifest {token} not cached")
        request = Request(
            f"{MANIFEST_BASE}{token}.manifest", headers={"User-Agent": "lol-game-data-snapshot"}
        )
        with urlopen(request, timeout=120) as response:
            data = response.read()
        self.stats["manifestBytes"] += len(data)
        manifest = Manifest(data, **options)
        try:
            write_atomic(path, data)
        except OSError:
            manifest.close()
            raise
        return manifest

    def _close(self, manifest: Manifest) -> None:
        stats = manifest.stats
        self.stats["bundleRequests"] += stats.requests
        self.stats["bundleBytes"] += stats.transferred_bytes
        self.stats["retries"] += stats.retries
        manifest.close()

    @contextmanager
    def pair_session(self) -> Iterator[None]:
        """仅在当前补丁的选择和分析之间复用清单及已验分片，退出时释放。"""
        if self._idle is not None:
            raise RuntimeError("manifest session already in use")
        self._idle = {}
        try:
            yield
        finally:
            idle, self._idle = self._idle, None
            for manifest in idle.values():
                self._close(manifest)

    @contextmanager
    def open(self, token: str) -> Iterator[Manifest]:
        idle = self._idle
        if idle is not None and token not in idle and len(idle) >= 2:
            self._close(idle.pop(next(iter(idle))))
        manifest = idle.pop(token) if idle is not None and token in idle else self._open(token)
        try:
            yield manifest
        finally:
            if idle is not None and idle is self._idle and token not in idle:
                idle[token] = manifest
            else:
                self._close(manifest)


@contextmanager
def open_wad(file: File, game_dir: Path | None) -> Iterator[tuple[WAD, FileSource | None]]:
    """本地文件必须完整命中此清单的分片；未提供本地副本时只读取需要的区间。"""
    if game_dir is not None:
        local = (game_dir / file.name).resolve()
        if not local.is_relative_to(game_dir.resolve()):
            raise ValueError("WAD path outside game directory")
        if local.is_file():
            if not verify_file_chunks(file, local).complete:
                raise ValueError("local WAD does not match the selected manifest")
            with WAD(local, name=file.name) as wad:
                yield wad, None
            return
    with file.open() as source, WAD.from_source(source, name=file.name) as wad:
        yield wad, source
