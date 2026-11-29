import os
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from mosaic.dialogs.add_to_sessions import _AddResult
from mosaic.gui import App


def test_add_result_updates_listed_paths():
    fake = SimpleNamespace(status_indicator=MagicMock())
    widget = MagicMock()
    result = _AddResult({"a.pickle": "a.mosaic"}, {"a.mosaic": 2}, {})
    App._apply_add_result(fake, widget, result)
    widget.replace_paths.assert_called_once_with({"a.pickle": "a.mosaic"})


def test_failed_sessions_show_as_a_warning():
    fake = SimpleNamespace(status_indicator=MagicMock())
    result = _AddResult({}, {}, {"a.mosaic": "boom"})
    App._apply_add_result(fake, MagicMock(), result)
    assert fake.status_indicator.show_task.call_args.kwargs["warning"] is True


def _open(current, plan, options=None):
    options = options or {"sampling_rate": 8.0, "offset": 0.0, "replace": False}
    dialog = MagicMock()
    dialog.exec.return_value = True
    dialog.plan.return_value = dict(plan)
    dialog.options.return_value = options
    fake = SimpleNamespace(
        _current_session_path=current,
        _session_list_widget=MagicMock(),
        _import_into_current=Mock(),
        _apply_add_result=Mock(),
        cdata=SimpleNamespace(to_file=Mock()),
    )
    with (
        patch("mosaic.dialogs.add_to_sessions.AddToSessionsDialog") as cls,
        patch("mosaic.parallel.submit_io_task") as submit,
    ):
        cls.return_value = dialog
        App._open_add_to_sessions(fake)
    return fake, submit


def test_current_session_untouched_when_not_in_plan():
    for current in (None, "other.mosaic"):
        fake, submit = _open(current, {"a.mosaic": ["x.star"]})
        fake._import_into_current.assert_not_called()
        fake.cdata.to_file.assert_not_called()
        submit.assert_called_once()


def test_empty_plan_does_nothing():
    fake, submit = _open("a.mosaic", {})
    fake._import_into_current.assert_not_called()
    submit.assert_not_called()


def test_current_session_is_imported_live_and_saved():
    options = {"sampling_rate": 8.0, "offset": 0.0, "replace": False}
    fake, submit = _open(
        "a.mosaic", {"a.mosaic": ["x.star"], "b.mosaic": ["y.star"]}, options
    )
    fake._import_into_current.assert_called_once_with(["x.star"], options)
    assert submit.call_args.args[3] == {"b.mosaic": ["y.star"]}
    assert submit.call_args.kwargs == options


def test_only_current_session_submits_no_task():
    fake, submit = _open("a.mosaic", {"a.mosaic": ["x.star"]})
    fake._import_into_current.assert_called_once()
    submit.assert_not_called()


def _live(files, replace=False, stale=(), fail_on=None):
    geoms = [SimpleNamespace(_meta={"source": s}) for s in stale]
    cdata = SimpleNamespace(
        open_file=Mock(),
        to_file=Mock(return_value="a.mosaic"),
        data=MagicMock(),
        models=MagicMock(),
        viewport=MagicMock(),
    )
    cdata.data.container.data = geoms
    cdata.models.container.data = []

    def open_file(path, **kwargs):
        if path == fail_on:
            raise ValueError("bad")
        cdata.data.container.data.append(SimpleNamespace(_meta={"source": path}))

    cdata.open_file.side_effect = open_file

    def remove(gs):
        cdata.data.container.data[:] = [
            g for g in cdata.data.container.data if not any(g is x for x in gs)
        ]

    cdata.data.remove.side_effect = remove
    fake = SimpleNamespace(
        _current_session_path="a.mosaic",
        _session_list_widget=MagicMock(),
        cdata=cdata,
    )
    fake._save_current_session = Mock()
    fake.status_indicator = MagicMock()
    options = {"sampling_rate": 8.0, "offset": 1.0, "replace": replace}
    App._import_into_current(fake, files, options)
    return fake


def test_import_into_current_opens_each_file_and_saves_once():
    fake = _live(["x.star", "y.star"])
    calls = fake.cdata.open_file.call_args_list
    assert [c.args[0] for c in calls] == ["x.star", "y.star"]
    assert all(c.kwargs["scale"] == 8.0 for c in calls)
    assert all(c.kwargs["sampling_rate"] == 8.0 for c in calls)
    fake._save_current_session.assert_called_once_with()


