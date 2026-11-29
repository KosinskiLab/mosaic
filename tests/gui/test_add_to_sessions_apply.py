from types import MethodType, SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from mosaic.dialogs.add_to_sessions import _add_totals, _AddResult
from mosaic.formats.session import session_save_path
from mosaic.formats.tomogram_matching import LinkWriteResult
from mosaic.gui import App


def _app(**attrs):
    fake = SimpleNamespace(
        _current_session_path=None,
        _locked_sessions=set(),
        status_indicator=MagicMock(),
    )
    for name in (
        "_lock_sessions",
        "_unlock_sessions",
        "_sessions_busy",
        "_refuse_locked",
        "_save_current_session",
    ):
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


def _open(current, plan, save_error=None, bind=False, fake=None):
    options = {"sampling_rate": 8.0, "offset": 0.0, "replace": False}
    dialog = MagicMock()
    dialog.exec.return_value = True
    dialog.plan.return_value = dict(plan)
    dialog.options.return_value = options
    fake = fake or _app(
        _current_session_path=current,
        _session_list_widget=MagicMock(),
        _apply_add_result=Mock(),
        _load_session=Mock(),
        cdata=SimpleNamespace(
            to_file=Mock(side_effect=save_error or session_save_path)
        ),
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
        fake.cdata.to_file.assert_not_called()
        submit.assert_called_once()


def test_empty_plan_does_nothing():
    fake, submit = _open("a.mosaic", {})
    fake.cdata.to_file.assert_not_called()
    submit.assert_not_called()


def test_open_session_is_saved_unlocked_then_submitted_and_reloaded():
    plan = {"a.mosaic": ["x.star"], "b.mosaic": ["y.star"]}
    locked_at_save = []
    fake = _app(
        _current_session_path="a.mosaic",
        _session_list_widget=MagicMock(),
        _load_session=Mock(),
        cdata=SimpleNamespace(to_file=Mock()),
    )

    def to_file(path):
        locked_at_save.append(set(fake._locked_sessions))
        return path

    fake.cdata.to_file.side_effect = to_file
    fake, submit = _open("a.mosaic", plan, bind=True, fake=fake)
    fake.cdata.to_file.assert_called_once_with("a.mosaic")
    assert locked_at_save == [set()]
    assert submit.call_args.args[3] == plan
    submit.call_args.args[2](_AddResult(dict(zip(plan, plan)), {}, {}))
    fake._load_session.assert_called_once_with("a.mosaic")


def test_open_session_is_not_reloaded_when_it_failed():
    plan = {"a.mosaic": ["x.star"], "b.mosaic": ["y.star"]}
    fake, submit = _open("a.mosaic", plan, bind=True)
    submit.call_args.args[2](
        _AddResult({"b.mosaic": "b.mosaic"}, {}, {"a.mosaic": "x"})
    )
    fake._load_session.assert_not_called()
    assert _warned(fake) is True


def test_legacy_open_session_is_submitted_and_reloaded_under_its_new_path(tmp_path):
    old, new = str(tmp_path / "a.pickle"), str(tmp_path / "a.mosaic")
    fake, submit = _open(old, {old: ["x.star"]}, bind=True)
    assert submit.call_args.args[3] == {new: ["x.star"]}
    submit.call_args.args[2](_AddResult({new: new}, {new: 1}, {}))
    fake._load_session.assert_called_once_with(new)


def test_reload_follows_a_written_path_of_the_open_session():
    fake = _app(_current_session_path="a.pickle", _load_session=Mock())
    result = _AddResult({"a.pickle": "a.mosaic"}, {"a.mosaic": 1}, {})
    App._apply_add_result(fake, MagicMock(), {"a.pickle": ["x.star"]}, result)
    fake._load_session.assert_called_once_with("a.mosaic")


def test_save_of_the_open_session_is_refused_while_it_is_locked(tmp_path):
    path = str(tmp_path / "a.mosaic")
    fake = _app(
        _current_session_path=path,
        _session_list_widget=MagicMock(),
        cdata=SimpleNamespace(to_file=Mock()),
    )
    fake._lock_sessions(fake._session_list_widget, [path])
    assert App._save_current_session(fake) is None
    fake.cdata.to_file.assert_not_called()
    fake._session_list_widget.mark_saved.assert_not_called()
    assert _warned(fake) is True


def test_failed_save_of_the_open_session_still_submits_the_rest():
    plan = {"a.mosaic": ["x.star"], "b.mosaic": ["y.star"]}
    fake, submit = _open("a.mosaic", plan, save_error=OSError("full"), bind=True)
    assert submit.call_args.args[3] == {"b.mosaic": ["y.star"]}
    submit.call_args.args[2](_AddResult({"b.mosaic": "b.mosaic"}, {"b.mosaic": 1}, {}))
    fake._load_session.assert_not_called()
    assert _warned(fake) is True


def test_open_session_with_a_taken_save_target_is_left_alone(tmp_path):
    (tmp_path / "x.mosaic").write_bytes(b"")
    legacy, other = str(tmp_path / "x.pickle"), str(tmp_path / "b.mosaic")
    fake, submit = _open(legacy, {legacy: ["y.star"], other: ["z.star"]}, bind=True)
    fake.cdata.to_file.assert_not_called()
    assert submit.call_args.args[3] == {other: ["z.star"]}
    submit.call_args.args[2](_AddResult({other: other}, {other: 1}, {}))
    assert _warned(fake) is True


def test_colliding_save_targets_are_refused(tmp_path):
    legacy, mosaic, other = (
        str(tmp_path / n) for n in ("x.pickle", "x.mosaic", "b.mosaic")
    )
    plan = {legacy: ["y.star"], mosaic: ["y.star"], other: ["y.star"]}
    for current in (None, legacy):
        fake, submit = _open(current, plan, bind=True)
        fake.cdata.to_file.assert_not_called()
        assert submit.call_args.args[3] == {other: ["y.star"]}
        submit.call_args.args[2](_AddResult({other: other}, {other: 1}, {}))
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
