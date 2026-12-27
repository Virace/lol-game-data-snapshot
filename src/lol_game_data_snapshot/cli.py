"""快照生成、校验和离线消费命令。标准输出为 JSON，进度写到标准错误。"""

from __future__ import annotations

import argparse
import logging
import sys
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from . import __version__
from .availability import assess_voices
from .compare import compare_snapshots, timeline
from .discovery import discover_archive
from .library import Library, entries, find_entry
from .pairs import READ_ERRORS, candidates_for_ids, select_pair
from .records import export_records, pack_records
from .refresh import refresh
from .server import open_server
from .snapshot import DIGEST, scope_for, unpack
from .sources import ManifestStore
from .storage import encode, write_atomic, write_json

ROOT = Path(".audio-history")
LOGGER = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lol-game-data-snapshot")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name, help_text):
        cmd = sub.add_parser(name, help=help_text, description=help_text)
        cmd.add_argument(
            "--root", type=Path, default=ROOT, help="local library (default: .audio-history)"
        )
        return cmd

    archive = command("list", "List archived candidates without downloading game manifests")
    probe = command("probe", "Inspect two local RMAN files or IDs without adding an index entry")
    update = command("refresh", "Verify a batch of live patches or one current release")
    for cmd in (archive, probe, update):
        cmd.add_argument("--region", help="Windows region (default: NA1, or PBE1 for PBE)")
        cmd.add_argument("--cache", type=Path, help="cache directory (default: ROOT/cache)")
        cmd.add_argument("--offline", action="store_true", help="forbid archive and CDN requests")
    for cmd in (probe, update):
        cmd.add_argument("--bundles", type=Path, help="local directory of ID.bundle files")
        cmd.add_argument("--workers", type=int, default=6, help="concurrent file reads")
    archive.add_argument("--patch", action="append", help="limit to one patch, repeatable")
    probe.add_argument("--game", required=True)
    probe.add_argument("--lcu", required=True)
    probe.add_argument("--channel", choices=("live", "pbe"), default="live")
    source = update.add_mutually_exclusive_group(required=True)
    source.add_argument("--patch", action="append", help="archived live patch, repeatable")
    source.add_argument("--current", choices=("live", "pbe"))
    selection = update.add_mutually_exclusive_group()
    selection.add_argument("--alias", action="append", help="champion alias, repeatable")
    selection.add_argument(
        "--all-champions", action="store_true", help="scan every champion (large download)"
    )
    update.add_argument("--language", default="zh_CN")
    update.add_argument("--game-dir", type=Path, help="client root containing DATA/FINAL/Champions")
    mode = update.add_mutually_exclusive_group()
    mode.add_argument(
        "--pairs-only",
        action="store_true",
        help="verify pairs and update versions.json without audio analysis",
    )
    mode.add_argument(
        "--rebuild",
        action="store_true",
        help="rebuild even a ready snapshot, using verified caches",
    )

    command("versions", "Rebuild versions.json offline from the existing verified index")
    verify = command("verify", "Verify the index, version list and packages, or one gzip package")
    verify.add_argument("package", type=Path, nargs="?")
    verify.add_argument("--sha256", help="expected compressed digest for a single package")
    availability = command("availability", "Check voice references, complete media and events")
    availability.add_argument("source", help="patch, latest, pbe or a local .json.gz package")
    availability.add_argument("--alias", action="append", help="champion alias, repeatable")
    availability.add_argument(
        "--skin-id", type=int, action="append", help="full skin or chroma ID, repeatable"
    )
    availability.add_argument(
        "--infer-events",
        action="store_true",
        help="show evidence for empty event lists separately from direct declarations",
    )
    availability.add_argument("--summary", action="store_true", help="only print counts and source")
    compare = command("compare", "Compare two patches, latest, pbe or local .json.gz files")
    compare.add_argument("left", nargs="?", default="latest")
    compare.add_argument("right", nargs="?", default="pbe")
    history = command("timeline", "Compare adjacent live snapshots and report known gaps")
    for cmd in (compare, history):
        cmd.add_argument("--output", type=Path, help="write the full report and print a summary")
        cmd.add_argument("--summary", action="store_true", help="only print the summary")
    export = command("export", "Write a live snapshot as fixed-path JSONL to an empty directory")
    export.add_argument("patch")
    export.add_argument("directory", type=Path)
    rebuild = sub.add_parser("pack", help="Rebuild a package from a JSONL export")
    rebuild.add_argument("directory", type=Path)
    rebuild.add_argument("output", type=Path)
    command("rollback", "Restore the previous local index after verification")
    server = command("serve", "Serve verified files on localhost for integration checks")
    server.add_argument("--port", type=int, default=8765)
    return parser


def _emit(value: object) -> None:
    sys.stdout.buffer.write(encode(value) + b"\n")


