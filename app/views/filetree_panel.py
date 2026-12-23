"""
Filetree tab: the files of the selected mod, view only.

Folders are read when they are opened, and nothing watches the disk:
a file watcher would keep the mod's folder locked on Windows and make zip
updates fail.
"""

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QShowEvent
from PySide6.QtWidgets import (
    QFileIconProvider,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.services.override_scanner import locate_assets
from app.utils.generic import copy_to_clipboard_safely, platform_specific_open
from app.views.override_highlight import OverrideHighlighter

PATH_ROLE = Qt.ItemDataRole.UserRole
LOADED_ROLE = Qt.ItemDataRole.UserRole + 1
MAX_MATCHES = 2000
WIN_TEXT = QColor("#81c784")
LOSE_TEXT = QColor("#e57373")
# Opening these would run them, so they are shown in their folder instead
RUNNABLE = {
    ".bat",
    ".cmd",
    ".com",
    ".dll",
    ".exe",
    ".hta",
    ".jar",
    ".js",
    ".jse",
    ".lnk",
    ".msi",
    ".ps1",
    ".py",
    ".pyw",
    ".reg",
    ".scr",
    ".sh",
    ".url",
    ".vbe",
    ".vbs",
    ".wsf",
}


def format_size(size: int) -> str:
    """
    >>> format_size(900), format_size(2048), format_size(5 * 1024 * 1024)
    ('900 B', '2.0 KB', '5.0 MB')
    """
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def show_in_folder(path: Path) -> None:
    """Open the file manager at ``path``, with the file selected on Windows."""
    if sys.platform == "win32" and path.is_file():
        # explorer wants the path quoted right after "/select,"
        subprocess.Popen(f'explorer /select,"{path}"')
        return
    platform_specific_open(path if path.is_dir() else path.parent)


class FiletreePanel(QWidget):
    def __init__(
        self, highlighter: OverrideHighlighter, metadata_controller: Any
    ) -> None:
        super().__init__()
        self.highlighter = highlighter
        self.metadata_controller = metadata_controller
        self.uuid: str | None = None
        self.root: Path | None = None
        self._stale = False
        # Resolved file or folder path -> overridden by another mod?
        self._conflicts: dict[str, bool] = {}
        self._icons = QFileIconProvider()
        self._icons.setOptions(QFileIconProvider.Option.DontUseCustomDirectoryIcons)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self.title = QLabel()
        self.title.setWordWrap(True)
        layout.addWidget(self.title)
        row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(self.tr("Search files..."))
        self.search.setClearButtonEnabled(True)
        self.open_button = QPushButton(self.tr("Open folder"))
        row.addWidget(self.search, 1)
        row.addWidget(self.open_button)
        layout.addLayout(row)
        self.tree = QTreeWidget()
        self.tree.setObjectName("mo2Filetree")
        self.tree.setHeaderLabels([self.tr("Name"), self.tr("Size")])
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setExpandsOnDoubleClick(True)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        self.tree.setColumnWidth(1, 90)
        layout.addWidget(self.tree, 1)
        self.legend = QLabel(
            self.tr("Green: this mod's file is used. Red: another mod overrides it.")
        )
        self.legend.setWordWrap(True)
        layout.addWidget(self.legend)

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(250)
        self._search_timer.timeout.connect(self._rebuild)
        self.search.textChanged.connect(lambda _: self._search_timer.start())
        self.open_button.clicked.connect(self._open_root)
        self.tree.itemExpanded.connect(self._load_children)
        self.tree.itemDoubleClicked.connect(self._on_double_click)
        self.tree.customContextMenuRequested.connect(self._context_menu)
        highlighter.changed.connect(self._on_conflicts_changed)
        updated = getattr(metadata_controller, "mod_metadata_updated_signal", None)
        if updated is not None and hasattr(updated, "connect"):
            updated.connect(self._on_mod_updated)
        self._rebuild()

    # ------------------------------------------------------------ selection

    def on_mod_selected(self, uuid: str, _item: object = None) -> None:
        if uuid == self.uuid:
            return
        self.uuid = uuid
        self._refresh()

    def _on_mod_updated(self, uuid: str) -> None:
        if str(uuid) == self.uuid:
            self._refresh()

    def _on_conflicts_changed(self) -> None:
        # Only colours change, so opened folders stay open
        if not self.isVisible():
            self._stale = True
            return
        self._find_conflicts()
        self._recolor()

    def _refresh(self) -> None:
        """Rebuild now if the tab is showing, otherwise when it is opened."""
        if self.isVisible():
            self._rebuild()
        else:
            self._stale = True

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self._stale:
            self._rebuild()

    # ------------------------------------------------------------ building

    def _rebuild(self) -> None:
        self._stale = False
        self.tree.clear()
        mod = self.metadata_controller.get_mod(self.uuid) if self.uuid else None
        path = getattr(mod, "mod_path", None) if mod is not None else None
        self.root = Path(path) if path else None
        available = self.root is not None and self.root.is_dir()
        self.open_button.setEnabled(available)
        self.legend.setVisible(False)
        self._conflicts = {}
        if self.root is None or not available:
            self.title.setText(
                self.tr("Select a mod to see its files.")
                if self.uuid is None
                else self.tr("This mod's folder was not found.")
            )
            return
        self.title.setText(str(getattr(mod, "name", None) or self.root.name))
        self._find_conflicts()
        needle = self.search.text().strip().lower()
        if needle:
            self._fill_matches(self.root, needle)
        else:
            self._fill_folder(self.tree.invisibleRootItem(), self.root)

    def _find_conflicts(self) -> None:
        self._conflicts = {}
        hl = self.highlighter
        info = hl.overrides.get(self.uuid) if self.uuid else None
        if info is not None and self.uuid is not None and self.root is not None:
            own = hl.mod_assets.get(self.uuid, frozenset())
            lost: set[str] = set()
            for other in info.loses:
                lost |= own & hl.mod_assets.get(other, frozenset())
            won: set[str] = set()
            for other in info.wins:
                won |= own & hl.mod_assets.get(other, frozenset())
            files = locate_assets(
                self.root, frozenset(lost | won), hl.game_version, hl.active_ids
            )
            for key, path in files.items():
                overridden = key in lost
                self._conflicts[str(path)] = overridden
                # Tint the folders above too, so the file is easy to find
                for parent in path.parents:
                    if parent == self.root:
                        break
                    folder = str(parent)
                    self._conflicts[folder] = (
                        self._conflicts.get(folder, False) or overridden
                    )
        self.legend.setVisible(bool(self._conflicts))

    def _fill_folder(self, parent: QTreeWidgetItem, folder: Path) -> None:
        try:
            entries = sorted(
                os.scandir(folder), key=lambda e: (not e.is_dir(), e.name.lower())
            )
        except OSError as e:
            logger.debug(f"Filetree: cannot read {folder}: {e}")
            return
        parent.addChildren([self._make_item(e, e.name) for e in entries])

    def _fill_matches(self, root: Path, needle: str) -> None:
        items: list[QTreeWidgetItem] = []
        pending = [root]
        while pending and len(items) < MAX_MATCHES:
            folder = pending.pop()
            try:
                entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
            except OSError:
                continue
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(Path(entry.path))
                elif needle in entry.name.lower():
                    shown = os.path.relpath(entry.path, root)
                    items.append(self._make_item(entry, shown))
        items.sort(key=lambda i: i.text(0).lower())
        self.tree.addTopLevelItems(items[:MAX_MATCHES])
        count = len(items)
        text = (
            self.tr("first {n} matches").format(n=MAX_MATCHES)
            if count >= MAX_MATCHES
            else self.tr("{n} match(es)").format(n=count)
        )
        self.title.setText(f"{self.title.text()}: {text}")

    def _make_item(self, entry: os.DirEntry[str], shown: str) -> QTreeWidgetItem:
        is_dir = entry.is_dir()
        size = ""
        if not is_dir:
            try:
                size = format_size(entry.stat().st_size)
            except OSError:
                pass
        item = QTreeWidgetItem([shown, size])
        item.setData(0, PATH_ROLE, entry.path)
        item.setTextAlignment(
            1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        item.setIcon(
            0,
            self._icons.icon(
                QFileIconProvider.IconType.Folder
                if is_dir
                else QFileIconProvider.IconType.File
            ),
        )
        if is_dir:
            item.setChildIndicatorPolicy(
                QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
            )
        self._color_item(item)
        return item

    def _load_children(self, item: QTreeWidgetItem) -> None:
        if item.data(0, LOADED_ROLE):
            return
        item.setData(0, LOADED_ROLE, True)
        self._fill_folder(item, Path(item.data(0, PATH_ROLE)))
        if item.childCount() == 0:
            item.setChildIndicatorPolicy(
                QTreeWidgetItem.ChildIndicatorPolicy.DontShowIndicator
            )

    def _color_item(self, item: QTreeWidgetItem) -> None:
        overridden = self._conflicts.get(str(Path(item.data(0, PATH_ROLE))))
        if overridden is None:
            item.setData(0, Qt.ItemDataRole.ForegroundRole, None)
        else:
            item.setForeground(0, LOSE_TEXT if overridden else WIN_TEXT)

    def _recolor(self) -> None:
        root = self.tree.invisibleRootItem()
        pending = [root.child(i) for i in range(root.childCount())]
        while pending:
            item = pending.pop()
            if item is None:
                continue
            self._color_item(item)
            pending.extend(item.child(i) for i in range(item.childCount()))

    # ------------------------------------------------------------ actions

    def _open_root(self) -> None:
        if self.root is not None:
            platform_specific_open(self.root)

    def open_path(self, path: Path) -> None:
        if path.suffix.lower() in RUNNABLE:
            show_in_folder(path)
        else:
            platform_specific_open(path)

    def _on_double_click(self, item: QTreeWidgetItem, _column: int) -> None:
        path = Path(item.data(0, PATH_ROLE))
        if path.is_file():
            self.open_path(path)

    def _context_menu(self, position: QPoint) -> None:
        item = self.tree.itemAt(position)
        if item is None:
            return
        path = Path(item.data(0, PATH_ROLE))
        menu = QMenu(self)
        if path.is_dir() or path.suffix.lower() not in RUNNABLE:
            menu.addAction(self.tr("Open"), lambda: self.open_path(path))
        menu.addAction(self.tr("Show in Explorer"), lambda: show_in_folder(path))
        menu.addAction(
            self.tr("Copy path"), lambda: copy_to_clipboard_safely(str(path))
        )
        menu.exec(self.tree.viewport().mapToGlobal(position))
