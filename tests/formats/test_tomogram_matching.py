import os
import pickle
import re

import pytest

from mosaic.formats.session import read_session_meta, write_session
from mosaic.formats.tomogram_matching import (
    NO_TOMOGRAM,
    LinkRow,
    LinkWriteResult,
    Match,
    build_rows,
    detect_key,
    entries,
    initial_folder,
    is_warning,
    link_summary,
    match_tomograms,
    pending_changes,
    resolve_note,
    scan_files,
    scan_tomograms,
    status_text,
    write_tomogram_links,
)

DETECT_CASES = [
    ("TS_012_membrane", ["TS_012", "TS_013"], "TS_012"),
    ("TS_012_rec_bin4_seg", ["TS_012_rec_bin4", "TS_013_rec_bin4"], "TS_012_rec_bin4"),
    ("TS_012_seg", ["TS_012_bin4", "TS_013_bin4"], "TS_012_bin4"),
    ("TS_12_seg", ["TS_012", "TS_013"], "TS_012"),
    ("ts_012_SEG", ["TS_012.MRC", "TS_013.MRC"], "TS_012.MRC"),
    ("2024_TS_002_seg", ["2024_TS_001", "2024_TS_002"], "2024_TS_002"),
    ("TS_013.v2_seg", ["TS_012.v2.MRC", "TS_013.v2.MRC"], "TS_013.v2.MRC"),
]


@pytest.mark.parametrize("session, tomos, expected", DETECT_CASES)
def test_detected_key_matches(session, tomos, expected):
    sessions = [f"/s/{session}.mosaic"]
    paths = [f"/t/{t}" if "." in t else f"/t/{t}.mrc" for t in tomos]
    (m,) = match_tomograms(sessions, paths, key=detect_key(sessions, paths))
    assert m.status == "matched" and os.path.basename(m.tomogram).startswith(expected)


def test_detect_prefers_key_pairing_most_sessions():
    names = ["PR8-TS10", "PR8-TS17", "PR8oligo-TS33.st"]
    sessions = [f"/s/{n}_10.mosaic" for n in names]
    tomos = [f"/t/{n}_20.00Apx.mrc" for n in names]
    assert detect_key(sessions, tomos) == r"TS\d+"


def test_detect_returns_none_without_pairs():
    assert detect_key(["/s/a_1.mosaic"], ["/t/b.mrc"]) is None
    assert detect_key(["/s/a_1.mosaic"], []) is None


def test_detect_escapes_text():
    tomos = ["/t/a+b.12.mrc", "/t/c.12.mrc"]
    assert detect_key(["/s/a+b.12_seg.mosaic"], tomos) == r"a\+b\.\d+"


def test_detect_suggests_key_when_all_sessions_ambiguous():
    sessions = ["/s/TS_012_MemBrain_seg.mosaic", "/s/TS_013_MemBrain_seg.mosaic"]
    tomos = [f"/t/TS_01{i}.{kind}.mrc" for i in (2, 3) for kind in ("rec", "denoised")]
    key = detect_key(sessions, tomos)
    statuses = [m.status for m in match_tomograms(sessions, tomos, key=key)]
    assert statuses == ["ambiguous", "ambiguous"]


def test_detect_prefers_readable_key_on_ties():
    names = ["PR8-TS10_10.00Apx", "PR8-TS17_10.00Apx"]
    sessions = [f"/s/{n}_MemBrain_seg.mosaic" for n in names]
    tomos = [f"/t/{n}.mrc" for n in names]
    assert detect_key(sessions, tomos) == r"TS\d+"


def test_detect_respects_case_sensitivity():
    sessions = ["/s/ts_012_seg.mosaic", "/s/ts_013_seg.mosaic"]
    tomos = ["/t/TS_012.mrc", "/t/TS_013.mrc"]
    assert detect_key(sessions, tomos) == r"ts_\d+"
    key = detect_key(sessions, tomos, case_sensitive=True)
    matches = match_tomograms(sessions, tomos, key=key, case_sensitive=True)
    assert [m.status for m in matches] == ["matched", "matched"]


def test_detect_ignores_parts_unique_to_one_session():
    sessions = [f"/s/TS_00{i}_{h}_seg.mosaic" for i, h in ((1, "a3f9"), (2, "b7e1"))]
    tomos = ["/t/TS_001.mrc", "/t/TS_002.mrc"]
    assert detect_key(sessions, tomos) == r"TS_\d+"


def test_empty_key_matches_nothing():
    (m,) = match_tomograms(["/s/TS_012.mosaic"], ["/t/TS_012.mrc"], key="")
    assert m.status == "missing"


