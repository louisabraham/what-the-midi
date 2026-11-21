import random
import sys
from pathlib import Path

import numpy as np
import pytest

from tests.conftest import write_midi
from whatthemidi.index import build, open_database, write_index
from whatthemidi.midi import Melody

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "collect"))
from families import group  # noqa: E402


def tune(seed, n):
    """A random melody with varied intervals."""
    rng = random.Random(seed)
    pitches = [60]
    for _ in range(n - 1):
        pitches.append(max(40, min(90, pitches[-1] + rng.choice([-5, -4, -3, -2, -1, 1, 2, 3, 4, 5, 7]))))
    return pitches


A = tune(1, 60)
MELODIES = {  # in file id order: build() sorts the names
    "a.mid": A,
    "b transposed.mid": [p + 5 for p in A],
    "c excerpt.mid": A[10:40],
    "d near copy.mid": A[:57] + [A[56] + 7, A[56] + 9, A[56] + 4],  # another ending
    "e other.mid": tune(2, 60),
    "f medley.mid": tune(3, 270) + A + tune(4, 270),  # contains A, but 10 times longer
}


@pytest.fixture(scope="module")
def db_dir(tmp_path_factory):
    midi_dir = tmp_path_factory.mktemp("family_midi")
    for name, pitches in MELODIES.items():
        write_midi(midi_dir / name, [(False, [(240 * i, p) for i, p in enumerate(pitches)])])
    db_dir = tmp_path_factory.mktemp("family_db")
    build(midi_dir, db_dir, jobs=2, progress=False)
    return db_dir


def test_families(db_dir):
    stats = group(db_dir, jobs=2)
    family = np.load(db_dir / "doc_family.npy")
    assert family.dtype == np.uint32
    # the transposed copy, the excerpt and the near copy join the first file;
    # the other melody and the medley stay alone
    assert family.tolist() == [0, 0, 0, 0, 4, 5]
    assert stats["files"] == 6 and stats["families"] == 3 and stats["grouped"] == 3
    assert stats["edges"]["keys"] >= 1 and stats["edges"]["containment"] >= 1
    db = open_database(db_dir)
    assert db.family(2) == 0 and db.family(5) == 5


def melody(pitches):
    n = len(pitches)
    return Melody(np.array(pitches, dtype=np.uint8), np.arange(n, dtype=np.uint32) * 240, 480,
                  np.array([0], dtype=np.uint32), np.array([500_000], dtype=np.uint32))


def test_families_of_an_index_in_parts(tmp_path):
    """File ids are global: part-000 first, then part-001."""
    other = tune(2, 60)
    write_index(tmp_path / "part-000", ["a", "other"], [melody(A), melody(other)], progress=False)
    write_index(tmp_path / "part-001", ["other transposed", "excerpt of a"],
                [melody([p - 3 for p in other]), melody(A[20:50])], progress=False)
    stats = group(tmp_path, jobs=2)
    assert np.load(tmp_path / "part-000" / "doc_family.npy").tolist() == [0, 1]
    assert np.load(tmp_path / "part-001" / "doc_family.npy").tolist() == [1, 0]
    assert stats["families"] == 2
    assert open_database(tmp_path).families_of([0, 1, 2, 3]) == [0, 1, 1, 0]


def test_attach_has_no_chains_and_no_hubs():
    from families import attach

    # 2 is an excerpt of 1, 1 of 0: 1 joins 0, and 2 stays apart (no chain)
    assert attach(np.arange(3), np.array([[1, 0], [2, 1]])).tolist() == [0, 0, 2]
    # 6 excerpt families of one container (a medley): none joins it
    hub = np.array([[i, 0] for i in range(1, 7)])
    assert attach(np.arange(7), hub, max_excerpts=5).tolist() == list(range(7))
    assert attach(np.arange(7), hub, max_excerpts=6).tolist() == [0] * 7
    # a family of 3 files (1, 2, 3) does not join a container family of 1 file
    assert attach(np.array([0, 1, 1, 1]), np.array([[1, 0]])).tolist() == [0, 1, 1, 1]
