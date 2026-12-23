"""使用已解析的业务记录验证比较规则，二进制格式另以真实清单核验。"""

from copy import deepcopy

import pytest

from lol_game_data_snapshot.compare import compare_snapshots, timeline


def _snapshot(*records: tuple[str, str], patch: str = "16.24") -> dict:
    archive = "DATA/FINAL/Champions/Annie.zh_CN.wad.client"
    path = "VO/en_US/Annie.wpk"
    source = {"archive": archive, "pathHash": "A" * 16}
    return {
        "schemaVersion": 1,
        "rulesRevision": 1,
        "scope": {"language": "zh_CN", "aliases": ["Annie"]},
        "pair": {"channel": "live", "region": "NA1", "platform": "windows", "patch": patch},
        "coverage": {"status": "ready"},
        "champions": [{"id": 1, "alias": "Annie", "skins": [{"id": 1000, "name": "安妮"}]}],
        "archives": [],
        "references": [
            {
                **source,
                "championId": 1,
                "skinId": 1000,
                "role": "audio",
                "language": "zh_CN",
                "declared": path,
                "path": path,
                "bin": "skin0.bin",
                "eventsSha256": "a" * 64,
                "unitSha256": "b" * 64,
            }
        ],
        "containers": [
            {
                **source,
                "kind": "wpk",
                "sha256": "c" * 64,
                "media": [
                    {"id": key, "length": 80, "sha256": digest * 64, "state": "complete"}
                    for key, digest in records
                ],
            }
        ],
        "issues": [],
    }


def test_media_multiplicity_and_shared_ownership() -> None:
    left = _snapshot(("1", "a"), ("1", "b"), ("2", "c"), ("2", "c"))
    right = _snapshot(("1", "b"), ("1", "d"), ("3", "c"))
    for side in (left, right):
        ref = side["references"][0]
        side["references"].extend([ref, {**ref, "skinId": 1001, "bin": "skin1.bin"}])
    report = compare_snapshots(left, right)
    assert {group["skinId"] for group in report["groups"]} == {1000, 1001}
    originals = report["summary"]["originals"]
    assert originals["left"] == {"records": 4, "unique": 3, "uniqueIds": 2}
    assert originals["shared"] == {"records": 2, "unique": 2, "uniqueIds": 1}
    assert originals["removed"] == {"records": 2, "unique": 1}
    assert report["summary"]["byOwner"]["removed"] == 4
    for group in report["groups"]:
        media = group["media"]
        assert media["sameIdChanged"] == [{"id": "1", "count": 1}]
        assert media["renumbered"] == [{"sha256": "c" * 64, "length": 80, "count": 1}]
        assert (media["added"], media["removed"]) == (1, 2)


def test_paths_events_and_catalog_do_not_replace_media() -> None:
    left = _snapshot(("1", "a"))
    right = deepcopy(left)
    right["champions"][0]["skins"][0]["name"] = "新名称"
    left["references"][0].update(path="VO/zh_CN/Annie.wpk", pathHash="D" * 16)
    left["containers"][0]["pathHash"] = "D" * 16
    for side, digest in ((left, "e"), (right, "f")):
        event = dict(side["references"][0], role="events", pathHash="B" * 16, path="events.bnk")
        side["references"].append(event)
        side["containers"].append(
            dict(side["containers"][0], pathHash="B" * 16, kind="bnk", media=[], sha256=digest * 64)
        )
    report = compare_snapshots(left, right)
    assert report["catalog"]["before"][0]["name"] == "安妮"
    groups = {group["role"]: group for group in report["groups"]}
    assert "paths" in groups["audio"] and "events" not in groups["audio"]
    assert "events" in groups["events"]
    assert all(group["media"]["status"] == "unchanged" for group in groups.values())


def test_reassigned_events_change_bindings_without_replacing_audio() -> None:
    left = _snapshot(("1", "a"))
    path = "VO/en_US/Annie2.wpk"
    second = dict(left["references"][0], path=path, declared=path, pathHash="B" * 16)
    left["references"].append(dict(second, unitSha256="c" * 64, eventsSha256="d" * 64))
    left["containers"].append(dict(left["containers"][0], pathHash="B" * 16))
    right = deepcopy(left)
    right["references"][0].update(unitSha256="e" * 64, eventsSha256="d" * 64)
    right["references"][1].update(unitSha256="f" * 64, eventsSha256="a" * 64)
    (group,) = compare_snapshots(left, right)["groups"]
    assert group["bindings"] and "events" not in group and "paths" not in group
    assert group["media"]["status"] == "unchanged"


@pytest.mark.parametrize("cause", ["preload", "unknown", "duplicate", "unassigned"])
def test_uncertain_evidence_never_means_unchanged_or_removed(cause: str) -> None:
    full = _snapshot(("1", "a"))
    partial = deepcopy(full)
    if cause == "duplicate":
        partial["containers"].append(partial["containers"][0])
    elif cause == "unassigned":
        partial["references"][0]["skinId"] = None
    else:
        partial["containers"][0]["media"][0]["state"] = cause
    assert compare_snapshots(partial, partial)["status"] == "unknown"
    delta = compare_snapshots(full, partial)
    assert delta["summary"]["byOwner"]["removed"] == 0
    assert delta["summary"]["originals"]["removed"] is None
    assert delta["groups"][0]["media"]["status"] == "unknown"


def test_timeline_keeps_both_changes_when_endpoints_match() -> None:
    first = _snapshot(("1", "a"), patch="16.9")
    middle = _snapshot(("1", "b"), patch="16.10")
    last = _snapshot(("1", "a"), patch="16.12")
    assert compare_snapshots(first, last)["status"] == "unchanged"
    changes = timeline((first, middle, last), gaps=["16.11"])
    assert [item["summary"]["byOwner"]["sameIdChanged"] for item in changes] == [1, 1]
    assert [item["gaps"] for item in changes] == [[], ["16.11"]]
    last["pair"].update(channel="pbe", region="PBE1")
    with pytest.raises(ValueError):
        timeline([first, last])
    last["scope"]["aliases"] = []
    with pytest.raises(ValueError):
        compare_snapshots(first, last)
