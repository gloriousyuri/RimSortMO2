from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from app.models.metadata.metadata_structure import AboutXmlMod, CaseInsensitiveStr
from app.models.settings import Settings
from app.utils.custom_list_widget_item import CustomListWidgetItem
from app.utils.custom_list_widget_item_metadata import CustomListWidgetItemMetadata
from app.views.library_panel import (
    KIND_SEP,
    LAYOUT_FILE_NAME,
    load_layout,
    merge_layout,
    save_layout,
)
from app.views.mods_panel import ModsPanel

MODS = {
    "/mods/a": "Alpha",
    "/mods/b": "Bravo",
    "/mods/c": "Charlie",
}


def test_merge_layout_drops_missing_and_appends_new() -> None:
    saved: list[dict[str, Any]] = [
        {"type": "sep", "name": "Group", "mods": ["/x/gone", "/x/b"]},
        {"type": "mod", "path": "/x/a"},
        {"type": "mod", "path": "/x/gone2"},
    ]
    merged = merge_layout(saved, ["/x/a", "/x/b", "/x/new"])
    assert merged[0]["type"] == KIND_SEP
    assert merged[0]["mods"] == ["/x/b"]
    assert merged[1] == {"type": "mod", "path": "/x/a"}
    assert merged[2] == {"type": "mod", "path": "/x/new"}
    assert len(merged) == 3


def test_layout_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "lib.json"
    entries: list[dict[str, Any]] = [
        {"type": "sep", "name": "S", "collapsed": True, "color": "#ff0000", "mods": []}
    ]
    save_layout(path, entries)
    assert load_layout(path) == entries
    assert load_layout(tmp_path / "missing.json") == []


def _make_panel(qtbot: Any, tmp_path: Path) -> ModsPanel:
    settings = Settings()
    settings.current_instance_path = str(tmp_path)
    metadata = MagicMock()
    metadata.mods_metadata = {
        path: AboutXmlMod(name=name, package_id=CaseInsensitiveStr(f"t.{name}"))
        for path, name in MODS.items()
    }
    metadata.get_mod.side_effect = metadata.mods_metadata.get
    panel = ModsPanel(settings, metadata)
    qtbot.addWidget(panel)
    for lst in (panel.active_mods_list, panel.inactive_mods_list):
        lst.check_widgets_visible = MagicMock()  # type: ignore[method-assign]
    # Warning recalculation needs the full metadata stack; not under test here
    panel.recalculate_list_errors_warnings = MagicMock()  # type: ignore[method-assign]
    for path in MODS:
        data = object.__new__(CustomListWidgetItemMetadata)
        data.path = path
        data.filtered = False
        data.invalid = False
        data.mod_tags = []
        data.list_type = "Inactive"
        item = CustomListWidgetItem()
        item.setData(Qt.ItemDataRole.UserRole, data, avoid_emit=True)
        panel.inactive_mods_list.insertItem(panel.inactive_mods_list.count(), item)
    QApplication.processEvents()
    panel.library_panel.refresh()
    return panel


def _settle(panel: ModsPanel) -> None:
    QApplication.processEvents()
    panel.library_panel.refresh()


def test_library_lists_all_mods_sorted_by_name(qtbot: Any, tmp_path: Path) -> None:
    panel = _make_panel(qtbot, tmp_path)
    assert panel.library_panel.iter_mod_uuids() == ["/mods/a", "/mods/b", "/mods/c"]


def test_ticking_activates_and_unticking_deactivates(
    qtbot: Any, tmp_path: Path
) -> None:
    panel = _make_panel(qtbot, tmp_path)
    lib = panel.library_panel
    item_b = lib._mod_items["/mods/b"]

    item_b.setCheckState(0, Qt.CheckState.Checked)
    _settle(panel)
    assert panel.active_mods_list.paths == ["/mods/b"]
    assert "/mods/b" not in panel.inactive_mods_list.paths

    item_b.setCheckState(0, Qt.CheckState.Unchecked)
    _settle(panel)
    assert panel.active_mods_list.paths == []
    assert "/mods/b" in panel.inactive_mods_list.paths
    # Library order never changes from toggling
    assert lib.iter_mod_uuids() == ["/mods/a", "/mods/b", "/mods/c"]


def test_active_order_is_independent_of_library(qtbot: Any, tmp_path: Path) -> None:
    panel = _make_panel(qtbot, tmp_path)
    lib = panel.library_panel
    lib.activate(["/mods/c"])
    _settle(panel)
    lib.activate(["/mods/a"])
    _settle(panel)
    assert panel.active_mods_list.paths == ["/mods/c", "/mods/a"]
    assert lib._mod_items["/mods/a"].checkState(0) == Qt.CheckState.Checked
    assert lib._mod_items["/mods/b"].checkState(0) == Qt.CheckState.Unchecked


