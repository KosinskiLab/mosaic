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


def _live(files, replace=False, stale=()):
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
    fake = SimpleNamespace(
        _current_session_path="a.mosaic",
        _session_list_widget=MagicMock(),
        cdata=cdata,
    )
    fake._save_current_session = lambda: App._save_current_session(fake)
    options = {"sampling_rate": 8.0, "offset": 1.0, "replace": replace}
    App._import_into_current(fake, files, options)
    return fake


def test_import_into_current_opens_each_file_and_saves_once():
    fake = _live(["x.star", "y.star"])
    calls = fake.cdata.open_file.call_args_list
    assert [c.args[0] for c in calls] == ["x.star", "y.star"]
    assert all(c.kwargs["scale"] == 8.0 for c in calls)
    assert all(c.kwargs["sampling_rate"] == 8.0 for c in calls)
    fake.cdata.to_file.assert_called_once_with("a.mosaic")
    fake._session_list_widget.mark_saved.assert_called_once_with("a.mosaic")


def test_replace_removes_geometries_from_those_sources(tmp_path):
    src = tmp_path / "x.star"
    src.write_text("")
    fake = _live([str(src)], replace=True, stale=[os.path.realpath(src), "other"])
    removed = fake.cdata.data.remove.call_args.args[0]
    assert len(removed) == 1
    assert removed[0]._meta["source"] == os.path.realpath(src)
