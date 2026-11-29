import os
from types import MethodType, SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

from mosaic.dialogs.add_to_sessions import _add_totals, _AddResult
from mosaic.formats.tomogram_matching import LinkWriteResult
from mosaic.gui import App


def _app(**attrs):
    fake = SimpleNamespace(_locked_sessions=set(), status_indicator=MagicMock())
    for name in ("_lock_sessions", "_unlock_sessions", "_sessions_busy"):
        setattr(fake, name, MethodType(getattr(App, name), fake))
    vars(fake).update(attrs)
    return fake


def _bind_apply(fake):
    fake.status_indicator = MagicMock()
    fake._apply_add_result = lambda *a, **k: App._apply_add_result(fake, *a, **k)
    return fake


def _warned(fake):
    return fake.status_indicator.show_task.call_args.kwargs["warning"]


def test_add_result_updates_listed_paths():
    fake = _app()
    widget = MagicMock()
    result = _AddResult({"a.pickle": "a.mosaic"}, {"a.mosaic": 2}, {})
    App._apply_add_result(fake, widget, {"a.pickle": ["x.star"]}, result)
    widget.replace_paths.assert_called_once_with({"a.pickle": "a.mosaic"})


def test_failed_sessions_show_as_a_warning():
    fake = _app()
    result = _AddResult({}, {}, {"a.mosaic": "boom"})
    App._apply_add_result(fake, MagicMock(), {"a.mosaic": ["x.star"]}, result)
    assert _warned(fake) is True


def test_totals_count_planned_files_of_finished_sessions():
    plan = {"a": ["x", "y"], "b": ["z"], "c": ["w"]}
    assert _add_totals(plan, ["a", "b"]) == (3, 2)
    assert _add_totals(plan, []) == (0, 0)


def _open(current, plan, options=None, live_error=None, bind=False, fake=None):
    options = options or {"sampling_rate": 8.0, "offset": 0.0, "replace": False}
    dialog = MagicMock()
    dialog.exec.return_value = True
    dialog.plan.return_value = dict(plan)
    dialog.options.return_value = options
    fake = fake or _app(
        _current_session_path=current,
        _session_list_widget=MagicMock(),
        _import_into_current=Mock(return_value=live_error),
        _apply_add_result=Mock(),
        cdata=SimpleNamespace(to_file=Mock()),
    )
    if bind:
        _bind_apply(fake)
    with (
        patch("mosaic.dialogs.add_to_sessions.AddToSessionsDialog") as cls,
        patch("mosaic.parallel.submit_io_task") as submit,
    ):
        cls.return_value = dialog
        App._open_add_to_sessions(fake)
    fake.add_dialog = cls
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


def test_a_run_of_only_the_open_session_is_reported():
    fake, _ = _open("a.mosaic", {"a.mosaic": ["x.star"]}, bind=True)
    assert _warned(fake) is False
    fake, _ = _open("a.mosaic", {"a.mosaic": ["x.star"]}, live_error="bad", bind=True)
    assert _warned(fake) is True


def test_the_live_result_joins_the_background_result():
    fake, submit = _open("a.mosaic", {"a.mosaic": ["x.star"], "b.mosaic": ["y.star"]})
    submit.call_args.args[2](_AddResult({"b.mosaic": "b.mosaic"}, {}, {}))
    kwargs = fake._apply_add_result.call_args.kwargs
    assert kwargs["done"] == ["a.mosaic"]
    assert kwargs["errors"] == {}


def test_colliding_save_targets_are_refused(tmp_path):
    legacy, mosaic, other = (
        str(tmp_path / n) for n in ("x.pickle", "x.mosaic", "b.mosaic")
    )
    plan = {legacy: ["y.star"], mosaic: ["y.star"], other: ["y.star"]}
    for current in (None, legacy):
        fake, submit = _open(current, plan, bind=True)
        fake._import_into_current.assert_not_called()
        assert submit.call_args.args[3] == {other: ["y.star"]}
        submit.call_args.args[2](_AddResult({other: other}, {other: 1}, {}))
        assert _warned(fake) is True


