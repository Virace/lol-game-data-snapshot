"""仅在独立的临时 Git 目录内读写语音历史，代码工作树不参与数据提交。"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from collections import Counter
from pathlib import Path

from lol_game_data_snapshot.library import read_index, read_versions, validate_index, versions_for
from lol_game_data_snapshot.records import pack_records
from lol_game_data_snapshot.snapshot import unpack
from lol_game_data_snapshot.storage import write_atomic, write_json

FORMAT = "lol-game-data-snapshot/history-v1"


class History:
    def __init__(self, root: Path, remote: str, *, state_only: bool = False):
        self.root = root
        self.git_dir = root / "git"
        self.state = root / "state"
        self.remote = remote
        self.state.mkdir()
        self.git("init", "--bare", "--quiet", str(self.git_dir))
        refs = self.git("ls-remote", "--heads", remote, "refs/heads/state", "refs/heads/data")
        heads = {ref.split("/")[-1]: sha for sha, ref in (s.split() for s in refs.splitlines())}
        self.parent = heads.get("state")
        self.data_head = heads.get("data")
        if heads:
            if not self.parent:
                raise ValueError("data exists without state")
            # 供表不会创建 data 提交，无需下载其父提交的整棵数据树。
            targets = [self.parent] if state_only else list(heads.values())
            self.git("fetch", "--quiet", "--depth=1", "--no-tags", remote, *targets)
            self.checkout(self.parent, self.state)
            self.progress = self.read("progress.json")
            if self.progress.get("format") != FORMAT or self.progress["dataHead"] != self.data_head:
                raise ValueError("unexpected state or inconsistent data head")
            self.index = read_index(self.state / "index.json")
            read_versions(self.state / "versions.json", self.index)
            if self.index["pbe"] is not None:
                raise ValueError("PBE cannot enter the history")
        else:
            self.index = None
            self.progress = {"format": FORMAT, "patches": {}, "dataHead": None}
            write_json(self.state / "revisions.json", {})
            write_json(self.state / "timeline.json", {})

    def git(self, *args: str, tree: Path | None = None) -> str:
        command = [
            "git",
            "-c",
            "credential.helper=",
            "-c",
            "credential.helper=!gh auth git-credential",
        ]
        if args[0] != "init":
            command.append(f"--git-dir={self.git_dir}")
        if tree is not None:
            command.append(f"--work-tree={tree}")
        env = {
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "github-actions[bot]",
            "GIT_AUTHOR_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com",
            "GIT_COMMITTER_NAME": "github-actions[bot]",
            "GIT_COMMITTER_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com",
        }
        # 远端暂时不可用时只重发同一组引用，成功后丢失响应也不会增加一次提交。
        remote = args[0] in {"fetch", "ls-remote", "push"}
        attempt = 0
        while True:
            try:
                return subprocess.check_output(
                    [*command, *args],
                    cwd=tree or self.root,
                    encoding="utf-8",
                    env=env,
                    timeout=180 if remote else None,
                ).strip()
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                if not remote or attempt == 2:
                    raise
                attempt += 1
                time.sleep(4 * attempt)

    def checkout(self, sha: str, target: Path) -> None:
        if not re.fullmatch("[a-f0-9]{40}", sha):
            raise ValueError("invalid data commit")
        if sha not in (self.parent, self.data_head):
            self.git("fetch", "--quiet", "--no-tags", "--depth=1", self.remote, sha)
        if any(
            not row.startswith("100644 blob ")
            for row in self.git("ls-tree", "-r", sha).splitlines()
        ):
            raise ValueError("unexpected non-data object")
        self.git("read-tree", sha, tree=target)
        self.git("checkout-index", "--all", tree=target)

    def read(self, name: str) -> dict:
        return json.loads((self.state / name).read_bytes())

    def snapshot(self, entry: dict) -> dict:
        patch = entry["pair"]["patch"]
        revision = self.read("revisions.json")[patch]
        if revision["sha256"] != entry["snapshot"]["sha256"]:
            raise ValueError("wrong data revision")
        folder = self.root / patch
        folder.mkdir()
        self.checkout(revision["commit"], folder)
        # 同时检查语义和压缩摘要，禁止将不同清单的快照借给当前目录。
        data, _ = pack_records(folder)
        return unpack(data, entry)

    def commit(self, folder: Path, parent: str | None, message: str) -> str:
        self.git("read-tree", "--empty", tree=folder)
        self.git("add", "--force", "--", ".", tree=folder)
        tree = self.git("write-tree", tree=folder)
        return self.git("commit-tree", tree, *(["-p", parent] if parent else []), "-m", message)

    def save(self, index: dict, message: str, data: str | None = None) -> None:
        validate_index(index)
        if index["pbe"] is not None:
            raise ValueError("PBE cannot enter the history")
        # 变更来源、升级规则时旧提交仍在历史中，当前映射不能指向旧版本的结果。
        valid = {
            e["pair"]["patch"]: e["snapshot"]["sha256"] for e in index["live"] if "snapshot" in e
        }
        revisions = {
            patch: record
            for patch, record in self.read("revisions.json").items()
            if record["sha256"] == valid.get(patch)
        }
        if revisions.keys() != valid.keys():
            raise ValueError("snapshot lacks a matching data commit")
        write_json(self.state / "revisions.json", revisions)
        available = valid.keys() - {e["pair"]["patch"] for e in index["live"] if e["stale"]}
        intervals = {
            key: report
            for key, report in self.read("timeline.json").items()
            if set(key.split("..")) <= available
        }
        write_json(self.state / "timeline.json", intervals)
        write_atomic(self.state / ".gitattributes", b"*.json text eol=lf\n")
        write_json(self.state / "index.json", index)
        write_json(self.state / "versions.json", versions_for(index))
        self.progress["dataHead"] = data or self.data_head
        self.progress["summary"] = dict(
            Counter(
                self.progress["patches"].get(patch, {}).get("status", "unseen")
                for patch in self.progress["candidates"]
            )
        )
        write_atomic(
            self.state / "progress.json",
            (json.dumps(self.progress, ensure_ascii=False, indent=2) + "\n").encode(),
        )
        state = self.commit(self.state, self.parent, message)
        refs = [f"{state}:refs/heads/state"]
        if data:
            refs.append(f"{data}:refs/heads/data")
        # 两个分支都只能快进，过时的 runner 不得发布孤立的数据或目录。
        self.git("push", "--atomic", "--quiet", self.remote, *refs)
        self.parent = state
        self.index = index
        if data:
            self.data_head = data
