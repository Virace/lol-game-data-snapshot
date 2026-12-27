"""以真实的安妮样本验收离线交付，渠道切换只模拟目录状态。"""

from __future__ import annotations

import json
import shutil
from copy import deepcopy
from pathlib import Path

import pytest

from lol_game_data_snapshot import refresh
from lol_game_data_snapshot.cli import main
from lol_game_data_snapshot.library import Library, find_entry, now
from lol_game_data_snapshot.pairs import PairResult
from lol_game_data_snapshot.records import export_records, pack_records
from lol_game_data_snapshot.snapshot import pack, unpack

SAMPLE = Library(Path(__file__).resolve().parents[1] / "examples/annie")


def test_verify_requires_matching_versions_and_offline_rebuild_keeps_index(tmp_path):
    lib = Library(tmp_path)
    shutil.copytree(SAMPLE.site, lib.site, ignore=shutil.ignore_patterns("versions.json"))
    root = ["--root", str(tmp_path)]
    assert main(["verify", *root]) == 1
    lib.versions_path.write_bytes(b'{"live":[],"pbe":null}')
    assert main(["verify", *root]) == 1
    assert main(["versions", *root]) == 0
    assert lib.path.read_bytes() == SAMPLE.path.read_bytes()
    assert lib.versions_path.read_bytes() == SAMPLE.versions_path.read_bytes()
    assert main(["verify", *root]) == 0