def test_replace_removes_geometries_from_those_sources(tmp_path):
    src = tmp_path / "x.star"
    src.write_text("")
    fake = _live([str(src)], replace=True, stale=[os.path.realpath(src), "other"])
    removed = fake.cdata.data.remove.call_args.args[0]
    assert len(removed) == 1
    assert removed[0]._meta["source"] == os.path.realpath(src)


def test_failed_live_import_restores_the_session():
    fake = _live(["x.star", "y.star"], stale=["old"], fail_on="y.star")
    sources = [g._meta["source"] for g in fake.cdata.data.container.data]
    assert sources == ["old"]
    fake._save_current_session.assert_not_called()
    assert fake.status_indicator.show_task.call_args.kwargs["warning"] is True


def test_failed_live_import_keeps_replaced_objects(tmp_path):
    src = tmp_path / "x.star"
    src.write_text("")
    real = os.path.realpath(src)
    fake = _live([str(src), "y.star"], replace=True, stale=[real], fail_on="y.star")
    sources = [g._meta["source"] for g in fake.cdata.data.container.data]
    assert sources == [real]


def test_failed_live_import_still_submits_the_rest():
    fake, submit = _open("a.mosaic", {"a.mosaic": ["x.star"], "b.mosaic": ["y.star"]})
    submit.assert_called_once()


def test_session_list_locked_while_the_task_runs():
    fake, submit = _open("a.mosaic", {"b.mosaic": ["y.star"]})
    widget = fake._session_list_widget
    widget.setEnabled.assert_called_once_with(False)
    callback = submit.call_args.args[2]
    fake._apply_add_result = lambda w, r: App._apply_add_result(fake, w, r)
    fake.status_indicator = MagicMock()
    callback(_AddResult({}, {}, {"b.mosaic": "boom"}))
    widget.setEnabled.assert_called_with(True)


def _guarded(plan, tmp_path):
    paths = {str(tmp_path / n): ["x.star"] for n in plan}
    fake, submit = _open("elsewhere.mosaic", paths)
    fake.close_session = Mock()
    fake.cdata = MagicMock()
    fake.status_indicator = MagicMock()

    return fake, submit


def _try_load(fake, path):
    fake._session_list_widget = MagicMock(session_files=[])
    fake._add_file_to_recent = Mock()
    fake.set_camera_view = Mock()
    App._load_session(fake, path)
    return fake.cdata.load_session.called


def test_planned_sessions_are_not_loaded_while_the_job_runs(tmp_path):
    fake, _ = _guarded(["a.pickle", "b.mosaic"], tmp_path)
    assert not _try_load(fake, str(tmp_path / "a.pickle"))
    assert fake.status_indicator.show_task.call_args.kwargs["warning"] is True
    assert not _try_load(fake, str(tmp_path / "a.mosaic"))
    assert not _try_load(fake, str(tmp_path / "b.mosaic"))


def test_unrelated_sessions_still_load(tmp_path):
    fake, _ = _guarded(["a.mosaic"], tmp_path)
    assert _try_load(fake, str(tmp_path / "other.mosaic"))


def test_planned_session_loads_again_after_the_result(tmp_path):
    fake, _ = _guarded(["a.mosaic"], tmp_path)
    fake._apply_add_result = lambda w, r: App._apply_add_result(fake, w, r)
    App._apply_add_result(fake, MagicMock(), _AddResult({}, {}, {}))
    assert _try_load(fake, str(tmp_path / "a.mosaic"))


def test_raising_submit_does_not_escape_and_unlocks():
    dialog = MagicMock()
    dialog.exec.return_value = True
    dialog.plan.return_value = {"b.mosaic": ["y.star"]}
    dialog.options.return_value = {}
    fake = SimpleNamespace(
        _current_session_path=None,
        _session_list_widget=MagicMock(),
        status_indicator=MagicMock(),
    )
    with (
        patch("mosaic.dialogs.add_to_sessions.AddToSessionsDialog") as cls,
        patch("mosaic.parallel.submit_io_task", side_effect=RuntimeError("no")),
    ):
        cls.return_value = dialog
        assert App._open_add_to_sessions(fake) is None
    fake._session_list_widget.setEnabled.assert_called_with(True)
    assert not fake._add_to_sessions_locked
    assert fake.status_indicator.show_task.call_args.kwargs["warning"] is True
