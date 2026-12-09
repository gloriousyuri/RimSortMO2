"""
Conflicts tab: every texture or sound the selected mod shares with another
active mod, with both versions side by side and which one the game uses.
"""

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.services.override_scanner import find_asset_file
from app.views.override_highlight import OverrideHighlighter

MAX_ROWS = 3000
PREVIEW_SIZE = 220
OTHER_ROLE = Qt.ItemDataRole.UserRole
KEY_ROLE = Qt.ItemDataRole.UserRole + 1


class _Preview(QFrame):
    """One side of the comparison: mod name, image and whether it wins."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("mo2ConflictPreview")
        layout = QVBoxLayout(self)
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setMinimumSize(PREVIEW_SIZE // 2, PREVIEW_SIZE // 2)
        self.status = QLabel()
        self.status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.title)
        layout.addWidget(self.image, 1)
        layout.addWidget(self.status)

    def show_asset(self, name: str, path: Path | None, wins: bool) -> None:
        self.title.setText(name)
        self.status.setText(self.tr("Used in game") if wins else self.tr("Overridden"))
        self.status.setStyleSheet("color: #81c784;" if wins else "color: #e57373;")
        pixmap = QPixmap(str(path)) if path is not None else QPixmap()
        if path is None:
            self.image.setPixmap(QPixmap())
            self.image.setText(self.tr("File not found"))
        elif pixmap.isNull():
            # Sounds, or formats Qt cannot draw (DDS, PSD)
            self.image.setPixmap(QPixmap())
            self.image.setText(path.name)
        else:
            self.image.setText("")
            self.image.setPixmap(
                pixmap.scaled(
                    PREVIEW_SIZE,
                    PREVIEW_SIZE,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    def clear(self) -> None:
        self.title.setText("")
        self.status.setText("")
        self.image.setPixmap(QPixmap())
        self.image.setText("")


class ConflictsPanel(QWidget):
    # Double-click on a row: select that other mod
    select_mod_requested = Signal(str)

    def __init__(
        self, highlighter: OverrideHighlighter, metadata_controller: Any
    ) -> None:
        super().__init__()
        self.highlighter = highlighter
        self.metadata_controller = metadata_controller
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        splitter = QSplitter(Qt.Orientation.Vertical)
        self.table = QTreeWidget()
        self.table.setObjectName("mo2ConflictsTable")
        self.table.setRootIsDecorated(False)
        self.table.setAlternatingRowColors(True)
        self.table.setColumnCount(3)
        self.table.setHeaderLabels(
            [self.tr("File"), self.tr("Other mod"), self.tr("Used in game")]
        )
        self.table.setColumnWidth(0, 260)
        self.table.setColumnWidth(1, 170)
        self.table.currentItemChanged.connect(self._show_preview)
        self.table.itemDoubleClicked.connect(self._select_other)
        splitter.addWidget(self.table)
        previews = QWidget()
        previews_layout = QHBoxLayout(previews)
        previews_layout.setContentsMargins(0, 0, 0, 0)
        self.left = _Preview()
        self.right = _Preview()
        previews_layout.addWidget(self.left)
        previews_layout.addWidget(self.right)
        splitter.addWidget(previews)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        layout.addWidget(splitter, 1)
        highlighter.changed.connect(self.refresh)
        self.refresh()

    def _name(self, uuid: str) -> str:
        mod = self.metadata_controller.get_mod(uuid)
        return str(getattr(mod, "name", None) or Path(uuid).name)

    def _mod_path(self, uuid: str) -> Path:
        mod = self.metadata_controller.get_mod(uuid)
        path = getattr(mod, "mod_path", None) if mod is not None else None
        return Path(path) if path else Path(uuid)

    def refresh(self) -> None:
        """Rebuild the list for the mod that is selected right now."""
        hl = self.highlighter
        focus = hl.focus
        self.table.clear()
        self.left.clear()
        self.right.clear()
        info = hl.overrides.get(focus) if focus else None
        if focus is None:
            self.summary.setText(self.tr("Select a mod to see its file conflicts."))
            return
        if info is None:
            self.summary.setText(
                self.tr(
                    "{name} shares no textures or sounds with other active mods."
                ).format(name=self._name(focus))
            )
            return
        own = hl.mod_assets.get(focus, frozenset())
        rows: list[tuple[str, str, bool]] = []
        for other in list(info.wins) + list(info.loses):
            focus_wins = other in info.wins
            for key in sorted(own & hl.mod_assets.get(other, frozenset())):
                rows.append((key, other, focus_wins))
        rows.sort(key=lambda r: (r[0], self._name(r[1]).lower()))
        self.summary.setText(
            self.tr(
                "{name}: {files} shared file(s). Wins against {wins} mod(s), "
                "loses to {loses} mod(s)."
            ).format(
                name=self._name(focus),
                files=len(rows),
                wins=len(info.wins),
                loses=len(info.loses),
            )
        )
        for key, other, focus_wins in rows[:MAX_ROWS]:
            item = QTreeWidgetItem(
                [
                    key,
                    self._name(other),
                    self._name(focus) if focus_wins else self._name(other),
                ]
            )
            item.setData(0, OTHER_ROLE, other)
            item.setData(0, KEY_ROLE, focus_wins)
            item.setToolTip(0, key)
            self.table.addTopLevelItem(item)
        if len(rows) > MAX_ROWS:
            self.summary.setText(
                self.summary.text()
                + " "
                + self.tr("Showing the first {count}.").format(count=MAX_ROWS)
            )

    def _show_preview(
        self, current: QTreeWidgetItem | None, previous: QTreeWidgetItem | None
    ) -> None:
        hl = self.highlighter
        if current is None or hl.focus is None:
            return
        key = current.text(0)
        other = current.data(0, OTHER_ROLE)
        focus_wins = bool(current.data(0, KEY_ROLE))
        for side, uuid, wins in (
            (self.left, hl.focus, focus_wins),
            (self.right, other, not focus_wins),
        ):
            path = find_asset_file(
                self._mod_path(uuid), key, hl.game_version, hl.active_ids
            )
            side.show_asset(self._name(uuid), path, wins)

    def _select_other(self, item: QTreeWidgetItem, column: int) -> None:
        other = item.data(0, OTHER_ROLE)
        if isinstance(other, str):
            self.select_mod_requested.emit(other)