def test_results_follow_session_order():
    ms = match_tomograms(
        ["/s/TS_013_x.mosaic", "/s/TS_012_x.mosaic"],
        ["/t/TS_012.mrc", "/t/TS_013.mrc"],
        key=r"TS_\d+",
    )
    assert [m.tomogram for m in ms] == ["/t/TS_013.mrc", "/t/TS_012.mrc"]


def test_nested_folder_names(tmp_path):
    for run in ("TS_012", "TS_013"):
        (tmp_path / run).mkdir()
        (tmp_path / run / "tomogram.mrc").write_bytes(b"")
    tomos = scan_tomograms(str(tmp_path), recursive=True)
    (m,) = match_tomograms(
        ["/s/TS_013_membrane.mosaic"], tomos, root=str(tmp_path), key=r"TS_\d+"
    )
    assert m.tomogram == str(tmp_path / "TS_013" / "tomogram.mrc")


def test_scan_skips_non_volumes_and_keeps_zarr(tmp_path):
    for name in ("a.mrc", "b.star", "c.mosaic", "d.txt", "F.MRC"):
        (tmp_path / name).write_bytes(b"")
    (tmp_path / "e.zarr" / "0").mkdir(parents=True)
    (tmp_path / "e.zarr" / "0" / "chunk.mrc").write_bytes(b"")
    found = scan_tomograms(str(tmp_path), recursive=True)
    assert [os.path.basename(p) for p in found] == ["a.mrc", "e.zarr", "F.MRC"]