def test_selecting_active_mod_highlights_library(qtbot: Any, tmp_path: Path) -> None:
    panel = _make_panel(qtbot, tmp_path)
    lib = panel.library_panel
    lib.activate(["/mods/c", "/mods/a"])
    _settle(panel)
    aml = panel.active_mods_list
    aml.setCurrentItem(aml.item(aml.paths.index("/mods/c")))
    assert lib.tree.currentItem() is lib._mod_items["/mods/c"]

    lib.tree.setCurrentItem(lib._mod_items["/mods/a"])
    current = aml.currentItem()
    assert current is not None
    assert current.data(Qt.ItemDataRole.UserRole)["path"] == "/mods/a"


def test_separator_layout_persists(qtbot: Any, tmp_path: Path) -> None:
    panel = _make_panel(qtbot, tmp_path)
    lib = panel.library_panel
    lib.tree.setCurrentItem(lib._mod_items["/mods/c"])
    lib._mod_items["/mods/c"].setSelected(True)
    # Build a separator without the input dialog
    root = lib.tree.invisibleRootItem()
    sep = lib._make_separator("Textures", "#336699", parent=root)
    item_c = lib._mod_items["/mods/c"]
    root.removeChild(item_c)
    sep.addChild(item_c)
    lib.save()

    saved = load_layout(tmp_path / LAYOUT_FILE_NAME)
    assert saved[-1]["type"] == KIND_SEP
    assert saved[-1]["name"] == "Textures"
    assert saved[-1]["mods"] == ["/mods/c"]

    # A fresh panel restores the same layout
    panel2 = _make_panel(qtbot, tmp_path)
    assert panel2.library_panel.layout_entries()[-1]["mods"] == ["/mods/c"]


def test_parked_mod_stays_in_place_and_is_not_enabled(
    qtbot: Any, tmp_path: Path
) -> None:
    panel = _make_panel(qtbot, tmp_path)
    lib = panel.library_panel
    aml = panel.active_mods_list
    lib.activate(["/mods/a"])
    _settle(panel)
    lib.activate(["/mods/b"])
    _settle(panel)
    lib.activate(["/mods/c"])
    _settle(panel)

    panel.set_parked("/mods/b", True)
    _settle(panel)
    assert aml.paths == ["/mods/a", "/mods/b", "/mods/c"]
    assert aml.enabled_paths() == ["/mods/a", "/mods/c"]
    assert aml.parked_anchors == {"/mods/b": "/mods/a"}
    assert lib._mod_items["/mods/b"].checkState(0) == Qt.CheckState.Unchecked

    # A rebuilt load order (e.g. after sorting) gets the parked mod back below
    # its anchor, and it is removed from the inactive list
    active, inactive = panel.splice_parked(["/mods/c", "/mods/a"], ["/mods/b"])
    assert active == ["/mods/c", "/mods/a", "/mods/b"]
    assert inactive == []

    # Ticking it in the library enables it where it is
    panel.set_parked("/mods/b", True)
    lib.activate(["/mods/b"])
    _settle(panel)
    assert "/mods/b" not in aml.parked_uuids
    assert aml.enabled_paths() == aml.paths


def test_library_rows_pick_up_new_versions(qtbot: Any, tmp_path: Path) -> None:
    panel = _make_panel(qtbot, tmp_path)
    lib = panel.library_panel
    mod = panel.metadata_controller.mods_metadata["/mods/a"]
    mod.mod_version = "0.6.5"
    lib._sync_mods()
    assert lib._mod_items["/mods/a"].text(2) == "0.6.5"
    mod.mod_version = "0.6.6"
    lib._sync_mods()
    assert lib._mod_items["/mods/a"].text(2) == "0.6.6"


def test_library_row_follows_file_watcher_update(qtbot: Any, tmp_path: Path) -> None:
    panel = _make_panel(qtbot, tmp_path)
    lib = panel.library_panel
    mod = panel.metadata_controller.mods_metadata["/mods/b"]
    mod.mod_version = "1.0"
    lib._on_mod_updated("/mods/b")
    assert lib._mod_items["/mods/b"].text(2) == "1.0"


def test_send_to_separator(qtbot: Any, tmp_path: Path) -> None:
    panel = _make_panel(qtbot, tmp_path)
    lib = panel.library_panel
    root = lib.tree.invisibleRootItem()
    sep = lib._make_separator("Textures", None, parent=root)
    lib.send_to(["/mods/a", "/mods/c"], sep)
    assert lib.layout_entries()[-1]["mods"] == ["/mods/a", "/mods/c"]
    lib.send_to(["/mods/a"], None)
    entries = lib.layout_entries()
    assert entries[-1] == {"type": "mod", "path": "/mods/a"}
