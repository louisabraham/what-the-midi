import argparse
import json
import sys


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="what-the-midi", description="Search a melody in a MIDI collection."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("index", help="index a directory of MIDI files")
    p.add_argument("midi_dir")
    p.add_argument("db_dir")
    p.add_argument("-j", "--jobs", type=int, default=None,
                   help="parser processes (default: number of CPUs)")

    p = sub.add_parser("search", help="search a melody in an index")
    p.add_argument("db_dir")
    p.add_argument("query", help="note names (C4 D#4 Bb) or MIDI numbers (60 63 70)")
    p.add_argument("--octave", action="store_true", help="ignore the octave")
    p.add_argument("--transpose", action="store_true", help="search in all keys")
    p.add_argument("-n", "--limit", type=int, default=10)
    p.add_argument("--json", action="store_true", help="print the raw result")

    p = sub.add_parser("summarize", help="write the arrays of the server primitives (whatthemidi/summary.py)")
    p.add_argument("db_dir")
    p.add_argument("--modes", nargs="*", default=None, help="default: all")

    p = sub.add_parser("serve", help="run the web app")
    p.add_argument("db_dir")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--static", default=None, help="frontend directory (default: web/dist)")

    p = sub.add_parser("static", help="write a static index, for the web app with no server (S3, R2)")
    p.add_argument("db_dir", help="an index, one part or several")
    p.add_argument("out_dir")
    p.add_argument("--modes", nargs="*", default=None, help="default: all; the manifest keeps the modes built before")
    p.add_argument("--leaf", type=int, default=4096, help="suffixes per leaf")
    p.add_argument("--fanout", type=int, default=256, help="children per internal node")
    p.add_argument("--root-max", type=int, default=None, help="children of the root (default: fanout)")
    p.add_argument("--key-min", type=int, default=0, help="values of each key, at least")
    p.add_argument("--part-mib", type=int, default=256,
                   help="size of the files, at most (default 256: a CDN caches them; maximum 4096)")
    p.add_argument("--upload", default=None, metavar="URL",
                   help="s3://bucket/prefix: send each file when it is complete, then delete it (aws CLI)")
    p.add_argument("--jobs", type=int, default=4, help="parallel uploads")

    p = sub.add_parser("sqlite", help="write the SQLite databases of the web app (one per mode, one of files)")
    p.add_argument("db_dir")
    p.add_argument("out_dir")
    p.add_argument("--name", required=True, help="prefix of the database files and ids, e.g. what-the-midi-dev")
    p.add_argument("--modes", nargs="*", default=None, help="default: all")
    p.add_argument("--no-files", action="store_true", help="do not write <name>-files.sqlite")

    p = sub.add_parser("serve-static", help="serve a static index on HTTP, with range requests and CORS")
    p.add_argument("out_dir")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8766)

    args = parser.parse_args(argv)

    if args.command == "index":
        from .index import build

        meta = build(args.midi_dir, args.db_dir, jobs=args.jobs)
        print(json.dumps(meta, indent=1))

    elif args.command == "search":
        from .index import open_database
        from .notes import NoteError, midi_to_name, parse_query

        try:
            notes = parse_query(args.query)
            result = open_database(args.db_dir).search(
                notes, args.octave, args.transpose, args.limit
            )
        except (NoteError, ValueError) as e:
            sys.exit(f"error: {e}")
        if args.json:
            print(json.dumps(result, indent=1))
            return
        print("query:", " ".join(midi_to_name(n) for n in notes))
        files = result["files_total"]
        print(f"{result['total']} matches in {files}{'' if result['files_exact'] else '+'} files")
        for r in result["results"]:
            times = ", ".join(f"{p['sec']:.1f}s" for p in r["positions"])
            print(f"{r['occurrences']:4d}  {r['file']}  ({times})")

    elif args.command == "summarize":
        from pathlib import Path

        from .index import MODES
        from .summary import summarize

        parts = sorted(Path(args.db_dir).glob("part-*")) or [Path(args.db_dir)]
        offset = 0
        for part in parts:
            for mode in args.modes or MODES:
                summarize(part, mode, offset)
            offset += len(json.loads((part / "names.json").read_text()))

    elif args.command == "serve":
        from .server import DEFAULT_STATIC, serve

        serve(args.db_dir, args.host, args.port, args.static or DEFAULT_STATIC)

    elif args.command == "static":
        from .index import MODES
        from .static import build

        stats = build(args.db_dir, args.out_dir, modes=args.modes or MODES, leaf=args.leaf, fanout=args.fanout,
                      root_max=args.root_max, key_min=args.key_min, part_bytes=args.part_mib << 20,
                      upload=args.upload, jobs=args.jobs)
        print(json.dumps(stats, indent=1))

    elif args.command == "sqlite":
        from .index import MODES
        from .sqlite_export import build

        print(json.dumps(build(args.db_dir, args.out_dir, args.name, args.modes or MODES, not args.no_files), indent=1))

    elif args.command == "serve-static":
        from .static import serve

        serve(args.out_dir, args.host, args.port)


if __name__ == "__main__":
    main()
