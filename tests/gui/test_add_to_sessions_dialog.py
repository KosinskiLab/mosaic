import os

import pytest
from qtpy.QtCore import QEvent, QPointF, Qt
from qtpy.QtGui import QMouseEvent
from qtpy.QtTest import QTest
from qtpy.QtWidgets import QApplication

from mosaic.dialogs.add_to_sessions import AddToSessionsDialog
from mosaic.formats.session import write_session
from mosaic.settings import Settings


@pytest.fixture
def dataset(tmp_path, monkeypatch):
    sessions = {}
    for name in ("TS1", "TS2", "TS3"):
        path = str(tmp_path / f"{name}_membrane.mosaic")
        write_session(path, {})
        sessions[name] = path
    files = tmp_path / "files"
    files.mkdir()
    for name in ("TS2_ha.star", "TS3_ha.star", "TS3_na.star"):
        (files / name).write_bytes(b"")
    monkeypatch.setattr(Settings.ui, "last_tomogram_folder", str(files))
    return sessions, files


@pytest.fixture
def dialog(qapp, dataset):
    sessions, _ = dataset
    dlg = AddToSessionsDialog(list(sessions.values()))
    yield dlg
    dlg.close()


def row_of(dialog, session):
    return [r for r in dialog._rows].index(session)


def names(paths):
    return sorted(os.path.basename(p) for p in paths)


def release(menu, action):
    pos = QPointF(menu.actionGeometry(action).center())
    event = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        pos,
        pos,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(menu, event)
    return None


def action_named(menu, text):
    return next(a for a in menu.actions() if a.text() == text)


def test_plan_gives_each_session_its_files(dialog, dataset):
    sessions, _ = dataset
    plan = dialog.plan()
    assert sessions["TS1"] not in plan
    assert names(plan[sessions["TS3"]]) == ["TS3_ha.star", "TS3_na.star"]
    assert names(plan[sessions["TS2"]]) == ["TS2_ha.star"]


def test_unticking_a_file_drops_it_from_the_plan(dialog, dataset):
    sessions, _ = dataset
    row = row_of(dialog, sessions["TS3"])
    menu = dialog.files_button(row).menu()
    action_named(menu, "TS3_ha.star").trigger()
    assert names(dialog.plan()[sessions["TS3"]]) == ["TS3_na.star"]


def test_select_all_and_deselect_all(dialog, dataset):
    sessions, _ = dataset
    row = row_of(dialog, sessions["TS3"])
    menu = dialog.files_button(row).menu()
    action_named(menu, "Deselect all").trigger()
    assert sessions["TS3"] not in dialog.plan()
    action_named(menu, "Select all").trigger()
    assert names(dialog.plan()[sessions["TS3"]]) == ["TS3_ha.star", "TS3_na.star"]


def test_menu_stays_open_for_ticks(dialog, dataset):
    sessions, _ = dataset
    row = row_of(dialog, sessions["TS3"])
    menu = dialog.files_button(row).menu()
    menu.popup(dialog.files_button(row).mapToGlobal(dialog.rect().center()))
    try:
        release(menu, action_named(menu, "TS3_ha.star"))
        assert menu.isVisible()
        release(menu, action_named(menu, "Deselect all"))
        assert menu.isVisible()
    finally:
        menu.close()


def test_auto_and_manual_options(dialog):
    options = dialog.options()
    assert options["sampling_rate"] is None
    assert options["offset"] == 0.0
    assert options["replace"] is False

    dialog.import_mode._select(1)
    dialog.overrides["Sampling rate"].setText("13.48")
    dialog.overrides["Offset"].setText("5")
    options = dialog.options()
    assert options["sampling_rate"] == 13.48
    assert options["offset"] == 5.0


def test_invalid_manual_fields_never_break_options_and_disable_add(dialog):
    dialog.import_mode._select(1)
    add = dialog.footer.accept_button
    for field in dialog.overrides.values():
        field.setFocus()
        field.selectAll()
        QTest.keyClicks(field, "abc")
    options = dialog.options()
    assert isinstance(options["sampling_rate"], float)
    assert isinstance(options["offset"], float)
    assert add.isEnabled()

    for text in ("", "-"):
        field = dialog.overrides["Offset"]
        field.setText(text)
        dialog.options()
        assert not add.isEnabled()
    dialog.overrides["Offset"].setText("3")
    assert add.isEnabled()
    dialog.overrides["Sampling rate"].setText("")
    assert not add.isEnabled()
    dialog.import_mode._select(0)
    assert add.isEnabled()


def shown(dialog):
    return {
        dialog._rows[i]: dialog.files_button(i).chosen()
        for i in range(len(dialog._rows))
        if dialog.files_button(i).chosen()
    }


def test_plan_follows_the_key(dialog, dataset):
    sessions, _ = dataset
    dialog.set_key("TS3")
    assert dialog.plan() == shown(dialog)
    assert names(dialog.plan()[sessions["TS3"]]) == ["TS3_ha.star", "TS3_na.star"]
    assert sessions["TS2"] not in dialog.plan()


def test_chosen_files_survive_a_key_change(dialog, dataset, monkeypatch):
    sessions, files = dataset
    extra = files / "other.star"
    extra.write_bytes(b"")
    monkeypatch.setattr(
        "mosaic.dialogs.add_to_sessions.QFileDialog.getOpenFileNames",
        lambda *a, **k: ([str(extra)], ""),
    )
    row = row_of(dialog, sessions["TS2"])
    action_named(dialog.files_button(row).menu(), "Choose files…").trigger()
    assert str(extra) in dialog.plan()[sessions["TS2"]]
    dialog.set_key("TS3")
    assert dialog.plan()[sessions["TS2"]] == [str(extra)]
    assert dialog.plan() == shown(dialog)


@pytest.mark.parametrize("text", ["0", "-5"])
def test_sampling_rate_must_be_positive(dialog, text):
    dialog.import_mode._select(1)
    dialog.overrides["Sampling rate"].setText(text)
    assert not dialog.footer.accept_button.isEnabled()
    rate = dialog.options()["sampling_rate"]
    assert rate is None or rate > 0
