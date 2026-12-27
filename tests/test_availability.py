"""按外层 WAD 从正式服全英雄包保留单英雄元数据，重算筛选范围与覆盖。

state 修订 635 的 revisions.json 定位以下两个 data 提交：
12.19 Blitzcrank  31d3a0d31616633688fa61c4d846ae730654de4c
15.12 Draven      e728e3f38d6ce9e12724cf55aea238b99b32027b
预期来自对应分区的引用、容器和媒体行，按归档与路径哈希独立核对。
"""

import json
from pathlib import Path

import pytest

from lol_game_data_snapshot.availability import assess_voices
from lol_game_data_snapshot.cli import main
from lol_game_data_snapshot.library import Library
from lol_game_data_snapshot.snapshot import measure, unpack

FIXTURES = Path(__file__).parent / "fixtures" / "voices"
ANNIE = Library(Path(__file__).resolve().parents[1] / "examples/annie")


def test_blitzcrank_empty_base_does_not_hide_skin_media():
    snapshot = unpack((FIXTURES / "12.19-Blitzcrank.json.gz").read_bytes())
    report = assess_voices(snapshot)
    assert report["coverage"]["media"]["matchedReferences"] == 98
    assert report["summary"] == {
        "identities": 56,
        "withReferences": 56,
        "media": {"available": 20, "empty": 36, "unknown": 0},
        "eventDeclarations": {"complete": 18, "missingBank": 38, "unknown": 0},
    }
    owners = {row["skinId"]: row for row in report["owners"]}
    base = owners[53000]
    assert base["hasReferences"] and base["references"] == 1
    assert base["hasCompleteMedia"] is False and base["completeMedia"] == 0
    for skin_id, count in [(53020, 20), (53021, 21)]:
        skin = owners[skin_id]
        assert skin["hasCompleteMedia"] and skin["completeMedia"] == count
        assert skin["eventDeclarationsComplete"] is False
        assert {(u["completeMedia"], u["eventStatus"]) for u in skin["units"]} == {
            (0, "missing-bank"),
            (count, "complete"),
        }


def test_draven_keeps_shared_audio_without_borrowing_events(capsys):
    path = FIXTURES / "15.12-Draven.json.gz"
    assert main(["availability", str(path)]) == 0
    report = json.loads(capsys.readouterr().out)
    gaps = {r["skinId"]: r for r in report["owners"] if r["eventDeclarationsComplete"] is False}
    assert set(gaps) == {119003, 119007, 119008, 119009, 119010, 119011}
    skin = gaps[119003]
    assert skin["hasReferences"] and skin["hasCompleteMedia"]
    assert skin["completeMedia"] == 80 and skin["references"] == 2
    assert "verifiedAt" not in report
    assert gaps[119007]["completeMedia"] == 144
    assert {(u["eventReferences"], u["eventCount"]) for u in gaps[119007]["units"]} == {
        (0, 0),
        (1, 18),
    }


def test_existing_event_bank_with_empty_bin_list_stays_distinct(capsys):
    args = ["availability", "10.11", "--root", str(ANNIE.root), "--alias", "annie"]
    assert main([*args, "--skin-id", "1000", "--skin-id", "1001"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["rulesRevision"] == 2 and report["stale"] is False
    base, skin = report["owners"]
    assert base["completeMedia"] == skin["completeMedia"] == 48
    assert base["eventDeclarationsComplete"] is True
    assert skin["eventDeclarationsComplete"] is None
    (unit,) = skin["units"]
    assert unit["eventReferences"] == 1 and unit["eventStatus"] == "empty-list"


@pytest.mark.parametrize(
    "cause, expected, status",
    [
        ("undeclared", False, "missing-bank"),
        ("missing-path", None, "unresolved"),
        ("invalid-bnk", None, "unresolved"),
        ("invalid-hirc", True, "complete"),
    ],
)
def test_event_names_alone_do_not_establish_a_bank_declaration(cause, expected, status):
    snapshot = ANNIE.load(ANNIE.read()["live"][0])
    refs = snapshot["references"]
    event = next(r for r in refs if r["skinId"] == 1000 and r["role"] == "events")
    if cause == "undeclared":
        # 10.11 斯维因 50002 的专属单元同样有事件名却未声明事件库。
        refs.remove(event)
    elif cause == "missing-path":
        event.update(match="missing", pathHash=None, path=None)
    else:
        bank = next(c for c in snapshot["containers"] if c["pathHash"] == event["pathHash"])
        bank.pop("eventCount")
        bank["issues"] = [cause]
    snapshot["coverage"] = measure(snapshot)
    (owner,) = assess_voices(snapshot, skin_ids=[1000])["owners"]
    assert owner["hasReferences"] and owner["hasCompleteMedia"]
    assert owner["eventDeclarationsComplete"] is expected
    (unit,) = owner["units"]
    assert unit["eventCount"] == 12 and unit["eventStatus"] == status


def test_shared_container_does_not_supply_missing_identity_or_duplicate_media():
    snapshot = ANNIE.load(ANNIE.read()["live"][0])
    for ref in snapshot["references"]:
        if ref["skinId"] == 1001:
            ref["skinId"] = None
    snapshot["references"] *= 2
    snapshot["coverage"] = measure(snapshot)
    report = assess_voices(snapshot, skin_ids=[1000, 1001])
    base, missing = report["owners"]
    assert base["completeMedia"] == 48
    assert not missing["hasReferences"] and missing["units"] == []
    assert missing["hasCompleteMedia"] is None and missing["eventDeclarationsComplete"] is None
    assert report["summary"]["withReferences"] == 1


@pytest.mark.parametrize("cause", ["missing-path", "fragment", "unreadable"])
def test_unproven_media_is_distinct_from_a_confirmed_empty_bank(cause):
    snapshot = ANNIE.load(ANNIE.read()["live"][0])
    bank = next(c for c in snapshot["containers"] if c["kind"] == "wpk")
    if cause == "missing-path":
        for ref in snapshot["references"]:
            if ref["pathHash"] == bank["pathHash"]:
                ref.update(match="missing", pathHash=None, path=None)
    elif cause == "fragment":
        for row in bank["media"]:
            row["state"] = "unknown"
    else:
        bank.update(issues=["invalid-wpk"], media=[])
    snapshot["coverage"] = measure(snapshot)
    (owner,) = assess_voices(snapshot, skin_ids=[1000])["owners"]
    assert owner["hasReferences"] and owner["hasCompleteMedia"] is None
    assert owner["eventDeclarationsComplete"] is True