def _collect(args: argparse.Namespace, lib: Library) -> int:
    cache = args.cache or args.root / "cache"
    if args.command == "list":
        rows = discover_archive(
            region=args.region or "NA1", patches=args.patch, cache=cache, offline=args.offline
        )
        _emit(
            [
                {"patch": key, "candidates": [asdict(c) for c in candidates]}
                for key, candidates in rows.items()
            ]
        )
        return 0
    if args.workers <= 0:
        raise ValueError("workers must be positive")
    if args.bundles and not args.bundles.is_dir():
        raise ValueError("bundle directory not found")
    if args.offline and not args.bundles:
        raise ValueError("offline manifest checks require --bundles")
    store = ManifestStore(cache, bundles=args.bundles, offline=args.offline, workers=args.workers)
    if args.command == "probe":
        candidates = candidates_for_ids(
            store.register(args.game),
            store.register(args.lcu),
            channel=args.channel,
            region=args.region,
        )
        result = select_pair(candidates, store.open, region=args.region, channel=args.channel)
        _emit({**asdict(result), "regionEvidence": "caller", "stats": store.stats})
        return 0 if result.pair else 1
    if not (args.alias or args.all_champions or args.pairs_only):
        raise ValueError("choose --alias NAME, --all-champions or --pairs-only")
    if args.game_dir and not args.game_dir.is_dir():
        raise ValueError("game directory not found")
    results = refresh(
        lib,
        store,
        scope_for(args.language, args.alias or ()),
        patches=args.patch,
        current=args.current,
        region=args.region,
        pairs_only=args.pairs_only,
        rebuild=args.rebuild,
        game_dir=args.game_dir,
    )
    _emit({"results": results, "stats": store.stats})
    return int(
        any(
            "gap" in r
            or "error" in r
            or (not args.pairs_only and r["entry"]["coverage"]["status"] != "ready")
            for r in results
        )
    )


def _package(path: Path, expected: str | None = None) -> dict:
    data = path.read_bytes()
    if expected is None and DIGEST.fullmatch(path.parent.name):
        expected = path.parent.name
    if expected is not None and sha256(data).hexdigest() != expected:
        raise ValueError("compressed snapshot digest mismatch")
    return unpack(data)


def _load_sources(lib: Library, *selectors: str) -> list[tuple[dict, dict | None]]:
    # 同一次查询固定一份目录。独立包不借用同名补丁的刷新状态。
    index = lib.read() if any(not key.endswith(".gz") for key in selectors) else None
    selected = [None if key.endswith(".gz") else find_entry(index, key) for key in selectors]
    return [
        (_package(Path(key)) if entry is None else lib.load(entry), entry)
        for key, entry in zip(selectors, selected, strict=True)
    ]


def _summary(report: dict) -> dict:
    fields = ("left", "right", "status", "summary", "gaps", "stale")
    return {key: report[key] for key in fields if key in report}


def _mark_stale(report: dict, left: dict | None, right: dict | None) -> None:
    for side, item in (("left", left), ("right", right)):
        if item and item["stale"]:
            report.setdefault("stale", {})[side] = item["verifiedAt"]


def _compare(args: argparse.Namespace, lib: Library) -> None:
    summary_only = args.summary and not args.output
    if args.command == "compare":
        (left, first), (right, last) = _load_sources(lib, args.left, args.right)
        report = compare_snapshots(left, right, summary_only=summary_only)
        _mark_stale(report, first, last)
    else:
        index = lib.read()
        gaps = [g["patch"] for g in index["gaps"] if g["channel"] == "live" and g["patch"]]
        gaps.extend(e["pair"]["patch"] for e in index["live"] if "snapshot" not in e)
        selected = [e for e in index["live"] if "snapshot" in e]
        report = timeline(map(lib.load, selected), gaps=gaps, summary_only=summary_only)
        for interval, left, right in zip(report, selected[:-1], selected[1:], strict=True):
            _mark_stale(interval, left, right)
    if args.output:
        write_json(args.output, report)
        report = (
            _summary(report) if args.command == "compare" else [_summary(row) for row in report]
        )
    _emit(report)


def _run(args: argparse.Namespace) -> int:
    if args.command == "pack":
        data, description = pack_records(args.directory)
        write_atomic(args.output, data)
        _emit(description)
        return 0

    lib = Library(args.root)
    if args.command in ("list", "probe", "refresh"):
        return _collect(args, lib)
    if args.command == "versions":
        _emit(lib.rebuild_versions())
    elif args.command == "availability":
        ((snapshot, entry),) = _load_sources(lib, args.source)
        report = assess_voices(
            snapshot,
            aliases=args.alias or (),
            skin_ids=args.skin_id or (),
            summary_only=args.summary,
            infer_events=args.infer_events,
        )
        if entry:
            report.update(stale=entry["stale"], verifiedAt=entry["verifiedAt"])
        _emit(report)
    elif args.command in ("compare", "timeline"):
        _compare(args, lib)
    elif args.command == "verify" and args.package:
        snapshot = _package(args.package, args.sha256)
        _emit({key: snapshot[key] for key in ("pair", "scope", "coverage")})
    elif args.command == "verify":
        if args.sha256 is not None:
            raise ValueError("--sha256 requires a package path")
        index = lib.verify()
        _emit(
            {
                "revision": index["revision"],
                "live": len(index["live"]),
                "pbe": bool(index["pbe"]),
                "packages": sum("snapshot" in entry for entry in entries(index)),
                "gaps": len(index["gaps"]),
            }
        )
    elif args.command == "export":
        snapshot = lib.load(find_entry(lib.read(), args.patch))
        export_records(snapshot, args.directory)
        _emit({"directory": str(args.directory), "pair": snapshot["pair"]})
    elif args.command == "rollback":
        _emit({"revision": lib.rollback()["revision"]})
    elif args.command == "serve":
        if not lib.path.is_file():
            raise ValueError("no index to serve")
        with open_server(lib, args.port) as server:
            LOGGER.info("http://127.0.0.1:%d/audio-data/v1/versions.json", server.server_port)
            LOGGER.info("http://127.0.0.1:%d/audio-data/v1/index.json", server.server_port)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
    return 0


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    args = build_parser().parse_args(argv)
    try:
        return _run(args)
    except (*READ_ERRORS, LookupError, TypeError, AttributeError, EOFError) as exc:
        LOGGER.error("%s", exc)
        return 1
