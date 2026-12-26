"""本地可重建缓存、可复现序列化及原子文件替换。"""

from __future__ import annotations

import gzip
import io
import json
import os
import time
import zlib
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

SCHEMA_VERSION = 1
# 改变归属、容器解析或完整性判据时必须递增，不能沿用旧结论。
RULES_REVISION = 2


def encode(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def compress(data: bytes) -> bytes:
    # 固定空文件名、时间和 OS 字段。部分 Python 版本的 gzip.compress 会传入宿主 OS。
    buffer = io.BytesIO()
    with gzip.GzipFile(fileobj=buffer, mode="wb", filename="", mtime=0, compresslevel=9) as output:
        output.write(data)
    return buffer.getvalue()


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as tmp:
        tmp.write(data)
    # Windows 上文件可能被短暂占用。只重试同一次原子替换，不就地覆盖目标。
    for delay in (0.05, 0.1):
        try:
            os.replace(tmp.name, path)
            return
        except PermissionError as exc:
            if getattr(exc, "winerror", None) not in (5, 32):
                raise
            time.sleep(delay)
    os.replace(tmp.name, path)


def write_json(path: Path, value: Any) -> None:
    write_atomic(path, encode(value) + b"\n")


class Cache:
    """缓存键包含解析规则和可核验的输入身份。内容损坏时按未命中重算。"""

    def __init__(self, root: Path):
        self.root = root

    def _path(self, kind: str, key: Any) -> Path:
        identity = sha256(encode([SCHEMA_VERSION, RULES_REVISION, kind, key])).hexdigest()
        return self.root / kind / identity[:2] / (identity + ".json.gz")

    def get(self, kind: str, key: Any) -> Any | None:
        path = self._path(kind, key)
        try:
            record = json.loads(gzip.decompress(path.read_bytes()))
            if (
                record["key"] == path.name
                and record["digest"] == sha256(encode(record["value"])).hexdigest()
            ):
                return record["value"]
        except (OSError, EOFError, ValueError, zlib.error, TypeError, KeyError):
            pass
        return None

    def put(self, kind: str, key: Any, value: Any) -> None:
        path = self._path(kind, key)
        record = {"key": path.name, "digest": sha256(encode(value)).hexdigest(), "value": value}
        write_atomic(path, compress(encode(record)))
