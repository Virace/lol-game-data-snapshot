"""按容器逻辑字节提取原件证据，再按当版 BIN 的声明范围确认预加载。"""

from __future__ import annotations

from collections import defaultdict
from hashlib import sha256

from league_tools import BNK, WPK, FormatError, NativeHIRC, inspect_wem


def _read_media(archive: BNK | WPK) -> list[dict]:
    rows = []
    for record in archive.files:
        # 同号位置可以同时包含不同原件，必须逐条按目录记录读取。
        row = {"id": str(record.id), "length": record.length, "sha256": None, "state": "unknown"}
        try:
            data = archive.read_wem(record)
        except FormatError:
            rows.append(row)
            continue
        row["sha256"] = sha256(data).hexdigest()
        info = inspect_wem(data)
        if info.status == "complete":
            row["state"] = "complete"
        else:
            row["declaredLength"] = info.declared_length
        rows.append(row)
    rows.sort(key=lambda row: (int(row["id"]), row["length"], row["sha256"] or ""))
    return rows


def parse_container(data: bytes) -> dict:
    """返回可按摘要复用的容器事实。complete 只表示 RIFF 声明与原件边界吻合。"""
    result = {
        "kind": "unknown",
        "sha256": sha256(data).hexdigest(),
        "length": len(data),
        "media": [],
    }
    if data.startswith(BNK.FILE_HEADER):
        result["kind"] = "bnk"
        parser = BNK
    elif data.startswith(WPK.FILE_HEADER):
        result["kind"] = "wpk"
        parser = WPK
    else:
        result["issues"] = ["unsupported-container"]
        return result

    try:
        with parser(data) as archive:
            if isinstance(archive, BNK):
                result["bankId"] = str(archive.get_soundbank_id())
                result["version"] = archive.get_soundbank_version()
            else:
                result["version"] = archive.version
            result["media"] = _read_media(archive)
            if any(row["sha256"] is None for row in result["media"]):
                result["issues"] = ["unreadable-media"]
    except FormatError:
        result["issues"] = ["invalid-" + result["kind"]]
        return result

    if parser is BNK:
        # HIRC 独立于 DIDX。事件读取失败时，已核对的原件仍然有效。
        try:
            bank = NativeHIRC.from_stream(data, name="bank").banks["bank"]
            result["eventCount"] = bank.stats()["events"]
            # league-tools 3.0.1 的预读查询仅覆盖 145。132、134 的 Sound
            # 同样用流类型 1 表示预读，不能把这个枚举值外推到未核实的版本。
            if bank.version in (132, 134):
                refs = [
                    (sound.source_id, sound.object_id)
                    for sound in bank.sounds.values()
                    if sound.stream_type == 1 and sound.source_id and not sound.is_silence
                ]
            else:
                refs = [(ref.media_id, ref.sound_id) for ref in bank.prefetch_refs()]
            if refs:
                result["prefetch"] = [
                    {"mediaId": str(media), "soundId": str(sound)} for media, sound in sorted(refs)
                ]
        except FormatError:
            result.setdefault("issues", []).append("invalid-hirc")
    return result


def is_short_record(row: dict) -> bool:
    return row["state"] == "unknown" and 0 < row["length"] < (row.get("declaredLength") or 0)


def confirm_preloads(containers: list[dict], references: list[dict]) -> list[dict]:
    """只确认同一 BIN 音频单元中有事件预读声明的 BNK 短段，不改写缓存。

    声明与短段均不能证明同号 WPK 是该片段的完整版本。这里不建立这种关联。
    """
    banks = defaultdict(list)
    for container in containers:
        if container["kind"] == "bnk":
            banks[container["archive"], container["pathHash"]].append(container)

    units = defaultdict(list)
    for ref in references:
        if ref.get("bin") and ref.get("unitSha256"):
            units[ref["archive"], ref["bin"], ref["unitSha256"]].append(ref)
    confirmed = defaultdict(set)
    for (archive, _, _), refs in units.items():
        if not all(ref.get("pathHash") for ref in refs):
            continue
        events = {r["pathHash"] for r in refs if r["role"] == "events"}
        audio = {
            r["pathHash"]
            for r in refs
            if r["role"] == "audio" and (archive, r["pathHash"]) in banks
        }
        if len(events) != 1 or len(audio) != 1:
            continue
        event_banks = banks.get((archive, events.pop()), [])
        key = (archive, audio.pop())
        if len(event_banks) != 1 or len(banks[key]) != 1:
            continue
        for ref in event_banks[0].get("prefetch", []):
            confirmed[key].add(ref["mediaId"])

    result = []
    for container in containers:
        declared = confirmed.get((container["archive"], container["pathHash"]))
        if container["kind"] != "bnk" or not declared:
            result.append(container)
            continue
        rows = []
        for row in container["media"]:
            if row["id"] in declared and is_short_record(row):
                row = {**row, "state": "preload"}
            rows.append(row)
        result.append({**container, "media": rows})
    return result
