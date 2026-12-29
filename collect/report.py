"""The numbers of the page "Sources" (web/src/Sources.svelte), as JSON.

    uv run collect/run.py report data/db-all   # writes web/src/sources.json

All the numbers come from the catalog of the store and from the index, so
the page is right after each new build.
"""

import json
from pathlib import Path

import numpy as np

from ingest import connect
from sources import BY_NAME

OUT = Path(__file__).resolve().parent.parent / "web" / "src" / "sources.json"


def report(store: Path, db_dir: Path, out: Path = OUT):
    db = connect(store)

    def one(sql):
        return db.execute(sql).fetchone()[0]

    cols = ["name", "files", "dup_bytes", "dup_melody", "short", "errors", "melodies", "notes"]
    collections = []
    for row in db.execute(f"SELECT {', '.join(cols)} FROM sources ORDER BY rowid"):  # the order of the ingest
        r = dict(zip(cols, row))
        s = BY_NAME[r["name"]]
        collections.append(dict(r, title=s.title, homepage=s.homepage, license=s.license, about=s.about,
                                credit=s.credit, credit_url=s.credit_url))

    parts = sorted(db_dir.glob("part-*")) or [db_dir]
    family = np.concatenate([np.load(p / "doc_family.npy") for p in parts])
    texts = sum(len(np.load(p / "text_exact.npy", mmap_mode="r")) for p in parts)
    data = {
        "collections": collections,
        "files": sum(c["files"] for c in collections),
        "different_files": one("SELECT COUNT(*) FROM files"),
        "files_with_voices": one("SELECT COUNT(*) FROM files WHERE status = 'ok'"),
        "short": sum(c["short"] for c in collections),
        "errors": sum(c["errors"] for c in collections),
        "voices": one("SELECT COUNT(*) FROM voices"),
        "titles": one("SELECT COUNT(*) FROM metadata"),
        "melodies": len(family),
        "families": len(np.unique(family)),
        "notes": texts - len(family),  # without the separators
    }
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    return {k: v for k, v in data.items() if k != "collections"}