def test_scan_not_recursive(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.mrc").write_bytes(b"")
    (tmp_path / "b.mrc").write_bytes(b"")
    assert scan_tomograms(str(tmp_path)) == [str(tmp_path / "b.mrc")]


def test_zarr_name_strips_suffix():
    (m,) = match_tomograms(
        ["/s/TS_013_seg.mosaic"], ["/t/TS_012.zarr", "/t/TS_013.zarr"], key=r"TS_\d+"
    )
    assert m.tomogram == "/t/TS_013.zarr"


@pytest.mark.parametrize(
    "key, session, tomo",
    [
        (r"TS_\d+", "TS_012_membrane", "TS_012_rec"),
        (r"TS_\d+", "TS_12_membrane", "TS_012_rec"),
        (r"TS_(\d+)", "TS_12_membrane", "TS_012_rec"),
        (r"(?:TS|tomo)_(\d+)", "TS_012_membrane", "tomo_012"),
        (r"ts_\d+", "TS_012_membrane", "ts_012_rec"),
    ],
)
def test_key_matches(key, session, tomo):
    tomos = [f"/t/{tomo}.mrc", "/t/TS_013_rec.mrc", "/t/tomo_013.mrc"]
    (m,) = match_tomograms([f"/s/{session}.mosaic"], tomos, key=key)
    assert m.status == "matched" and m.tomogram == tomos[0]


def test_key_without_groups_compares_whole_match():
    (m,) = match_tomograms(
        ["/s/TS_012_membrane.mosaic"], ["/t/tomo_012.mrc"], key=r"(?:TS|tomo)_\d+"
    )
    assert m.status == "missing"


@pytest.mark.parametrize(
    "key, case_sensitive, status",
    [
        (r"ts_\d+", False, "matched"),
        (r"ts_\d+", True, "missing"),
        (r"(?i)ts_\d+", False, "matched"),
        (r"(?i)ts_\d+", True, "missing"),
    ],
)
def test_key_case_sensitivity(key, case_sensitive, status):
    (m,) = match_tomograms(
        ["/s/TS_012_seg.mosaic"],
        ["/t/ts_012.mrc"],
        key=key,
        case_sensitive=case_sensitive,
    )
    assert m.status == status


def test_key_ambiguous_and_missing():
    tomos = ["/t/TS_012_b.mrc", "/t/TS_012_a.mrc", "/t/TS_013.mrc", "/t/other.mrc"]
    ms = match_tomograms(
        ["/s/TS_012_seg.mosaic", "/s/TS_099_seg.mosaic", "/s/other.mosaic"],
        tomos,
        key=r"TS_\d+",
    )
    assert [m.status for m in ms] == ["ambiguous", "missing", "missing"]
    assert ms[0].candidates == ("/t/TS_012_b.mrc", "/t/TS_012_a.mrc")
    assert ms[0].tomogram is None and ms[1].candidates == ()


def test_key_searches_name_relative_to_root(tmp_path):
    for run in ("TS_012", "TS_013"):
        (tmp_path / run).mkdir()
        (tmp_path / run / "tomogram.mrc").write_bytes(b"")
    tomos = scan_tomograms(str(tmp_path), recursive=True)
    sessions = ["/s/TS_013_membrane.mosaic"]
    (m,) = match_tomograms(sessions, tomos, root=str(tmp_path), key=r"TS_\d+")
    assert m.tomogram == str(tmp_path / "TS_013" / "tomogram.mrc")
    (m,) = match_tomograms(sessions, tomos, key=r"TS_\d+")
    assert m.status == "missing"


def test_invalid_key_raises():
    with pytest.raises(re.error):
        match_tomograms(["/s/TS_012.mosaic"], ["/t/TS_012.mrc"], key="TS_(")


@pytest.mark.parametrize(
    "current, candidates, selection, expected",
    [
        (None, ("/t/a.mrc",), "/t/a.mrc", "New"),
        ("/t/a.mrc", ("/t/a.mrc",), "/t/a.mrc", "Linked"),
        ("/t/old.mrc", ("/t/a.mrc",), "/t/a.mrc", "Replaced"),
        ("/t/old.mrc", (), NO_TOMOGRAM, "Removed"),
        (None, ("/t/a.mrc",), NO_TOMOGRAM, "Skipped"),
        (None, ("/t/a.mrc", "/t/b.mrc"), None, "2 candidates"),
        (None, (), None, "No match"),
    ],
)
def test_status_text(current, candidates, selection, expected):
    row = LinkRow("/s/x.mosaic", current, candidates, selection)
    assert status_text(row) == expected
    assert is_warning(row) == (expected in ("2 candidates", "No match"))


def test_entries_order():
    row = LinkRow(
        "/s/x.mosaic", "/old/x.mrc", ("/t/a.mrc", "/t/b.mrc"), "/elsewhere/c.mrc"
    )
    assert entries(row) == ["/t/a.mrc", "/t/b.mrc", "/old/x.mrc", "/elsewhere/c.mrc"]
    row = LinkRow("/s/x.mosaic", "/t/a.mrc", ("/t/a.mrc",), "/t/a.mrc")
    assert entries(row) == ["/t/a.mrc"]


def test_build_rows_replaces_by_default_and_sorts_attention_first():
    matches = [
        Match("/s/TS_2.mosaic", "/t/2.mrc", ("/t/2.mrc",), "matched"),
        Match("/s/TS_10.mosaic", None, (), "missing"),
        Match("/s/TS_1.mosaic", "/t/1.mrc", ("/t/1.mrc",), "matched"),
        Match("/s/TS_3.mosaic", None, ("/t/a", "/t/b"), "ambiguous"),
        Match("/s/TS_4.mosaic", "/t/4_new.mrc", ("/t/4_new.mrc",), "matched"),
    ]
    rows = build_rows(
        matches, {"/s/TS_4.mosaic": "/t/4_old.mrc", "/s/TS_2.mosaic": "/t/2.mrc"}
    )
    assert [r.session for r in rows] == [
        "/s/TS_3.mosaic",
        "/s/TS_4.mosaic",
        "/s/TS_10.mosaic",
        "/s/TS_1.mosaic",
        "/s/TS_2.mosaic",
    ]
    assert [status_text(r) for r in rows] == [
        "2 candidates",
        "Replaced",
        "No match",
        "New",
        "Linked",
    ]
    assert pending_changes(rows) == {
        "/s/TS_4.mosaic": "/t/4_new.mrc",
        "/s/TS_1.mosaic": "/t/1.mrc",
    }
    assert resolve_note(rows) == "2 to resolve"


def test_choosing_again_is_the_undo():
    (row,) = build_rows(
        [Match("/s/a.mosaic", "/t/new.mrc", ("/t/new.mrc",), "matched")],
        {"/s/a.mosaic": "/t/old.mrc"},
    )
    row.selection = NO_TOMOGRAM
    assert pending_changes([row]) == {"/s/a.mosaic": None}
    row.selection = "/t/old.mrc"
    assert pending_changes([row]) == {} and status_text(row) == "Linked"


def test_resolve_note_hidden_when_resolved():
    (row,) = build_rows([Match("/s/a.mosaic", None, (), "missing")], {})
    row.selection = "/t/picked.mrc"
    assert resolve_note([row]) is None and status_text(row) == "New"


def test_initial_folder():
    links = {
        "/s/a.mosaic": "/data/tomos/TS_1/tomogram.mrc",
        "/s/b.mosaic": "/data/tomos/TS_2/tomogram.mrc",
        "/s/c.mosaic": None,
    }
    assert initial_folder(links, "/last") == os.path.normpath("/data/tomos")
    assert initial_folder({"/s/a.mosaic": None}, "/last") == "/last"
    assert initial_folder({}, "") is None


@pytest.mark.parametrize(
    "links",
    [
        {"/s/a.mosaic": "/data/x.mrc", "/s/b.mosaic": "/other/y.mrc"},
        {"/s/a.mosaic": "/data/x.mrc", "/s/b.mosaic": "rel/y.mrc"},
    ],
)
def test_initial_folder_falls_back_to_last(links):
    assert initial_folder(links, "/last") == "/last"


def test_write_links_converts_legacy_and_continues_on_error(tmp_path):
    good = str(tmp_path / "a.mosaic")
    write_session(good, {})
    legacy = tmp_path / "b.pickle"
    legacy.write_bytes(pickle.dumps({}))
    blocked = tmp_path / "c.pickle"
    blocked.write_bytes(pickle.dumps({}))
    (tmp_path / "c.mosaic").write_bytes(b"newer")
    gone = str(tmp_path / "gone.mosaic")
    changes = {
        good: "/t/a.mrc",
        str(legacy): "/t/b.mrc",
        str(blocked): "/t/c.mrc",
        gone: "/t/d.mrc",
    }
    result = write_tomogram_links(changes)
    assert read_session_meta(good)["tomogram"] == "/t/a.mrc"
    assert result.paths == {str(legacy): str(tmp_path / "b.mosaic")}
    assert read_session_meta(str(tmp_path / "b.mosaic"))["tomogram"] == "/t/b.mrc"
    assert set(result.errors) == {str(blocked), gone}
    assert (tmp_path / "c.mosaic").read_bytes() == b"newer"
    assert link_summary(result, len(changes)) == (
        "Updated 2 sessions, 1 converted to .mosaic, 2 failed",
        True,
    )
    assert link_summary(LinkWriteResult({}, {}), 1) == ("Updated 1 session", False)


def test_write_links_removes_link(tmp_path):
    path = str(tmp_path / "a.mosaic")
    write_session(path, {}, sections={"meta": ("json", b'{"tomogram": "/t/a.mrc"}')})
    result = write_tomogram_links({path: None})
    assert "tomogram" not in read_session_meta(path) and not result.errors


def test_write_links_continues_on_unexpected_error(tmp_path, monkeypatch):
    import mosaic.formats.tomogram_matching as tm

    legacy = tmp_path / "a.pickle"
    legacy.write_bytes(pickle.dumps({}))
    good = str(tmp_path / "b.mosaic")
    write_session(good, {})
    converted = str(tmp_path / "a.mosaic")
    update = tm.update_session_meta

    def flaky_update(path, meta):
        if path == converted:
            raise RuntimeError
        return update(path, meta)

    monkeypatch.setattr(tm, "update_session_meta", flaky_update)
    result = write_tomogram_links({str(legacy): "/t/a.mrc", good: "/t/b.mrc"})
    assert result.paths == {str(legacy): converted}
    assert set(result.errors) == {str(legacy)}
    assert read_session_meta(good)["tomogram"] == "/t/b.mrc"


def test_several_files_detect_a_key_that_splits_files_per_session():
    sessions = [f"/s/TS{i}_a.mosaic" for i in (3, 4, 5)]
    files = [
        f"/f/TS{i}_{tag}_{n}.star"
        for i, tag, n in (
            (3, "a", 1),
            (3, "a", 2),
            (3, "b", 1),
            (4, "a", 1),
            (4, "a", 2),
            (4, "b", 1),
            (5, "a", 1),
        )
    ]
    key = detect_key(sessions, files, several=True)
    matches = match_tomograms(sessions, files, key=key)
    assert [len(m.candidates) for m in matches] == [3, 3, 1]
    assert detect_key(sessions, files) != key


def test_scan_files_lists_only_importable_files(tmp_path):
    for name in (
        "a.star",
        "b.obj",
        "c.mrc",
        "d.xyz.gz",
        ".DS_Store",
        "s.mosaic",
        "s.pickle",
        "params.json",
        "notes.md",
        "noext",
    ):
        (tmp_path / name).touch()
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "e.star").touch()
    (tmp_path / "sub" / "t.mosaic").touch()

    flat = scan_files(str(tmp_path))
    assert [os.path.basename(p) for p in flat] == [
        "a.star",
        "b.obj",
        "c.mrc",
        "d.xyz.gz",
    ]
    deep = scan_files(str(tmp_path), recursive=True)
    assert [os.path.basename(p) for p in deep] == [
        "a.star",
        "b.obj",
        "c.mrc",
        "d.xyz.gz",
        "e.star",
    ]