def _geometry(source, imported=True):
    uuid = str(uuid4())
    origin = uuid if imported else str(uuid4())
    return SimpleNamespace(uuid=uuid, _meta={"source": source, "source_uuid": origin})


def _live(files, replace=False, stale=(), fail_on=None, path="a.mosaic", models=()):
    cdata = SimpleNamespace(
        open_file=Mock(),
        to_file=Mock(return_value="a.mosaic"),
        data=MagicMock(),
        models=MagicMock(),
        viewport=MagicMock(),
    )
    for interactor, geometries in ((cdata.data, stale), (cdata.models, models)):
        interactor.container.data = [
            _geometry(g) if isinstance(g, str) else g for g in geometries
        ]

        def remove(gs, container=interactor.container):
            container.data[:] = [
                g for g in container.data if not any(g is x for x in gs)
            ]

        interactor.remove.side_effect = remove

    def open_file(path, **kwargs):
        if path == fail_on:
            raise ValueError("bad")
        cdata.data.container.data.append(_geometry(path))

    cdata.open_file.side_effect = open_file
    fake = SimpleNamespace(
        _current_session_path=path,
        _session_list_widget=MagicMock(),
        cdata=cdata,
    )
    fake._save_current_session = Mock()
    fake.status_indicator = MagicMock()
    options = {"sampling_rate": 8.0, "offset": 1.0, "replace": replace}
    fake.error = App._import_into_current(fake, files, options)
    return fake


def test_import_into_current_opens_each_file_and_saves_once():
    fake = _live(["x.star", "y.star"])
    calls = fake.cdata.open_file.call_args_list
    assert [c.args[0] for c in calls] == ["x.star", "y.star"]
    assert all(c.kwargs["scale"] == 8.0 for c in calls)
    assert all(c.kwargs["sampling_rate"] == 8.0 for c in calls)
    fake._save_current_session.assert_called_once_with()
    assert fake.error is None


def test_open_session_with_a_taken_save_target_is_left_alone(tmp_path):
    (tmp_path / "x.mosaic").write_bytes(b"")
    fake = _live(["y.star"], path=str(tmp_path / "x.pickle"))
    fake.cdata.open_file.assert_not_called()
    fake._save_current_session.assert_not_called()
    assert fake.error is not None


def test_replace_removes_only_the_imports_of_those_sources(tmp_path):
    src = tmp_path / "x.star"
    src.write_text("")
    real = os.path.realpath(src)
    data = [_geometry(real), _geometry(real, imported=False), _geometry("other")]
    models = [_geometry(real), _geometry(real, imported=False)]
    fake = _live([str(src)], replace=True, stale=data, models=models)
    assert fake.cdata.data.remove.call_args.args[0] == [data[0]]
    assert fake.cdata.models.remove.call_args.args[0] == [models[0]]
    assert fake.cdata.models.container.data == [models[1]]


def test_failed_live_import_restores_the_session():
    fake = _live(["x.star", "y.star"], stale=["old"], fail_on="y.star")
    sources = [g._meta["source"] for g in fake.cdata.data.container.data]
    assert sources == ["old"]
    fake._save_current_session.assert_not_called()
    assert fake.error is not None


def test_failed_live_import_keeps_replaced_objects(tmp_path):
    src = tmp_path / "x.star"
    src.write_text("")
    real = os.path.realpath(src)
    fake = _live([str(src), "y.star"], replace=True, stale=[real], fail_on="y.star")
    sources = [g._meta["source"] for g in fake.cdata.data.container.data]
    assert sources == [real]


def test_failed_live_import_still_submits_the_rest():
    plan = {"a.mosaic": ["x.star"], "b.mosaic": ["y.star"]}
    fake, submit = _open("a.mosaic", plan, live_error="bad", bind=True)
    assert submit.call_args.args[3] == {"b.mosaic": ["y.star"]}
    submit.call_args.args[2](_AddResult({"b.mosaic": "b.mosaic"}, {"b.mosaic": 1}, {}))
    assert _warned(fake) is True


