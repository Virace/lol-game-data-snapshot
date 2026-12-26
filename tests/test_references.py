"""验证归属与路径决策。目录哈希取自对应补丁的中文包。"""

import pytest

from lol_game_data_snapshot.references import annotate_bank_copies, resolve_references

ARCHIVE = "DATA/FINAL/Champions/Annie.zh_CN.wad.client"
BASE = "ASSETS/Sounds/Wwise2016/VO/en_US/Characters/Annie/Skins/Base/Annie_Base_VO_"
WPK = BASE + "audio.wpk"
EVENTS = BASE + "events.bnk"
OLD_WPK = 0x08EA52F59A09C354
NEW_WPK = 0x9889479EB73E8933
NEW_EVENTS = 0x2974D5A8D5BC1864
ANNIE = {"id": 1, "alias": "Annie", "skins": [{"id": 1000}]}


def skin(number, *paths):
    return {
        "alias": "Annie",
        "bin": f"data/characters/annie/skins/skin{number}.bin",
        "skinNumber": number,
        "refs": [{"declared": path} for path in paths],
    }


def resolve(skins, hashes, champion=ANNIE, language="zh_CN"):
    return resolve_references(
        {"skins": skins, "issues": []},
        [champion],
        ARCHIVE.replace("zh_CN", language),
        hashes,
        language,
    )


@pytest.mark.parametrize("key,segment", [(OLD_WPK, "zh_CN"), (NEW_WPK, "en_US")])
def test_archive_language_is_independent_of_the_matching_segment(key, segment):
    (ref,), issues = resolve([skin(0, WPK)], [key])
    assert not issues
    assert (ref["declared"], ref["path"], ref["language"]) == (
        WPK,
        WPK.replace("en_US", segment),
        "zh_CN",
    )
    assert ref["pathHash"] == f"{key:016X}"


def test_en_us_uses_one_candidate_and_never_guesses_a_missing_entry():
    (found, missing), issues = resolve([skin(0, WPK, EVENTS)], [NEW_WPK], language="en_US")
    assert found["path"] == WPK
    assert missing["pathHash"] is None
    assert [issue["code"] for issue in issues] == ["missing-path"]
    assert len(issues[0]["candidates"]) == 1


@pytest.mark.parametrize(
    "hashes,reason",
    [([OLD_WPK, NEW_WPK], "ambiguous"), ([OLD_WPK, OLD_WPK], "duplicate")],
)
def test_non_unique_hits_leave_evidence_without_assigning_a_path(hashes, reason):
    (ref,), (issue,) = resolve([skin(0, WPK)], hashes)
    assert ref["pathHash"] is None and ref["match"] == reason
    assert sum(option["count"] for option in issue["candidates"]) == 2


def test_conflicting_language_segments_in_one_archive_are_not_resolved_by_order():
    refs, issues = resolve([skin(0, EVENTS, WPK)], [OLD_WPK, NEW_EVENTS])
    assert all(ref["path"] is None for ref in refs)
    assert {issue["declared"] for issue in issues} == {EVENTS, WPK}


def test_shared_bank_keeps_chroma_and_unmapped_bin_without_fabricating_a_skin():
    champion = {**ANNIE, "skins": [{"id": 1013, "chromas": [{"id": 1014}]}]}
    refs, issues = resolve([skin(n, WPK) for n in (13, 14, 21)], [NEW_WPK], champion)
    assert [ref["skinId"] for ref in refs] == [1013, 1014, None]
    assert {ref["path"] for ref in refs} == {WPK}
    assert [issue["code"] for issue in issues] == ["unknown-skin"]


def test_same_path_requires_identical_bank_and_never_transfers_ownership():
    # 15.17 的两个 WAD 都有这份事件库。只有 Lux 的皮肤 99007 声明了它。
    lux = "DATA/FINAL/Champions/Lux.zh_CN.wad.client"
    ruby = "DATA/FINAL/Champions/Ruby_Lux.zh_CN.wad.client"
    entry = {"pathHash": "5FFFEB36EA997C73"}
    bank = {
        **entry,
        "kind": "bnk",
        "length": 79549,
        "sha256": "1bdd604fea85d9c9349dc9f89d64b3c0edabcc1ca3c921785a16f79275eebc1c",
    }
    ref = {
        **entry,
        "archive": lux,
        "championId": 99,
        "skinId": 99007,
        "category": "Lux_Skin07_VO",
        "role": "events",
        "path": "ASSETS/Sounds/Wwise2016/VO/en_US/Characters/Lux/Skins/Skin07/Lux_Skin07_VO_events.bnk",
    }
    issue = {"code": "unassigned-container", "archive": ruby, **entry}
    snapshot = {
        "archives": [{"path": name, "entries": [entry]} for name in (lux, ruby)],
        "containers": [{**bank, "archive": name} for name in (lux, ruby)],
        "references": [ref.copy()],
        "issues": [issue.copy()],
    }
    annotate_bank_copies(snapshot)
    (match,) = snapshot["issues"][0]["matchingBanks"]
    assert (match["archive"], match["skinIds"]) == (lux, [99007])
    assert snapshot["references"] == [ref]
    snapshot["issues"] = [issue.copy()]
    snapshot["containers"][1]["sha256"] = "0" * 64
    annotate_bank_copies(snapshot)
    assert snapshot["issues"] == [issue]
