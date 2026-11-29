import os
import pickle

import numpy as np
import pytest

from mosaic.commands.session import Session
from mosaic.dialogs.add_to_sessions import _add_to_session, _add_to_sessions
from mosaic.formats.session import (
    open_session,
    read_session_meta,
    session_save_path,
    update_session_meta,
)
from mosaic.geometry import Geometry


def _load(path):
    session = Session(quiet=True)
    session.load_session(path)
    return session.resolve("*")


def _sources(path):
    return [g._meta.get("source") for g in _load(path)]


@pytest.fixture
def files(tmp_path):
    out = []
    for name, shift in (("a.xyz", 0.0), ("b.xyz", 10.0)):
        path = tmp_path / name
        pts = np.random.default_rng(0).random((5, 3)) * 5 + shift
        np.savetxt(path, pts, delimiter=",")
        out.append(str(path))
    return out


@pytest.fixture
def empty(tmp_path):
    path = str(tmp_path / "empty.mosaic")
    Session(quiet=True).save_session(path)
    return path


@pytest.fixture
def holding_a(tmp_path, files):
    path = str(tmp_path / "holding.mosaic")
    session = Session(quiet=True)
    session.open(files[0])
    session.save_session(path)
    return path


def test_files_are_added_and_the_session_written(holding_a, files):
    written, added = _add_to_session(holding_a, files)
    assert written == holding_a
    assert added == 2
    sources = _sources(written)
    assert len(sources) == 3
    assert sources[1:] == [os.path.realpath(f) for f in files]


def test_without_replace_an_earlier_import_stays(holding_a, files):
    _add_to_session(holding_a, [files[0]])
    assert _sources(holding_a) == [os.path.realpath(files[0])] * 2


def test_replace_swaps_only_objects_from_the_same_file(tmp_path, files):
    path = str(tmp_path / "mixed.mosaic")
    session = Session(quiet=True)
    session.open(files[0])
    session.open(files[1])
    session.open(files[0])
    session.resolve("*")[2]._meta.pop("source")
    session.save_session(path)

    _add_to_session(path, [files[0]], replace=True)
    sources = _sources(path)
    assert sorted(map(str, sources)) == sorted(
        [
            str(os.path.realpath(files[1])),
            "None",
            str(os.path.realpath(files[0])),
        ]
    )
    assert sources.count(os.path.realpath(files[0])) == 1


def test_replace_matches_equivalent_paths(tmp_path, holding_a, files):
    sub = tmp_path / "sub"
    sub.mkdir()
    relative = os.path.relpath(files[0], sub)
    cwd = os.getcwd()
    os.chdir(sub)
    try:
        _add_to_session(holding_a, [os.path.join("..", "sub", relative)], replace=True)
    finally:
        os.chdir(cwd)
    assert _sources(holding_a) == [os.path.realpath(files[0])]


def test_manual_sampling_scales_the_points(tmp_path, files):
    auto = str(tmp_path / "auto.mosaic")
    manual = str(tmp_path / "manual.mosaic")
    for path in (auto, manual):
        Session(quiet=True).save_session(path)
    _add_to_session(auto, [files[0]])
    _add_to_session(manual, [files[0]], sampling_rate=2.0, offset=1.0)

    base = _load(auto)[0].points
    scaled = _load(manual)[0].points
    np.testing.assert_allclose(scaled, base * 2.0 - 1.0)


def test_rewrite_keeps_other_sections(empty, files):
    update_session_meta(empty, {"tomogram": "t.mrc"})
    _add_to_session(empty, files)
    assert read_session_meta(empty)["tomogram"] == "t.mrc"


def test_legacy_session_is_written_as_mosaic(tmp_path, holding_a, files):
    legacy = str(tmp_path / "old.pickle")
    with open(legacy, "wb") as fh:
        pickle.dump(open_session(holding_a), fh)

    result = _add_to_sessions({legacy: files})
    expected = session_save_path(legacy)
    assert expected != legacy
    assert result.paths == {legacy: expected}
    assert result.added == {expected: 2}
    assert _sources(expected) == [os.path.realpath(f) for f in [files[0], *files]]


def test_failing_file_leaves_session_unchanged_and_others_proceed(
    tmp_path, empty, holding_a, files
):
    with open(empty, "rb") as fh:
        before = fh.read()
    plan = {empty: [files[0], str(tmp_path / "missing.xyz")], holding_a: [files[1]]}

    result = _add_to_sessions(plan)

    assert empty in result.errors
    with open(empty, "rb") as fh:
        assert fh.read() == before
    assert result.paths == {holding_a: holding_a}
    assert result.added == {holding_a: 1}
    assert _sources(holding_a) == [os.path.realpath(f) for f in files]


def test_legacy_session_never_overwrites_an_existing_mosaic(tmp_path, holding_a, files):
    legacy = str(tmp_path / "holding.pickle")
    with open(legacy, "wb") as fh:
        pickle.dump(open_session(holding_a), fh)
    contents = {}
    for path in (legacy, holding_a):
        with open(path, "rb") as fh:
            contents[path] = fh.read()

    result = _add_to_sessions({legacy: files})

    assert legacy in result.errors
    assert result.paths == {}
    for path, before in contents.items():
        with open(path, "rb") as fh:
            assert fh.read() == before


def test_add_to_session_refuses_a_taken_save_target(tmp_path, holding_a, files):
    legacy = str(tmp_path / "holding.pickle")
    with open(legacy, "wb") as fh:
        pickle.dump(open_session(holding_a), fh)
    with pytest.raises(FileExistsError):
        _add_to_session(legacy, files)


def test_replace_keeps_copies_and_merges_of_an_import(tmp_path, files):
    path = str(tmp_path / "derived.mosaic")
    session = Session(quiet=True)
    session.open(files[0])
    session.open(files[1])
    imported, other = session.resolve("*")
    for derived in (
        imported[...],
        imported[np.arange(2)],
        Geometry.merge([imported, other]),
    ):
        session._data.add(derived)
    session.save_session(path)
    kept = [g.uuid for g in session.resolve("*")[1:]]

    for _ in range(2):
        _add_to_session(path, [files[0]], replace=True)
        geometries = _load(path)
        assert [g.uuid for g in geometries[:-1]] == kept
        assert imported.uuid not in [g.uuid for g in geometries]
        assert geometries[-1]._meta["source"] == os.path.realpath(files[0])