def test_compare_two_standalone_files_without_index(tmp_path, capsys):
    paths = [SAMPLE.object_path(e) for e in SAMPLE.read()["live"]]
    assert main(["compare", *map(str, paths), "--root", str(tmp_path), "--summary"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["left"]["game"]["id"] == "0B0F3C271A92C902"
    assert result["right"]["lcu"]["id"] == "02E01938AE89B069"
    originals = result["summary"]["originals"]
    assert originals["left"] == {"records": 48, "unique": 47, "uniqueIds": 48}
    assert originals["right"] == {"records": 48, "unique": 48, "uniqueIds": 48}
    assert originals["shared"] == {"records": 0, "unique": 0, "uniqueIds": 0}


def test_fixed_paths_preserve_duplicate_content_and_sorting(tmp_path):
    snapshot = SAMPLE.load(find_entry(SAMPLE.read(), "10.11"))
    expected = pack(snapshot)
    snapshot["references"].reverse()
    snapshot["archives"][0]["entries"].reverse()
    for container in snapshot["containers"]:
        container["media"].reverse()
    export_records(snapshot, tmp_path)
    media = tmp_path / "audio/zh_CN/champions/1/media.jsonl"
    records = [json.loads(row) for row in media.read_bytes().splitlines()]
    # 两个位置已独立对照 WPK 描述符，内容相同仍必须可分别定位。
    shared = "db5d0fb401a803840cf72de03bec2c82087ef2411a70136823376d059ca527f8"
    assert [r["id"] for r in records if r["sha256"] == shared] == ["240531218", "519699440"]
    assert pack_records(tmp_path)[0] == expected


def test_reject_damaged_bytes_and_cross_pair_descriptor():
    older, newer = SAMPLE.read()["live"]
    data = SAMPLE.object_path(older).read_bytes()
    with pytest.raises(ValueError, match="descriptor"):
        unpack(data[:-1] + bytes([data[-1] ^ 1]), older)
    with pytest.raises(ValueError, match="index entry"):
        unpack(data, {**older, "pair": newer["pair"]})


def _accept(lib, index, snapshot):
    return lib.accept(index, snapshot["pair"], snapshot["scope"], discovered_at=now(), failures=[])


def _publish(lib, index, snapshot):
    pending = _accept(lib, index, snapshot)
    return lib.finish(pending, snapshot["pair"], snapshot, generator={"version": "test"})


def _scanned_annie():
    # 10.11、16.24 按同一对 RMAN 重扫，规则 3 与随仓规则 2 包仅修订号不同。
    # 固定这次实测版本，后续规则升级须重新核对。旧包回读仍直接使用 SAMPLE。
    return [{**SAMPLE.load(item), "rulesRevision": 3} for item in SAMPLE.read()["live"]]


def test_pairs_only_keeps_old_rules_without_reusing_them_for_analysis(tmp_path):
    lib = Library(tmp_path)
    shutil.copytree(SAMPLE.site, lib.site)
    index = lib.read()
    old = find_entry(index, "16.24")
    snapshot = lib.load(old)
    verified = lib.accept(
        index, old["pair"], old["scope"], discovered_at=now(), failures=[], pairs_only=True
    )
    assert find_entry(verified, "16.24")["snapshot"] == old["snapshot"]
    assert lib.load(find_entry(verified, "16.24")) == snapshot
    pending = _accept(lib, verified, snapshot)
    assert find_entry(pending, "16.24")["coverage"]["status"] == "pending"
    with pytest.raises(ValueError, match="source"):
        lib.finish(pending, old["pair"], snapshot, generator={})


def test_failed_rescan_keeps_old_package_and_finishes_the_batch(tmp_path, monkeypatch, capsys):
    lib = Library(tmp_path)
    old, new = _scanned_annie()
    initial = _publish(lib, lib.read_or_empty(), old)
    # 直接从两份已核验的来源开始，模拟第一份重扫期间的读取故障。
    pairs = {s["pair"]["patch"]: s["pair"] for s in (old, new)}
    monkeypatch.setattr(refresh, "discover_archive", lambda **kw: pairs)
    monkeypatch.setattr(refresh, "select_pair", lambda pair, *a, **kw: PairResult(pair, None, []))

    def analyze(pair, *args, **kwargs):
        if pair == old["pair"]:
            raise OSError("read failed")
        return new

    monkeypatch.setattr(refresh, "build_snapshot", analyze)
    args = ["refresh", "--root", str(tmp_path), "--rebuild", "--alias", "Annie"]
    assert main([*args, "--patch", "10.11", "--patch", "16.24"]) == 1
    first, second = json.loads(capsys.readouterr().out)["results"]
    assert first["error"] and first["entry"]["snapshot"] == initial["live"][0]["snapshot"]
    assert "error" not in second
    assert [lib.load(item) for item in lib.read()["live"]] == [old, new]


def test_same_patch_pbe_expires_and_cannot_be_replaced_by_a_late_job(tmp_path):
    lib = Library(tmp_path)
    _, live = _scanned_annie()
    first = _publish(lib, lib.read_or_empty(), live)
    # 这里只验证同名补丁的状态机，不代表这两份真实清单在 PBE 投放过。
    preview = deepcopy(live)
    preview["pair"].update(region="PBE1", channel="pbe")
    index = _publish(lib, first, preview)
    assert len(index["live"]) == 1 and index["pbe"]["snapshot"] != first["live"][0]["snapshot"]
    assert not (tmp_path / "history" / "PBE1").exists()
    gap = {
        "channel": "pbe",
        "region": "PBE1",
        "platform": "windows",
        "patch": "17.1",
        "side": "lcu",
        "reason": "missing candidate",
        "failures": [],
    }
    stale = lib.gap(index, gap)
    assert stale["pbe"] == {**index["pbe"], "stale": True}
    with pytest.raises(ValueError, match="index changed"):
        _accept(lib, index, preview)
    assert lib.read() == stale
    recovered = lib.rollback()
    assert recovered["pbe"] == index["pbe"]
    assert recovered["revision"] > stale["revision"]
    # 仅 LCU 修订换代时，新的清单对可先打开，但不能沿用旧包。
    next_preview = deepcopy(preview)
    next_preview["pair"]["lcu"].update(id="0" * 16, build="16.24.8485057")
    pending = _accept(lib, recovered, next_preview)
    assert pending["pbe"]["coverage"]["status"] == "pending"
    assert "snapshot" not in pending["pbe"]
    assert pending["live"] == first["live"]
    with pytest.raises(ValueError, match="source"):
        lib.finish(pending, next_preview["pair"], preview, generator={})
    assert lib.read() == pending


def test_latest_pending_does_not_fall_back_and_failed_readback_keeps_previous(
    tmp_path, monkeypatch
):
    lib = Library(tmp_path)
    old, new = _scanned_annie()
    first = _publish(lib, lib.read_or_empty(), old)
    pending = _accept(lib, first, new)
    with pytest.raises(ValueError, match="pending"):
        lib.load(find_entry(pending, "latest"))
    with monkeypatch.context() as patch:

        def fail_readback(_entry):
            raise OSError("readback failed")

        patch.setattr(lib, "load", fail_readback)
        with pytest.raises(OSError, match="readback failed"):
            lib.finish(pending, new["pair"], new, generator={})
    assert lib.read() == pending
    assert lib.rollback()["live"] == first["live"]


def test_truncated_index_can_recover_without_destroying_the_valid_backup(tmp_path):
    lib = Library(tmp_path)
    old, new = _scanned_annie()
    first = _publish(lib, lib.read_or_empty(), old)
    latest = _publish(lib, first, new)
    backup = lib.previous.read_bytes()
    lib.path.write_bytes(b'{"revision":4,"live":[')
    restored = lib.rollback()
    assert restored["live"] == first["live"]
    assert restored["revision"] > latest["revision"]
    assert lib.previous.read_bytes() == backup
    lib.verify()
