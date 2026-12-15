"""
Mod library pane (Mod Organizer 2 style left pane).

Shows every installed mod with a checkbox. Ticking a mod activates it
(moves it into the Active list, which is the real load order) and
unticking deactivates it. The order of this pane is purely cosmetic: the
user can drag mods around freely and group them under named, collapsible,
coloured separators. That layout is saved per instance and never touches
the load order.
"""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import QItemSelectionModel, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QAction,
    QBrush,
    QColor,
    QDropEvent,
    QFont,
    QIcon,
    QPainter,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QColorDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QTreeWidgetItemIterator,
    QVBoxLayout,
    QWidget,
)

from app.controllers.metadata_controller import MetadataController
from app.models.divider import is_divider_uuid
from app.models.metadata.metadata_structure import AboutXmlMod, ModType
from app.models.settings import Settings
from app.utils.app_info import AppInfo
from app.views.mo2_layout import restore_layout_value, save_layout_value

LAYOUT_FILE_NAME = "mod_library.json"
LAYOUT_VERSION = 1

KIND_ROLE = Qt.ItemDataRole.UserRole
KEY_ROLE = Qt.ItemDataRole.UserRole + 1
COLOR_ROLE = Qt.ItemDataRole.UserRole + 2

KIND_MOD = "mod"
KIND_SEP = "sep"

COL_NAME, COL_FLAGS, COL_VERSION, COL_POS = range(4)

_SOURCE_ICONS = {
    ModType.LUDEON: "ludeon_icon.png",
    ModType.LOCAL: "local_icon.png",
    ModType.GIT: "git.png",
    ModType.STEAM_CMD: "steamcmd_icon.png",
    ModType.STEAM_WORKSHOP: "steam_icon.png",
}
_flag_icon_cache: dict[tuple[str, str], QIcon] = {}


def flags_icon(source: str, kind: str) -> QIcon:
    """Source and C#/XML icons side by side, like the load order Flags column."""
    key = (source, kind)
    if key not in _flag_icon_cache:
        folder = AppInfo().theme_data_folder / "default-icons"
        pixmap = QPixmap(34, 16)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        for x, name in ((0, source), (18, kind)):
            icon = QPixmap(str(folder / name))
            if not icon.isNull():
                painter.drawPixmap(
                    x,
                    0,
                    icon.scaled(
                        16,
                        16,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    ),
                )
        painter.end()
        _flag_icon_cache[key] = QIcon(pixmap)
    return _flag_icon_cache[key]


def _at(parent: QTreeWidgetItem, index: int) -> QTreeWidgetItem:
    child = parent.child(index)
    assert child is not None
    return child


def _take(parent: QTreeWidgetItem, index: int) -> QTreeWidgetItem:
    child = parent.takeChild(index)
    assert child is not None
    return child


# ---------------------------------------------------------------------------
# Pure layout helpers (no Qt), kept separate so they are easy to test.
# ---------------------------------------------------------------------------


def load_layout(path: Path) -> list[dict[str, Any]]:
    """Read the saved library layout. Returns [] if missing or broken."""
    try:
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        entries = data.get("entries", []) if isinstance(data, dict) else []
        return [e for e in entries if isinstance(e, dict) and "type" in e]
    except Exception as e:
        logger.warning(f"Could not read mod library layout {path}: {e}")
        return []


