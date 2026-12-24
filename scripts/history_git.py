"""仅在独立的临时 Git 目录内读写语音历史，代码工作树不参与数据提交。"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

from lol_game_data_snapshot.library import validate_index, versions_for
from lol_game_data_snapshot.records import read_records
from lol_game_data_snapshot.snapshot import pack, unpack
from lol_game_data_snapshot.storage import write_atomic, write_json

FORMAT = "lol-game-data-snapshot/history-v1"


class History:
    def __init__(self, root: Path, remote: str):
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
            self.git("fetch", "--quiet", "--depth=1", "--no-tags", remote, *heads.values())
            self.checkout(self.parent, self.state)
            self.progress = self.read("progress.json")
            if self.progress.get("format") != FORMAT or self.progress["dataHead"] != self.data_head:
                raise ValueError("unexpected state or inconsistent data head")
            validate_index(self.read("index.json"))
            if self.read("versions.json") != versions_for(self.read("index.json")):
                raise ValueError("inconsistent version list")
        else:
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
        return subprocess.check_output(
            [*command, *args],
            cwd=tree or self.root,
            encoding="utf-8",
            env={
                **os.environ,
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_AUTHOR_NAME": "github-actions[bot]",
                "GIT_AUTHOR_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com",
                "GIT_COMMITTER_NAME": "github-actions[bot]",
                "GIT_COMMITTER_EMAIL": "41898282+github-actions[bot]@users.noreply.github.com",
            },
        ).strip()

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
        return unpack(pack(read_records(folder)), entry)

    def commit(self, folder: Path, parent: str | None, message: str) -> str:
        self.git("read-tree", "--empty", tree=folder)
        self.git("add", "--force", "--", ".", tree=folder)
        tree = self.git("write-tree", tree=folder)
        return self.git("commit-tree", tree, *(["-p", parent] if parent else []), "-m", message)

    def save(self, index: dict, message: str, data: str | None = None) -> None:
        validate_index(index)
        if index["pbe"] is not None:
            raise ValueError("PBE cannot enter the history")
        write_json(self.state / "index.json", index)
        write_json(self.state / "versions.json", versions_for(index))
        self.progress["dataHead"] = data or self.data_head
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
        if data:
            self.data_head = data
