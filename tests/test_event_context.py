"""共享库冲突的原件对照。快照只保存声明和容器摘要。

10.11 Graves       7eb5e1c22631df8b6a9f464e13c615f3185448ef
11.20 Amumu、Sona  d59b34e9d9c0e79444f6793a99c1e2fad45339ae
按完整英雄 WAD 截取元数据。预期来自 BIN 名称和事件 BNK 中的 HIRC 对象 ID。
"""

from pathlib import Path

import pytest

from lol_game_data_snapshot.availability import assess_voices
from lol_game_data_snapshot.snapshot import measure, unpack

SAMPLES = Path(__file__).parent / "fixtures" / "voices"
GRAVES = SAMPLES / "10.11-Graves.json.gz"
MIXED = SAMPLES / "11.20-Amumu-Sona.json.gz"


def test_base_context_matches_the_event_bank_despite_more_skin_specific_declarations():
    snapshot = unpack(GRAVES.read_bytes())
    # 104000 和 104025 都列出 10 项。前者全中，后者只命中 2 项且另有专属库。
    report = assess_voices(snapshot, infer_events=True)
    assert report["summary"]["eventAttribution"] == {
        "direct": 17,
        "inferred": 18,
        "partial": 0,
        "missingBank": 0,
        "unknown": 0,
    }
    owners = {o["skinId"]: o for o in report["owners"]}
    assert owners[104025]["eventAttribution"] == "direct"
    for skin in (104001, 104026):
        owner = owners[skin]
        assert owner["eventDeclarationsComplete"] is None
        assert owner["eventAttribution"] == "inferred"
        (unit,) = owner["units"]
        assert unit["eventCount"] == 0 and unit["eventStatus"] == "empty-list"
        proof = unit["eventInheritance"]
        assert proof["status"] == "base-context"
        assert proof["sourceSkinId"] == 104000 and proof["eventCount"] == 10
        assert proof["eventsSha256"] == (
            "a11017d63784e8b983eb11005d27b743eb4a71f86e8c88b85dcf0a786b8f42fa"
        )
        assert proof["sourceUnitSha256"] == owners[104000]["units"][0]["unitSha256"]
    snapshot["references"].reverse()
    filtered = assess_voices(snapshot, infer_events=True, skin_ids=[104026])
    assert filtered["owners"] == [owners[104026]]
    assert filtered["summary"]["eventDeclarations"]["unknown"] == 1


def test_category_and_additional_declaration_do_not_override_the_single_voice_unit():
    snapshot = unpack(MIXED.read_bytes())
    report = assess_voices(snapshot, infer_events=True)
    owners = {o["skinId"]: o for o in report["owners"]}
    # 阿木木 32024 并列 8 与 10 项。娑娜 37010 把 64 项 SFX 也指向同一个 VO 库。
    for skin, base, count in ((32001, 32000, 10), (37001, 37000, 37), (37008, 37000, 37)):
        (unit,) = owners[skin]["units"]
        proof = unit["eventInheritance"]
        assert proof["status"] == "base-context"
        assert proof["sourceSkinId"] == base and proof["eventCount"] == count
    for skin in (37004, 37010):
        assert owners[skin]["eventAttribution"] == "unknown"
        empty = next(u for u in owners[skin]["units"] if u["eventStatus"] == "empty-list")
        assert empty["eventInheritance"] == {"status": "conflict"}


@pytest.mark.parametrize(
    "change", ["single", "incomplete", "missing", "broken-bank", "no-base", "count"]
)
def test_filtering_cannot_hide_a_competing_or_unverified_declaration(change):
    snapshot = unpack(GRAVES.read_bytes())
    refs = snapshot["references"]
    extra = [r for r in refs if r["skinId"] == 104025 and r["category"] == "Graves_Skin25_VO"]
    event = next(r for r in extra if r["role"] == "events")
    if change == "single":
        snapshot["references"] = [r for r in refs if r not in extra]
    elif change == "incomplete":
        refs.remove(event)
    elif change == "missing":
        event.update(match="missing", path=None, pathHash=None)
    elif change == "broken-bank":
        bank = next(b for b in snapshot["containers"] if b["pathHash"] == event["pathHash"])
        bank["issues"] = ["invalid-hirc"]
    elif change == "no-base":
        for skin in snapshot["champions"][0]["skins"]:
            skin["isBase"] = False
    else:
        path = next(r["pathHash"] for r in refs if r["skinId"] == 104000 and r["role"] == "events")
        next(b for b in snapshot["containers"] if b["pathHash"] == path)["eventCount"] = 11
    snapshot["coverage"] = measure(snapshot)
    (owner,) = assess_voices(snapshot, infer_events=True, skin_ids=[104001])["owners"]
    assert owner["eventAttribution"] == "unknown"
    assert owner["units"][0]["eventInheritance"] == {"status": "conflict"}


def test_a_disagreeing_parent_can_block_only_its_own_chroma():
    snapshot = unpack(GRAVES.read_bytes())
    # 受控反例。仅改目录亲缘，让 104026 的母皮肤直接给出另一份声明。
    skins = {s["id"]: s for s in snapshot["champions"][0]["skins"]}
    original = skins[104007]["chromas"]
    chroma = next(c for c in original if c["id"] == 104026)
    original.remove(chroma)
    skins[104025]["chromas"].append(chroma)
    report = assess_voices(snapshot, skin_ids=[104001, 104026], infer_events=True)
    owners = {o["skinId"]: o for o in report["owners"]}
    assert owners[104001]["eventAttribution"] == "inferred"
    assert owners[104026]["eventAttribution"] == "unknown"
    assert owners[104026]["units"][0]["eventInheritance"] == {"status": "conflict"}
