from contextlib import nullcontext
from dataclasses import replace

import pytest

from lol_game_data_snapshot import discovery, pairs
from lol_game_data_snapshot.pairs import Candidate, candidates_for_ids, select_pair, validate_pair


@pytest.fixture
def open_builds(monkeypatch):
    """只模拟已查明的真实构建，不代替真实 RMAN 文件验证。"""
    monkeypatch.setattr(pairs, "inspect_build", lambda actual, side, manifest_id: actual)

    def make_opener(*records):
        builds = {record.id: record.build for record in records}
        return lambda token: nullcontext(builds[token])

    return make_opener


def test_prioritize_exact_lcu_and_merge_sources(open_builds):
    # 固定 NA1 归档的 16.23 同时有完整构建相同及修订更新的大厅。
    game = Candidate("game", "B0ED5C855D4CB960", "16.23.8418428", ("archive",))
    exact = Candidate("lcu", "94D2C083D5806B65", "16.23.841.8428", ("archive",))
    newer = Candidate("lcu", "C6D6240C704B9A8F", "16.23.843.1362", ("archive",))
    records = [replace(game, sources=("riot",)), newer, game, exact]
    opener = open_builds(game, exact, newer)
    first = select_pair(records, opener)
    assert first == select_pair(reversed(records), opener)
    assert first.pair["lcu"]["id"] == exact.id
    assert first.pair["game"]["sources"] == ["archive", "riot"]


def test_numeric_ranking_and_verified_builds(open_builds):
    game = Candidate("game", "000000000000000A", "11.2.1000000", ("archive",))
    old = Candidate("game", "000000000000000B", "11.2.999999", ("archive",))
    lcu = Candidate("lcu", "000000000000000C", "11.2.100.876", ("archive",))
    result = select_pair([old, lcu, game], open_builds(old, game, lcu))
    assert result.pair["game"]["id"] == game.id
    assert result.pair["lcu"]["build"] == "11.2.1000876"
    mismatched = select_pair([game, lcu], open_builds(game, replace(lcu, build="11.3.1000001")))
    assert mismatched.pair is None
    assert mismatched.gap["side"] == "lcu"


def test_same_build_needs_unique_regional_release(open_builds):
    first = Candidate("game", "671E435C28CABE31", "14.9.5798615", ("archive",))
    second = replace(first, id="B4C490B7E6BA0ED6")
    lcu = Candidate("lcu", "093735C19355B56C", "14.9.580.2108", ("archive",))
    opener = open_builds(first, second, lcu)
    result = select_pair([first, second, lcu], opener)
    assert result.pair is None
    assert result.gap["side"] == "game"
    assert {entry["id"] for entry in result.failures} == {first.id, second.id}
    published = select_pair([first, replace(second, published=True), lcu], opener)
    assert published.pair["game"]["id"] == second.id


@pytest.mark.parametrize(
    "wrong_scope",
    [
        {"region": "EUW1"},
        {"channel": "pbe", "region": "PBE1"},
        {"platform": "macos"},
    ],
)
def test_missing_same_scope_does_not_borrow_a_manifest(wrong_scope):
    game, lcu = candidates_for_ids("0b0f3c271a92c902", "B7BB62282C6C68D2")
    result = select_pair(
        [game, replace(lcu, **wrong_scope)], lambda _: pytest.fail("missing LCU"), patch="10.11"
    )
    assert result.pair is None
    assert result.gap["patch"] == "10.11"
    assert result.gap["side"] == "lcu"


def test_manual_pair_requires_both_actual_builds_and_keeps_leading_zero(open_builds):
    game, lcu = candidates_for_ids("0b0f3c271a92c902", "B7BB62282C6C68D2")
    opener = open_builds(replace(game, build="10.11.3233164"), replace(lcu, build="10.11.3222991"))
    pair = select_pair([game, lcu], opener).pair
    assert pair["game"]["id"] == "0B0F3C271A92C902"
    assert pair["patch"] == "10.11"
    with pytest.raises(ValueError):
        validate_pair({**pair, "patch": "10.10"})
    with pytest.raises(ValueError):
        validate_pair({**pair, "channel": "pbe"})


def test_unavailable_new_pbe_cannot_reactivate_old_release(open_builds):
    newest = Candidate(
        "game", "AAA894DE080950FA", "17.1.8493427", ("riot",), "pbe", "PBE1", published=True
    )
    old = replace(newest, id="3D206E9868187407", build="16.24.8447084")
    lcu = replace(old, side="lcu", id="0000000000000001")
    records = [old, lcu, newest]
    opener = open_builds(*records)
    assert select_pair(records, opener, channel="pbe").gap["side"] == "lcu"
    assert select_pair(records, opener, channel="pbe", patch="16.24").pair is None

    def interrupted(token):
        if token == newest.id:
            raise OSError(2, "unavailable", "private-path")
        return opener(token)

    failed = select_pair(records, interrupted, channel="pbe")
    assert failed.gap["side"] == "game"
    assert "private-path" not in str(failed)


def test_offline_archive_missing_cannot_access_network(tmp_path, monkeypatch):
    monkeypatch.setattr(discovery, "urlopen", lambda *a, **kw: pytest.fail("offline"))
    with pytest.raises(discovery.DiscoveryError):
        discovery.discover_archive(patches=["10.11"], cache=tmp_path, offline=True)