def test_session_list_locked_while_the_task_runs():
    fake, submit = _open("a.mosaic", {"b.mosaic": ["y.star"]})
    widget = fake._session_list_widget
    widget.setEnabled.assert_called_once_with(False)
    callback = submit.call_args.args[2]
    _bind_apply(fake)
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
    fake, submit = _guarded(["a.mosaic"], tmp_path)
    _bind_apply(fake)
    submit.call_args.args[2](_AddResult({}, {}, {}))
    assert _try_load(fake, str(tmp_path / "a.mosaic"))


def test_raising_submit_does_not_escape_and_unlocks():
    dialog = MagicMock()
    dialog.exec.return_value = True
    dialog.plan.return_value = {"b.mosaic": ["y.star"]}
    dialog.options.return_value = {}
    fake = _bind_apply(
        _app(_current_session_path=None, _session_list_widget=MagicMock())
    )
    with (
        patch("mosaic.dialogs.add_to_sessions.AddToSessionsDialog") as cls,
        patch("mosaic.parallel.submit_io_task", side_effect=RuntimeError("no")),
    ):
        cls.return_value = dialog
        assert App._open_add_to_sessions(fake) is None
    fake._session_list_widget.setEnabled.assert_called_with(True)
    assert not fake._locked_sessions
    assert fake.status_indicator.show_task.call_args.kwargs["warning"] is True


def _link(fake, changes, error=None):
    dialog = MagicMock()
    dialog.exec.return_value = True
    dialog.changes.return_value = dict(changes)
    fake._apply_link_result = MagicMock()
    with (
        patch("mosaic.dialogs.link_tomograms.LinkTomogramsDialog") as cls,
        patch("mosaic.parallel.submit_io_task", side_effect=error) as submit,
    ):
        cls.return_value = dialog
        App._open_link_tomograms(fake)
    fake.link_dialog = cls
    return fake, submit


def _linking(tmp_path, error=None):
    fake = _app(
        _current_session_path=None,
        _session_list_widget=MagicMock(session_files=[]),
        close_session=Mock(),
        cdata=MagicMock(),
        _tomogram_link=MagicMock(),
    )
    return _link(fake, {str(tmp_path / "a.pickle"): "t.mrc"}, error)


def test_link_job_locks_its_sessions_until_the_result(tmp_path):
    fake, submit = _linking(tmp_path)
    widget = fake._session_list_widget
    widget.setEnabled.assert_called_once_with(False)
    assert not _try_load(fake, str(tmp_path / "a.pickle"))
    assert not _try_load(fake, str(tmp_path / "a.mosaic"))
    assert _try_load(fake, str(tmp_path / "b.mosaic"))

    fake._session_list_widget = widget
    fake._apply_link_result = lambda *a: App._apply_link_result(fake, *a)
    submit.call_args.args[2](LinkWriteResult(paths={}, errors={}))
    widget.setEnabled.assert_called_with(True)
    assert _try_load(fake, str(tmp_path / "a.pickle"))


def test_raising_link_submit_unlocks(tmp_path):
    fake, _ = _linking(tmp_path, error=RuntimeError("no"))
    fake._session_list_widget.setEnabled.assert_called_with(True)
    assert not fake._locked_sessions
    assert _warned(fake) is True


def test_add_does_not_open_while_a_link_job_runs(tmp_path):
    fake, _ = _linking(tmp_path)
    fake, submit = _open(None, {str(tmp_path / "b.mosaic"): ["x.star"]}, fake=fake)
    fake.add_dialog.assert_not_called()
    submit.assert_not_called()
    assert _warned(fake) is True


def test_link_does_not_open_while_an_add_job_runs(tmp_path):
    fake, _ = _open(None, {str(tmp_path / "b.mosaic"): ["x.star"]})
    fake.status_indicator = MagicMock()
    fake, submit = _link(fake, {str(tmp_path / "c.mosaic"): "t.mrc"})
    fake.link_dialog.assert_not_called()
    submit.assert_not_called()
    assert _warned(fake) is True