def save_layout(path: Path, entries: list[dict[str, Any]]) -> None:
    """Write the library layout atomically."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(
                {"version": LAYOUT_VERSION, "entries": entries},
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        tmp.replace(path)
    except Exception as e:
        logger.warning(f"Could not save mod library layout {path}: {e}")


def merge_layout(
    entries: list[dict[str, Any]], installed: list[str]
) -> list[dict[str, Any]]:
    """
    Combine a saved layout with the currently installed mods.

    Mods in the layout that are no longer installed are dropped, mods that
    are installed but not in the layout are appended at the end (in the
    order given). Separators are always kept, even when empty.
    """
    installed_set = set(installed)
    seen: set[str] = set()
    result: list[dict[str, Any]] = []
    for entry in entries:
        if entry.get("type") == KIND_SEP:
            mods = [
                m for m in entry.get("mods", []) if m in installed_set and m not in seen
            ]
            seen.update(mods)
            result.append(
                {
                    "type": KIND_SEP,
                    "name": str(entry.get("name", "")),
                    "collapsed": bool(entry.get("collapsed", False)),
                    "color": entry.get("color"),
                    "mods": mods,
                }
            )
        elif entry.get("type") == KIND_MOD:
            mod = entry.get("path")
            if mod in installed_set and mod not in seen:
                seen.add(mod)
                result.append({"type": KIND_MOD, "path": mod})
    for mod in installed:
        if mod not in seen:
            seen.add(mod)
            result.append({"type": KIND_MOD, "path": mod})
    return result


# ---------------------------------------------------------------------------
# Widgets
# ---------------------------------------------------------------------------


class LibraryTree(QTreeWidget):
    """Tree with separators as top-level groups and mods as leaves."""

    layout_changed_signal = Signal()
    # Mod zips dragged onto the library from Explorer
    zips_dropped = Signal(list)

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("ModLibrary")
        self.setColumnCount(4)
        self.setHeaderLabels(
            [self.tr("Mod name"), self.tr("Flags"), self.tr("Version"), "#"]
        )
        header = self.header()
        header.setStretchLastSection(False)
        header.setSectionsClickable(False)
        header.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
        for column, size in ((COL_FLAGS, 44), (COL_VERSION, 80), (COL_POS, 46)):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Interactive)
            header.resizeSection(column, size)
        state = restore_layout_value("library_header")
        if state is not None:
            header.restoreState(state)
        header.sectionResized.connect(
            lambda *_: save_layout_value("library_header", header.saveState())
        )
        self.setIconSize(QSize(34, 16))
        # Same gap before the scrollbar as the load order list
        self.setViewportMargins(0, 0, 12, 0)
        self.setAlternatingRowColors(True)
        self.setRootIsDecorated(True)
        self.setIndentation(14)
        self.setUniformRowHeights(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.invisibleRootItem().setFlags(
            self.invisibleRootItem().flags() | Qt.ItemFlag.ItemIsDropEnabled
        )

    def _zip_paths(self, event: Any) -> list[str]:
        mime = event.mimeData()
        if not mime.hasUrls():
            return []
        return [
            url.toLocalFile()
            for url in mime.urls()
            if url.isLocalFile() and url.toLocalFile().lower().endswith(".zip")
        ]

    def dragEnterEvent(self, event: Any) -> None:
        if self._zip_paths(event):
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: Any) -> None:
        if self._zip_paths(event):
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        zips = self._zip_paths(event)
        if zips:
            event.acceptProposedAction()
            self.zips_dropped.emit(zips)
            return
        super().dropEvent(event)
        self.normalize()
        self.layout_changed_signal.emit()

    def normalize(self) -> None:
        """
        Keep the tree two levels deep: separators only at the top level and
        mods never holding children. Anything Qt nested by a drop is lifted
        out to sit right after its old parent.
        """
        root = self.invisibleRootItem()
        i = 0
        while i < root.childCount():
            top = _at(root, i)
            if top.data(0, KIND_ROLE) == KIND_MOD:
                # Mods can't hold children: lift them out after the mod
                insert_at = i + 1
                while top.childCount():
                    child = _take(top, 0)
                    root.insertChild(insert_at, child)
                    insert_at += 1
            else:
                j = 0
                while j < top.childCount():
                    child = _at(top, j)
                    if child.data(0, KIND_ROLE) == KIND_SEP:
                        # Separator dropped into a separator: move it to the
                        # top level after its parent, together with any mods
                        # that come after it inside that parent.
                        _take(top, j)
                        while top.childCount() > j:
                            child.addChild(_take(top, j))
                        root.insertChild(i + 1, child)
                        break
                    # Mod with children (dropped onto a mod)
                    insert_at = j + 1
                    while child.childCount():
                        top.insertChild(insert_at, _take(child, 0))
                        insert_at += 1
                    j += 1
            i += 1


class LibraryPanel(QWidget):
    """
    MO2 style mod library. Talks directly to the existing Active and
    Inactive ModListWidgets so every RimSort feature keeps working on them.
    """

    # Emitted when the user asks to see the classic inactive list instead
    show_inactive_list_signal = Signal()
    # "All mods > Refresh" in the right-click menu
    refresh_requested = Signal()
    # "All mods > Rescan overrides"
    rescan_overrides_requested = Signal()
    # Ticked in the library while disabled in place in the load order
    unpark_requested = Signal(str)
    # "All mods > Find the broken mod..."
    find_broken_requested = Signal()

    def __init__(
        self,
        settings: Settings,
        metadata_controller: MetadataController,
        active_list: Any,
        inactive_list: Any,
    ) -> None:
        super().__init__()
        self.settings = settings
        self.metadata_controller = metadata_controller
        self.active_list = active_list
        self.inactive_list = inactive_list

        self._mod_items: dict[str, QTreeWidgetItem] = {}
        self._updating = False
        self._syncing_selection = False
        self._layout_path: Path | None = None

        layout = QVBoxLayout()
        layout.setContentsMargins(0, 0, 0, 0)

        self.label = QLabel(self.tr("Mods [0/0]"))
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setObjectName("summaryValue")
        layout.addWidget(self.label)

        search_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText(self.tr("Search mods..."))
        self.search.textChanged.connect(self.apply_filter)
        search_row.addWidget(self.search)
        # Show only mods from the ticked sources (none ticked = all)
        self.source_buttons: dict[str, QToolButton] = {}
        for source, tooltip in (
            ("local_icon.png", self.tr("Local mods")),
            ("steamcmd_icon.png", self.tr("SteamCMD mods")),
            ("steam_icon.png", self.tr("Steam Workshop mods")),
            ("git.png", self.tr("Git mods")),
            ("ludeon_icon.png", self.tr("Core and DLC")),
        ):
            button = QToolButton()
            button.setObjectName("mo2SourceFilter")
            button.setCheckable(True)
            button.setIcon(
                QIcon(str(AppInfo().theme_data_folder / "default-icons" / source))
            )
            button.setIconSize(QSize(16, 16))
            button.setToolTip(self.tr("Show only: {what}").format(what=tooltip))
            button.toggled.connect(lambda *_: self.apply_filter())
            self.source_buttons[source] = button
            search_row.addWidget(button)
        search_row.addSpacing(6)
        self.add_separator_button = QPushButton(self.tr("Add separator"))
        self.add_separator_button.clicked.connect(lambda: self.add_separator())
        search_row.addWidget(self.add_separator_button)
        self.inactive_list_button = QPushButton(self.tr("Inactive list"))
        self.inactive_list_button.setToolTip(
            self.tr("Switch to RimSort's classic Inactive list")
        )
        self.inactive_list_button.clicked.connect(self.show_inactive_list_signal.emit)
        search_row.addWidget(self.inactive_list_button)
        # Keep the button off the divider between the panes
        search_row.addSpacing(8)
        layout.addLayout(search_row)

        self.tree = LibraryTree()
        layout.addWidget(self.tree)
        self.setLayout(layout)

        # Debounced refresh from the two mod lists
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(60)
        self._refresh_timer.timeout.connect(self.refresh)

        # Debounced save
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self.save)

        # Qt forgets a row's column span whenever the row is moved, which
        # left separator titles out of line until a restart
        self._span_timer = QTimer(self)
        self._span_timer.setSingleShot(True)
        self._span_timer.setInterval(0)
        self._span_timer.timeout.connect(self._respan_separators)
        tree_model = self.tree.model()
        tree_model.rowsInserted.connect(self._span_timer.start)
        tree_model.rowsMoved.connect(self._span_timer.start)
        tree_model.layoutChanged.connect(self._span_timer.start)
        tree_model.modelReset.connect(self._span_timer.start)

        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.itemExpanded.connect(self._on_expand_changed)
        self.tree.itemCollapsed.connect(self._on_expand_changed)
        self.tree.currentItemChanged.connect(self._on_current_item_changed)
        self.tree.itemClicked.connect(self._on_item_clicked)
        self.tree.layout_changed_signal.connect(self._on_layout_changed)
        self.tree.customContextMenuRequested.connect(self._show_context_menu)

        # RimSort's file watcher updates single mods without rebuilding the
        # lists; follow those changes too
        for signal_name in ("mod_metadata_updated_signal",):
            signal = getattr(metadata_controller, signal_name, None)
            if signal is not None and hasattr(signal, "connect"):
                signal.connect(self._on_mod_updated)
        for signal_name in ("mod_created_signal", "mod_deleted_signal"):
            signal = getattr(metadata_controller, signal_name, None)
            if signal is not None and hasattr(signal, "connect"):
                signal.connect(self.schedule_refresh)
        self.active_list.list_update_signal.connect(self.schedule_refresh)
        self.inactive_list.list_update_signal.connect(self.schedule_refresh)
        self.active_list.currentItemChanged.connect(self._on_list_current_changed)
        self.active_list.itemClicked.connect(self._on_list_item_clicked)
        self.inactive_list.currentItemChanged.connect(self._on_list_current_changed)

    # ------------------------------------------------------------------
    # Building / refreshing
    # ------------------------------------------------------------------

    def _current_layout_path(self) -> Path:
        return Path(self.settings.current_instance_path) / LAYOUT_FILE_NAME

    @staticmethod
    def _real_uuids(paths: list[str]) -> list[str]:
        return [p for p in paths if not is_divider_uuid(p)]

    def _installed_uuids(self) -> list[str]:
        uuids: list[str] = []
        seen: set[str] = set()
        for p in self._real_uuids(self.active_list.paths) + self._real_uuids(
            self.inactive_list.paths
        ):
            if p not in seen:
                seen.add(p)
                uuids.append(p)
        # Sort new mods by name so first run is readable
        return uuids

    def _mod_name(self, uuid: str) -> str:
        mod = self.metadata_controller.get_mod(uuid)
        if mod is None:
            return Path(uuid).name
        return str(mod.name or Path(uuid).name)

    def schedule_refresh(self, *_args: Any) -> None:
        self._refresh_timer.start()

    def refresh(self) -> None:
        """Sync the tree with the current Active/Inactive lists."""
        # Lists are mid-update (queued inserts), try again shortly
        if (
            len(self.active_list.paths) != self.active_list.count()
            or len(self.inactive_list.paths) != self.inactive_list.count()
        ):
            self._refresh_timer.start()
            return

        layout_path = self._current_layout_path()
        if layout_path != self._layout_path:
            # First build, or the instance changed
            if self._layout_path is not None:
                self.save()
            self._layout_path = layout_path
            self._build_from_layout()
        else:
            self._sync_mods()
        self._update_checks()
        self._update_positions()
        self.apply_filter(self.search.text())

    def _build_from_layout(self) -> None:
        assert self._layout_path is not None
        installed = self._installed_uuids()
        saved = load_layout(self._layout_path)
        if not saved:
            installed = sorted(installed, key=lambda u: self._mod_name(u).lower())
        entries = merge_layout(saved, installed)

        self._updating = True
        try:
            self.tree.clear()
            self._mod_items.clear()
            root = self.tree.invisibleRootItem()
            collapse_later: list[QTreeWidgetItem] = []
            for entry in entries:
                if entry["type"] == KIND_SEP:
                    sep = self._make_separator(
                        entry["name"], entry.get("color"), parent=root
                    )
                    for uuid in entry["mods"]:
                        self._make_mod_item(uuid, parent=sep)
                    if entry.get("collapsed"):
                        collapse_later.append(sep)
                    else:
                        sep.setExpanded(True)
                else:
                    self._make_mod_item(entry["path"], parent=root)
            for sep in collapse_later:
                sep.setExpanded(False)
        finally:
            self._updating = False

    def _sync_mods(self) -> None:
        """Add newly installed mods, drop removed ones, keep everything else."""
        installed = self._installed_uuids()
        installed_set = set(installed)
        self._updating = True
        try:
            for uuid in list(self._mod_items):
                if uuid in installed_set:
                    continue
                # Only forget a mod once it is really gone from disk/metadata
                if self.metadata_controller.get_mod(uuid) is not None:
                    continue
                item = self._mod_items.pop(uuid)
                parent = item.parent() or self.tree.invisibleRootItem()
                parent.removeChild(item)
            root = self.tree.invisibleRootItem()
            added = False
            for uuid in installed:
                if uuid not in self._mod_items:
                    self._make_mod_item(uuid, parent=root)
                    added = True
                else:
                    # Versions and icons change when a mod updates
                    self._fill_mod_item(self._mod_items[uuid], uuid)
        finally:
            self._updating = False
        if added:
            self._schedule_save()

    def _parked(self) -> set[str]:
        return set(getattr(self.active_list, "parked_uuids", set()))

    def _update_checks(self) -> None:
        # Mods disabled in place in the load order show unticked here
        active = set(self._real_uuids(self.active_list.paths)) - self._parked()
        self._updating = True
        try:
            for uuid, item in self._mod_items.items():
                state = (
                    Qt.CheckState.Checked if uuid in active else Qt.CheckState.Unchecked
                )
                if item.checkState(0) != state:
                    item.setCheckState(0, state)
        finally:
            self._updating = False
        self.label.setText(
            self.tr("Mods [{active}/{total}]").format(
                active=len(active & set(self._mod_items)), total=len(self._mod_items)
            )
        )

    def _fill_mod_item(self, item: QTreeWidgetItem, uuid: str) -> None:
        """Name, tooltip, flags and version from the current metadata."""
        mod = self.metadata_controller.get_mod(uuid)
        name = self._mod_name(uuid)
        if item.text(0) != name:
            item.setText(0, name)
        package_id = str(mod.package_id) if isinstance(mod, AboutXmlMod) else ""
        item.setToolTip(0, f"{package_id}\n{uuid}" if package_id else uuid)
        if mod is not None:
            source = _SOURCE_ICONS.get(mod.mod_type, "local_icon.png")
            kind = "csharp.png" if getattr(mod, "c_sharp_mod", False) else "xml.png"
            flags_key = (source, kind)
            if item.data(COL_FLAGS, KEY_ROLE) != f"{source}|{kind}":
                item.setData(COL_FLAGS, KEY_ROLE, f"{source}|{kind}")
                item.setIcon(COL_FLAGS, flags_icon(*flags_key))
            item.setToolTip(
                COL_FLAGS,
                self.tr("{source}, {kind}").format(
                    source=mod.mod_type.name.replace("_", " ").title(),
                    kind="C#" if kind == "csharp.png" else "XML",
                ),
            )
        version = (
            str(mod.mod_version)
            if isinstance(mod, AboutXmlMod) and mod.mod_version
            else ""
        )
        if item.text(COL_VERSION) != version:
            item.setText(COL_VERSION, version)
            item.setForeground(COL_VERSION, QBrush(QColor("#6fbf4a")))

    def _on_mod_updated(self, mod_path: str) -> None:
        """A mod's files changed on disk: refresh its row in place."""
        item = self._mod_items.get(str(mod_path))
        if item is None:
            self.schedule_refresh()
            return
        self._updating = True
        try:
            self._fill_mod_item(item, str(mod_path))
        finally:
            self._updating = False

    def _make_mod_item(self, uuid: str, parent: QTreeWidgetItem) -> QTreeWidgetItem:
        item = QTreeWidgetItem()
        item.setData(0, KIND_ROLE, KIND_MOD)
        item.setData(0, KEY_ROLE, uuid)
        self._fill_mod_item(item, uuid)
        item.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsUserCheckable
            | Qt.ItemFlag.ItemIsDragEnabled
        )
        item.setCheckState(0, Qt.CheckState.Unchecked)
        parent.addChild(item)
        self._mod_items[uuid] = item
        return item

    def _make_separator(
        self, name: str, color: str | None, parent: QTreeWidgetItem
    ) -> QTreeWidgetItem:
        sep = QTreeWidgetItem()
        sep.setData(0, KIND_ROLE, KIND_SEP)
        sep.setText(0, name)
        font = QFont(sep.font(0))
        font.setBold(True)
        sep.setFont(0, font)
        sep.setFlags(
            Qt.ItemFlag.ItemIsEnabled
            | Qt.ItemFlag.ItemIsSelectable
            | Qt.ItemFlag.ItemIsDragEnabled
            | Qt.ItemFlag.ItemIsDropEnabled
        )
        sep.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        sep.setTextAlignment(
            0, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
        )
        font.setItalic(True)
        sep.setFont(0, font)
        self._apply_separator_color(sep, color)
        parent.addChild(sep)
        sep.setFirstColumnSpanned(True)
        return sep

    @staticmethod
    def _apply_separator_color(sep: QTreeWidgetItem, color: str | None) -> None:
        # Colour the separator's text: item backgrounds are overridden by
        # the theme stylesheets, text colour is not.
        sep.setData(0, COLOR_ROLE, color)
        if color:
            sep.setForeground(0, QBrush(QColor(color)))
        else:
            sep.setData(0, Qt.ItemDataRole.ForegroundRole, None)

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def layout_entries(self) -> list[dict[str, Any]]:
        entries: list[dict[str, Any]] = []
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            top = _at(root, i)
            if top.data(0, KIND_ROLE) == KIND_SEP:
                entries.append(
                    {
                        "type": KIND_SEP,
                        "name": top.text(0),
                        "collapsed": not top.isExpanded(),
                        "color": top.data(0, COLOR_ROLE),
                        "mods": [
                            _at(top, j).data(0, KEY_ROLE)
                            for j in range(top.childCount())
                            if _at(top, j).data(0, KIND_ROLE) == KIND_MOD
                        ],
                    }
                )
            else:
                entries.append({"type": KIND_MOD, "path": top.data(0, KEY_ROLE)})
        return entries

    def _schedule_save(self) -> None:
        self._update_positions()
        self._save_timer.start()

    def save(self) -> None:
        if self._layout_path is None:
            return
        save_layout(self._layout_path, self.layout_entries())

    def _on_layout_changed(self) -> None:
        self._schedule_save()

    def _update_positions(self) -> None:
        """Number the mods top to bottom (cosmetic, not the load order)."""
        self._updating = True
        try:
            for position, uuid in enumerate(self.iter_mod_uuids(), start=1):
                item = self._mod_items.get(uuid)
                if item is not None and item.text(COL_POS) != str(position):
                    item.setText(COL_POS, str(position))
        finally:
            self._updating = False

    def _on_expand_changed(self, item: QTreeWidgetItem) -> None:
        if not self._updating:
            self._schedule_save()

    # ------------------------------------------------------------------
    # Activating / deactivating
    # ------------------------------------------------------------------

    def _on_item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        if self._updating or item.data(0, KIND_ROLE) != KIND_MOD:
            return
        uuid = item.data(0, KEY_ROLE)
        if item.checkState(0) == Qt.CheckState.Checked:
            self.activate([uuid])
        else:
            self.deactivate([uuid])

    def activate(self, uuids: list[str]) -> None:
        """Move mods from the Inactive list to the end of the Active list."""
        aml, iml = self.active_list, self.inactive_list
        moved = False
        parked = self._parked()
        for uuid in uuids:
            if uuid in parked:
                # Disabled in place: enable it where it already sits
                self.unpark_requested.emit(uuid)
                continue
            if uuid not in iml.paths:
                continue
            idx = iml.paths.index(uuid)
            item = iml.item(idx)
            iml.paths.remove(uuid)
            iml.takeItem(idx)
            aml.insertItem(aml.count(), item)
            moved = True
        if moved:
            logger.debug(f"USER ACTION: library activated {len(uuids)} mod(s)")
        self.schedule_refresh()

    def deactivate(self, uuids: list[str]) -> None:
        """Move mods from the Active list to the Inactive list."""
        aml, iml = self.active_list, self.inactive_list
        moved = False
        for uuid in uuids:
            if uuid not in aml.paths:
                continue
            # Unticking in the library removes the mod from the load order
            # completely, also when it was only disabled in place
            getattr(aml, "parked_uuids", set()).discard(uuid)
            idx = aml.paths.index(uuid)
            item = aml.item(idx)
            aml.paths.remove(uuid)
            aml.takeItem(idx)
            iml.insertItem(iml.count(), item)
            moved = True
        if moved:
            logger.debug(f"USER ACTION: library deactivated {len(uuids)} mod(s)")
        self.schedule_refresh()

    # ------------------------------------------------------------------
    # Selection sync with the Active / Inactive lists
    # ------------------------------------------------------------------

    def _show_mod_info(self, uuid: str) -> None:
        """Select the mod in its real list so the info panel updates."""
        for lst in (self.active_list, self.inactive_list):
            if uuid in lst.paths:
                item = lst.item(lst.paths.index(uuid))
                if item is None:
                    return
                self._syncing_selection = True
                try:
                    already_current = lst.currentItem() is item
                    # Changing the current item makes the list itself
                    # update the info panel; only emit when it won't.
                    lst.setCurrentItem(item)
                    if lst is self.active_list:
                        lst.scrollToItem(
                            item, QAbstractItemView.ScrollHint.PositionAtCenter
                        )
                    if already_current:
                        lst.mod_info_signal.emit(uuid, item)
                finally:
                    self._syncing_selection = False
                return

    def _on_current_item_changed(
        self, current: QTreeWidgetItem | None, previous: QTreeWidgetItem | None
    ) -> None:
        if self._syncing_selection or current is None:
            return
        if current.data(0, KIND_ROLE) == KIND_MOD:
            self._show_mod_info(current.data(0, KEY_ROLE))

    def _on_item_clicked(self, item: QTreeWidgetItem, column: int) -> None:
        # currentItemChanged doesn't fire when clicking the already-current
        # item after looking at another list, so handle clicks too.
        if item.data(0, KIND_ROLE) == KIND_MOD and not self._syncing_selection:
            self._show_mod_info(item.data(0, KEY_ROLE))

    def _on_list_current_changed(self, current: Any, previous: Any) -> None:
        if self._syncing_selection or current is None:
            return
        data = current.data(Qt.ItemDataRole.UserRole)
        if data is None or getattr(data, "is_divider", False):
            return
        self.highlight(data["path"])

    def _on_list_item_clicked(self, item: Any) -> None:
        self._on_list_current_changed(item, None)

    def highlight(self, uuid: str) -> None:
        """Select and scroll to a mod in the library."""
        item = self._mod_items.get(uuid)
        if item is None:
            return
        self._syncing_selection = True
        try:
            parent = item.parent()
            if parent is not None and not parent.isExpanded():
                parent.setExpanded(True)
            self.tree.setCurrentItem(item)
            self.tree.scrollToItem(item, QAbstractItemView.ScrollHint.EnsureVisible)
        finally:
            self._syncing_selection = False

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def apply_filter(self, text: str | None = None) -> None:
        """Apply the search box and the source (flag) filter buttons."""
        if text is None:
            text = self.search.text()
        pattern = text.strip().lower()
        sources = self._active_sources()
        filtering = bool(pattern) or bool(sources)
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            top = _at(root, i)
            if top.data(0, KIND_ROLE) == KIND_SEP:
                any_visible = False
                sep_match = bool(pattern) and pattern in top.text(0).lower()
                for j in range(top.childCount()):
                    child = _at(top, j)
                    visible = self._source_ok(child, sources) and (
                        sep_match or self._matches(child, pattern)
                    )
                    child.setHidden(not visible)
                    any_visible = any_visible or visible
                top.setHidden(filtering and not any_visible)
            else:
                top.setHidden(
                    not (self._source_ok(top, sources) and self._matches(top, pattern))
                )

    def _active_sources(self) -> set[str]:
        return {
            source
            for source, button in self.source_buttons.items()
            if button.isChecked()
        }

    @staticmethod
    def _source_ok(item: QTreeWidgetItem, sources: set[str]) -> bool:
        if not sources:
            return True
        flags = item.data(COL_FLAGS, KEY_ROLE)
        return isinstance(flags, str) and flags.split("|", 1)[0] in sources

    def _matches(self, item: QTreeWidgetItem, pattern: str) -> bool:
        if not pattern:
            return True
        if pattern in item.text(0).lower():
            return True
        return pattern in str(item.toolTip(0)).lower()

    # ------------------------------------------------------------------
    # Separators and context menu
    # ------------------------------------------------------------------

    def _top_level_index_for(self, item: QTreeWidgetItem | None) -> int:
        root = self.tree.invisibleRootItem()
        if item is None:
            return root.childCount()
        top = item.parent() or item
        return root.indexOfChild(top)

    def add_separator(self, above: QTreeWidgetItem | None = None) -> None:
        name, ok = QInputDialog.getText(
            self, self.tr("Add separator"), self.tr("Separator name:")
        )
        if not ok or not name.strip():
            return
        root = self.tree.invisibleRootItem()
        index = (
            self._top_level_index_for(above) if above is not None else root.childCount()
        )
        sep = self._make_separator(name.strip(), None, parent=root)
        root.removeChild(sep)
        root.insertChild(index, sep)
        # Move selected mods into the new separator
        selected = [
            i for i in self.tree.selectedItems() if i.data(0, KIND_ROLE) == KIND_MOD
        ]
        for mod_item in selected:
            parent = mod_item.parent() or root
            parent.removeChild(mod_item)
            sep.addChild(mod_item)
        sep.setExpanded(True)
        self._schedule_save()

    def _rename_separator(self, sep: QTreeWidgetItem) -> None:
        name, ok = QInputDialog.getText(
            self,
            self.tr("Rename separator"),
            self.tr("Separator name:"),
            text=sep.text(0),
        )
        if ok and name.strip():
            sep.setText(0, name.strip())
            self._schedule_save()

    def _remove_separator(self, sep: QTreeWidgetItem) -> None:
        """Remove a separator, keeping its mods in place."""
        root = self.tree.invisibleRootItem()
        index = root.indexOfChild(sep)
        children = [_take(sep, 0) for _ in range(sep.childCount())]
        root.removeChild(sep)
        for offset, child in enumerate(children):
            root.insertChild(index + offset, child)
        self._schedule_save()

    def _color_separator(self, sep: QTreeWidgetItem) -> None:
        current = sep.data(0, COLOR_ROLE)
        color = QColorDialog.getColor(
            QColor(current) if current else QColor("#7a6a4f"), self
        )
        if color.isValid():
            self._apply_separator_color(sep, color.name())
            self._schedule_save()

    def _clear_separator_color(self, sep: QTreeWidgetItem) -> None:
        self._apply_separator_color(sep, None)
        self._schedule_save()

    def _mods_in(self, sep: QTreeWidgetItem) -> list[str]:
        return [
            _at(sep, j).data(0, KEY_ROLE)
            for j in range(sep.childCount())
            if _at(sep, j).data(0, KIND_ROLE) == KIND_MOD
        ]

    def _set_all_expanded(self, expanded: bool) -> None:
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            top = _at(root, i)
            if top.data(0, KIND_ROLE) == KIND_SEP:
                top.setExpanded(expanded)
        self._schedule_save()

    def separator_names(self) -> list[str]:
        root = self.tree.invisibleRootItem()
        return [
            child.text(0)
            for i in range(root.childCount())
            if (child := root.child(i)) is not None
            and child.data(0, KIND_ROLE) == KIND_SEP
        ]

    def mods_in_separator(self, name: str) -> list[str]:
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            child = root.child(i)
            if (
                child is not None
                and child.data(0, KIND_ROLE) == KIND_SEP
                and child.text(0) == name
            ):
                return self._mods_in(child)
        return []

    def _visible_mod_uuids(self) -> list[str]:
        """Mods not hidden by the search box."""
        result: list[str] = []
        for uuid, item in self._mod_items.items():
            parent = item.parent()
            if item.isHidden() or (parent is not None and parent.isHidden()):
                continue
            result.append(uuid)
        return result

    def _add_all_mods_menu(
        self, menu: QMenu, item: QTreeWidgetItem | None
    ) -> dict[QAction, Callable[[], None]]:
        """MO2's "All mods" submenu plus the selection actions."""
        callbacks: dict[QAction, Callable[[], None]] = {}

        def add(target: QMenu, text: str, callback: Callable[[], None]) -> None:
            action = target.addAction(text)
            callbacks[action] = callback

        all_menu = menu.addMenu(self.tr("All mods"))
        add(
            all_menu,
            self.tr("Create separator..."),
            lambda: self.add_separator(above=item),
        )
        all_menu.addSeparator()
        add(
            all_menu,
            self.tr("Enable all visible"),
            lambda: self.activate(self._visible_mod_uuids()),
        )
        add(
            all_menu,
            self.tr("Disable all visible"),
            lambda: self.deactivate(self._visible_mod_uuids()),
        )
        all_menu.addSeparator()
        add(all_menu, self.tr("Expand all"), lambda: self._set_all_expanded(True))
        add(all_menu, self.tr("Collapse all"), lambda: self._set_all_expanded(False))
        all_menu.addSeparator()
        add(all_menu, self.tr("Refresh"), self.refresh_requested.emit)
        add(
            all_menu,
            self.tr("Rescan overrides"),
            self.rescan_overrides_requested.emit,
        )
        add(
            all_menu,
            self.tr("Find the broken mod..."),
            self.find_broken_requested.emit,
        )
        selected_mods = self._selected_mod_uuids()
        if selected_mods:
            # MO2 style "Send to": move the selected mods into a separator
            send_menu = menu.addMenu(self.tr("Send to"))
            root = self.tree.invisibleRootItem()
            separators = [
                child
                for i in range(root.childCount())
                if (child := root.child(i)) is not None
                and child.data(0, KIND_ROLE) == KIND_SEP
            ]
            for sep in separators:
                add(send_menu, sep.text(0), self._send_to_callback(selected_mods, sep))
            if separators:
                send_menu.addSeparator()
            add(
                send_menu,
                self.tr("No separator (bottom)"),
                lambda: self.send_to(selected_mods, None),
            )
            add(
                send_menu,
                self.tr("New separator..."),
                lambda: self.add_separator(above=None),
            )
            add(menu, self.tr("Enable selected"), lambda: self.activate(selected_mods))
            add(
                menu,
                self.tr("Disable selected"),
                lambda: self.deactivate(selected_mods),
            )
        return callbacks

    def _send_to_callback(
        self, uuids: list[str], separator: QTreeWidgetItem
    ) -> Callable[[], None]:
        return lambda: self.send_to(uuids, separator)

    def _respan_separators(self) -> None:
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            top = root.child(i)
            if top is not None and top.data(0, KIND_ROLE) == KIND_SEP:
                top.setFirstColumnSpanned(True)

    def _next_visible_mod(
        self, item: QTreeWidgetItem, moving: set[str]
    ) -> QTreeWidgetItem | None:
        """The mod row the selection should land on once ``item`` leaves."""
        for step in (self.tree.itemBelow, self.tree.itemAbove):
            cursor: QTreeWidgetItem | None = item
            while (cursor := step(cursor)) is not None:  # type: ignore[arg-type]
                if (
                    cursor.data(0, KIND_ROLE) == KIND_MOD
                    and cursor.data(0, KEY_ROLE) not in moving
                ):
                    return cursor
        return None

    def send_to(self, uuids: list[str], separator: QTreeWidgetItem | None) -> None:
        """
        Move mods to the end of a separator (or to the bottom, ungrouped).

        The view stays where it is: no scrolling, the target separator keeps
        its collapsed/expanded state, and the selection moves to the next mod.
        """
        root = self.tree.invisibleRootItem()
        target = separator if separator is not None else root
        moving = set(uuids)
        scrollbar = self.tree.verticalScrollBar()
        scroll = scrollbar.value()
        current = self.tree.currentItem()
        next_item = (
            self._next_visible_mod(current, moving)
            if current is not None and current.data(0, KEY_ROLE) in moving
            else current
        )
        self._updating = True
        try:
            for uuid in uuids:
                item = self._mod_items.get(uuid)
                if item is None:
                    continue
                parent = item.parent() or root
                parent.removeChild(item)
                target.addChild(item)
        finally:
            self._updating = False
        self.tree.clearSelection()
        if next_item is not None:
            self.tree.setCurrentItem(
                next_item, 0, QItemSelectionModel.SelectionFlag.ClearAndSelect
            )
        self._respan_separators()
        scrollbar.setValue(scroll)
        QTimer.singleShot(0, lambda: scrollbar.setValue(scroll))
        self._update_positions()
        self._schedule_save()

    def _selected_mod_uuids(self) -> list[str]:
        return [
            i.data(0, KEY_ROLE)
            for i in self.tree.selectedItems()
            if i.data(0, KIND_ROLE) == KIND_MOD
        ]

    def _show_context_menu(self, pos: Any) -> None:
        item = self.tree.itemAt(pos)
        global_pos = self.tree.viewport().mapToGlobal(pos)
        if (
            item is not None
            and item.data(0, KIND_ROLE) == KIND_MOD
            and self._show_mod_menu(item, global_pos)
        ):
            return
        menu = QMenu(self)
        callbacks = self._add_all_mods_menu(menu, item)
        if item is not None and item.data(0, KIND_ROLE) == KIND_SEP:
            sep = item
            mods = self._mods_in(sep)
            menu.addSeparator()
            menu.addAction(
                self.tr("Enable all in separator"), lambda: self.activate(mods)
            )
            menu.addAction(
                self.tr("Disable all in separator"), lambda: self.deactivate(mods)
            )
            menu.addSeparator()
            menu.addAction(
                self.tr("Rename separator..."), lambda: self._rename_separator(sep)
            )
            menu.addAction(self.tr("Set color..."), lambda: self._color_separator(sep))
            if sep.data(0, COLOR_ROLE):
                menu.addAction(
                    self.tr("Clear color"), lambda: self._clear_separator_color(sep)
                )
            menu.addAction(
                self.tr("Remove separator (keep mods)"),
                lambda: self._remove_separator(sep),
            )
        action = menu.exec(global_pos)
        if action in callbacks:
            callbacks[action]()

    def _show_mod_menu(self, item: QTreeWidgetItem, global_pos: Any) -> bool:
        """
        Show RimSort's own mod menu for the clicked mod(s), with the library
        actions on top. The mods are selected in their real list (Active or
        Inactive) first, because RimSort's menu acts on that selection.
        """
        uuid = item.data(0, KEY_ROLE)
        lst = (
            self.active_list
            if uuid in self.active_list.paths
            else self.inactive_list
            if uuid in self.inactive_list.paths
            else None
        )
        if lst is None:
            return False
        if not item.isSelected():
            self.tree.setCurrentItem(item)
        uuids = [u for u in self._selected_mod_uuids() if u in lst.paths] or [uuid]
        self._syncing_selection = True
        try:
            real_item = lst.item(lst.paths.index(uuid))
            lst.setCurrentItem(real_item)
            lst.clearSelection()
            for u in uuids:
                lst.item(lst.paths.index(u)).setSelected(True)
        finally:
            self._syncing_selection = False
        lst.show_mod_context_menu(
            real_item,
            lst.mapFromGlobal(global_pos),
            prepend=lambda menu: self._add_all_mods_menu(menu, item),
        )
        return True

    # Iterate all mod items (used by tests)
    def iter_mod_uuids(self) -> list[str]:
        result: list[str] = []
        it = QTreeWidgetItemIterator(self.tree)
        while it.value():
            item = it.value()
            if item.data(0, KIND_ROLE) == KIND_MOD:
                result.append(item.data(0, KEY_ROLE))
            it += 1
        return result
