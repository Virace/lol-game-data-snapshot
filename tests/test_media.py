import struct
from hashlib import sha256

import pytest

from lol_game_data_snapshot.media import confirm_preloads, parse_container


def test_wpk_preserves_same_id_positions_and_short_originals() -> None:
    # 按 r3d2 目录格式缩减为三个同名位置，只检查原件边界与次数，不代表可解码音频。
    full = b"RIFF\x08\0\0\0WAVEabcd"
    short = full[:12]
    table = struct.pack("<4sII3I", b"r3d2", 1, 3, 24, 46, 68)
    table += b"".join(
        struct.pack("<III", start, length, 5) + "7.wem".encode("utf-16le")
        for start, length in ((90, 16), (106, 12), (118, 16))
    )
    media = parse_container(table + full + short + full)["media"]
    assert [(row["id"], row["length"], row["sha256"], row["state"]) for row in media] == [
        ("7", 12, sha256(short).hexdigest(), "unknown"),
        ("7", 16, sha256(full).hexdigest(), "complete"),
        ("7", 16, sha256(full).hexdigest(), "complete"),
    ]


@pytest.mark.parametrize(
    "version,stream,memory,preload",
    [(132, 1, 1287, True), (134, 1, 1287, True), (134, 2, 1311, False)],
)
def test_legacy_bank_stream_type_identifies_prefetch(version, stream, memory, preload):
    # 10.11、15.3、15.4 Urgot 皮肤 1 的同号 Sound，按 HIRC 字段缩减。
    # 前两版 DIDX 的 1,287 字节与 WPK 前缀一致。15.4 仍有内存长度，已无短段。
    header = struct.pack("<4sIII16x", b"BKHD", 24, version, 1615077413)
    sound = struct.pack("<IIBIIB", 728043708, 262145, stream, 1533623160, memory, 0)
    hirc = struct.pack("<4sIIBI", b"HIRC", len(sound) + 9, 1, 2, len(sound)) + sound
    bank = parse_container(header + hirc)
    assert "issues" not in bank
    expected = [{"mediaId": "1533623160", "soundId": "728043708"}] if preload else []
    assert bank.get("prefetch", []) == expected


def test_preload_requires_a_short_record_and_its_own_event_declaration() -> None:
    # 16.24 Viktor 皮肤 24 的两个 Sound 指向同一预读位置。此处只保留关联所需字段。
    scope = {"archive": "Viktor.wad.client", "bin": "skin24.bin", "unitSha256": "group"}
    audio = {**scope, "role": "audio", "pathHash": "53F47929D59DFC15"}
    events = {**scope, "role": "events", "pathHash": "D8C2E8C8B17581F7"}
    short = {"id": "966553712", "length": 2120, "declaredLength": 211536, "state": "unknown"}
    full = {"id": "966553712", "length": 211536, "state": "complete"}
    banks = [
        {**audio, "kind": "bnk", "media": [short, full]},
        {
            **events,
            "kind": "bnk",
            "media": [],
            "prefetch": [
                {"mediaId": "966553712", "soundId": "856959277"},
                {"mediaId": "966553712", "soundId": "884861646"},
            ],
        },
    ]
    confirmed = confirm_preloads(banks, [audio, events])
    assert [row["state"] for row in confirmed[0]["media"]] == ["preload", "complete"]
    other = {**events, "unitSha256": "other"}
    unconfirmed = confirm_preloads(banks, [audio, other])
    assert unconfirmed[0]["media"][0]["state"] == "unknown"
