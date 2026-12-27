"""共享事件的预期取自正式服原始分区中的 BIN 声明及事件库计数。

10.11 Darius、Lucian  7eb5e1c22631df8b6a9f464e13c615f3185448ef
12.15 Alistar         d79f0155fbaf12d6b7bb24b3fc3bce83307839d8
样本按外层 WAD 取完整英雄资料，保留各身份的全部引用，重算范围和覆盖。
"""

import json
from pathlib import Path

import pytest

from lol_game_data_snapshot.availability import assess_voices
from lol_game_data_snapshot.cli import main
from lol_game_data_snapshot.snapshot import measure, unpack

FIXTURES = Path(__file__).parent / "fixtures" / "voices"
EARLY = FIXTURES / "10.11-Darius-Lucian.json.gz"


def test_filtered_chroma_finds_direct_sources_without_replacing_its_empty_list(capsys):
    args = ["availability", str(EARLY), "--skin-id", "236003"]
    assert main(args) == 0
    original = json.loads(capsys.readouterr().out)
    assert main([*args, "--infer-events"]) == 0
    report = json.loads(capsys.readouterr().out)

    (owner,) = report["owners"]
    assert owner["eventDeclarationsComplete"] is None and owner["completeMedia"] == 182
    assert owner.pop("eventAttribution") == "inferred"
    (unit,) = owner["units"]
    assert unit["eventStatus"] == "empty-list" and unit["eventCount"] == 0
    source = unit.pop("eventInheritance")
    assert source["status"] == "parent" and source["sourceSkinId"] == 236000
    assert source["witnessSkinId"] == 236018 and source["eventCount"] == 42
    assert source["eventsSha256"] == (
        "531a4f0e548cb4a7a53a919381638f7fc69f3eb347e3acf33296f26dde30be83"
    )
    assert report["summary"].pop("eventAttribution")["inferred"] == 1
    assert report == original


def test_equal_event_counts_can_hide_conflicting_lists_in_another_unit():
    snapshot = unpack(EARLY.read_bytes())
    report = assess_voices(snapshot, infer_events=True)
    assert report["summary"]["eventAttribution"] == {
        "direct": 18,
        "inferred": 3,
        "partial": 4,
        "missingBank": 0,
        "unknown": 19,
    }
    owners = {r["skinId"]: r for r in report["owners"]}
    assert owners[236001]["eventAttribution"] == "unknown"
    assert owners[122010]["eventAttribution"] == "partial"
    units = {u["category"]: u["eventInheritance"] for u in owners[122010]["units"]}
    # 基础库的两组列表各有 14 个事件，但摘要不同。
    assert units["Darius_Base_VO"] == {"status": "conflict"}
    skin = units["Darius_Skin04_VO"]
    assert skin["sourceSkinId"] == 122004 and skin["witnessSkinId"] == 122009
    assert skin["eventCount"] == 58

    snapshot["references"].reverse()
    summary = assess_voices(snapshot, summary_only=True, infer_events=True)
    assert "owners" not in summary and summary["summary"] == report["summary"]
    assert assess_voices(snapshot, infer_events=True) == report


def test_same_bin_proof_precedes_a_possible_parent_and_does_not_duplicate_media():
    snapshot = unpack((FIXTURES / "12.15-Alistar.json.gz").read_bytes())
    report = assess_voices(snapshot, skin_ids=[12022, 12023], infer_events=True)
    assert report["summary"]["eventDeclarations"]["unknown"] == 2
    assert report["summary"]["eventAttribution"]["inferred"] == 2
    for owner in report["owners"]:
        assert owner["completeMedia"] == 25
        units = {u["eventStatus"]: u for u in owner["units"]}
        source = units["empty-list"]["eventInheritance"]
        assert source["status"] == "same-bin" and source["sourceSkinId"] == owner["skinId"]
        assert source["sourceBin"] == units["complete"]["bin"]
        assert source["sourceUnitSha256"] == units["complete"]["unitSha256"]
        assert source["eventCount"] == 8 and "witnessSkinId" not in source


def test_a_missing_bank_still_takes_priority_over_a_supported_unit():
    snapshot = unpack(EARLY.read_bytes())
    snapshot["references"] = [
        r
        for r in snapshot["references"]
        if (r["skinId"], r["category"], r["role"]) != (122010, "Darius_Base_VO", "events")
    ]
    snapshot["coverage"] = measure(snapshot)
    report = assess_voices(snapshot, skin_ids=[122010], infer_events=True)
    (owner,) = report["owners"]
    assert owner["eventDeclarationsComplete"] is False
    assert owner["eventAttribution"] == "missing-bank"
    assert report["summary"]["eventAttribution"]["missingBank"] == 1
    assert any(u.get("eventInheritance", {}).get("sourceSkinId") == 122004 for u in owner["units"])


def test_an_unselected_dissenting_source_blocks_the_majority():
    snapshot = unpack(EARLY.read_bytes())
    refs = snapshot["references"]
    # 另一组卢锡安语音也有 42 个事件，摘要不同。只改一份佐证，仍有两份相同声明。
    other = next(r for r in refs if r["skinId"] == 236006 and r["eventCount"] == 42)
    for r in refs:
        if r["skinId"] == 236019:
            r["eventsSha256"] = other["eventsSha256"]
    (owner,) = assess_voices(snapshot, skin_ids=[236003], infer_events=True)["owners"]
    assert owner["eventAttribution"] == "unknown"
    assert owner["units"][0]["eventInheritance"] == {"status": "conflict"}


@pytest.mark.parametrize(
    "case, reason",
    [
        ("anonymous", "no-witness"),
        ("same-bin", "no-witness"),
        ("different-audio", "no-witness"),
        ("missing-audio", "unresolved"),
        ("different-count", "count-mismatch"),
        ("invalid-hirc", "unresolved"),
    ],
)
def test_unverified_sources_cannot_complete_the_chain(case, reason):
    snapshot = unpack(EARLY.read_bytes())
    # 只留下母皮肤和一个可能的佐证。其他空列表不能互相证明。
    refs = [r for r in snapshot["references"] if r["skinId"] != 236019]
    snapshot["references"] = refs
    target = [r for r in refs if r["skinId"] == 236003]
    witness = [r for r in refs if r["skinId"] == 236018]
    if case == "anonymous":
        for ref in witness:
            ref["skinId"] = None
    elif case == "same-bin":
        for ref in witness:
            ref["bin"] = target[0]["bin"]
    elif case == "different-audio":
        refs.remove(next(r for r in witness if r["role"] == "audio"))
    elif case == "missing-audio":
        audio = next(r for r in target if r["role"] == "audio")
        audio.update(match="missing", pathHash=None, path=None)
    else:
        event = next(r for r in target if r["role"] == "events")
        bank = next(c for c in snapshot["containers"] if c["pathHash"] == event["pathHash"])
        if case == "different-count":
            bank["eventCount"] = 41
        else:
            bank["issues"] = ["invalid-hirc"]
    snapshot["coverage"] = measure(snapshot)
    (owner,) = assess_voices(snapshot, skin_ids=[236003], infer_events=True)["owners"]
    assert owner["eventAttribution"] == "unknown"
    assert owner["units"][0]["eventInheritance"] == {"status": reason}
