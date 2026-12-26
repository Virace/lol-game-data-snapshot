"""只验证归属与路径决策。目录哈希来自 10.11 和 16.24 的 Annie 中文包。"""

import pytest

from lol_game_data_snapshot.references import resolve_references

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
