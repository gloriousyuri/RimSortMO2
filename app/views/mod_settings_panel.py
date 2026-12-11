"""
Mod settings tab: browse, search and edit the settings files mods save in
RimWorld's Config folder.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.services import mod_settings
from app.services.mod_settings import SettingsFile
from app.utils.app_info import AppInfo

FILE_ROLE = Qt.ItemDataRole.UserRole
NODE_ROLE = Qt.ItemDataRole.UserRole + 1


def _backup_dir() -> Path:
    return Path(AppInfo().app_storage_folder) / "modsettings_backups"


class ModSettingsPanel(QWidget):
    """The Mod settings tab."""

    def __init__(self, window: Any) -> None:
        super().__init__()
        self.setObjectName("mo2ModSettingsPanel")
        self.window_ref = window
        self.files: list[SettingsFile] = []
        self.names: dict[str, str] = {}
        self.current: SettingsFile | None = None
        self.tree_data: ET.ElementTree[ET.Element] | None = None
        self.dirty = False
        self._loaded = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        note = QLabel(
            self.tr(
                "Close RimWorld before editing: the game rewrites these files "
                "when it closes. Every save keeps a backup."
            )
        )
        note.setWordWrap(True)
        layout.addWidget(note)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.search = QLineEdit()
        self.search.setPlaceholderText(self.tr("Search names and contents..."))
        self.search.setClearButtonEnabled(True)
        self.file_list = QListWidget()
        self.file_list.setObjectName("mo2ModSettingsList")
        self.reload_button = QPushButton(self.tr("Reload"))
        left_layout.addWidget(self.search)
        left_layout.addWidget(self.file_list, 1)
        left_layout.addWidget(self.reload_button)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel()
        self.title.setWordWrap(True)
        self.editor = QTreeWidget()
        self.editor.setObjectName("mo2ModSettingsTree")
        self.editor.setHeaderLabels([self.tr("Setting"), self.tr("Value")])
        self.editor.setColumnWidth(0, 240)
        self.editor.setAlternatingRowColors(True)
        buttons = QHBoxLayout()
        self.save_button = QPushButton(self.tr("Save"))
        self.revert_button = QPushButton(self.tr("Revert"))
        self.reset_button = QPushButton(self.tr("Reset"))
        self.reset_button.setToolTip(
            self.tr("Deletes this file (after a backup) so the mod starts fresh.")
        )
        self.open_button = QPushButton(self.tr("Open file"))
        self.backups_button = QPushButton(self.tr("Backups"))
        for button in (
            self.save_button,
            self.revert_button,
            self.reset_button,
            self.open_button,
            self.backups_button,
        ):
            buttons.addWidget(button)
        right_layout.addWidget(self.title)
        right_layout.addWidget(self.editor, 1)
        right_layout.addLayout(buttons)

        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        layout.addWidget(splitter, 1)

        self.search.textChanged.connect(self._apply_search)
        self.file_list.currentItemChanged.connect(self._on_file_chosen)
        self.reload_button.clicked.connect(self.reload)
        self.editor.itemChanged.connect(self._on_value_edited)
        self.save_button.clicked.connect(self.save)
        self.revert_button.clicked.connect(self._revert)
        self.reset_button.clicked.connect(self._reset)
        self.open_button.clicked.connect(self._open_file)
        self.backups_button.clicked.connect(self._open_backups)
        self._update_buttons()

    def _config_dir(self) -> Path:
        settings = self.window_ref.main_content_panel.settings
        return Path(settings.instances[settings.current_instance].config_folder)

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        if not self._loaded:
            self._loaded = True
            self.reload()

    # ------------------------------------------------------------ file list

    def _mod_names(self) -> dict[str, str]:
        names: dict[str, str] = {}
        metadata = self.window_ref.main_content_panel.metadata_controller
        for path, mod in metadata.mods_metadata.items():
            name = getattr(mod, "name", "") or ""
            if name:
                names[Path(path).name.lower()] = str(name)
        return names

    def display_name(self, entry: SettingsFile) -> str:
        name = self.names.get(entry.folder.lower(), entry.folder)
        return f"{name} ({entry.settings_class})" if entry.settings_class else name

    def reload(self) -> None:
        if not self._confirm_discard():
            return
        self.names = self._mod_names()
        self.files = mod_settings.list_files(self._config_dir())
        previous = self.current.path if self.current else None
        self.file_list.blockSignals(True)
        self.file_list.clear()
        for entry in sorted(self.files, key=lambda e: self.display_name(e).lower()):
            item = QListWidgetItem(self.display_name(entry))
            item.setToolTip(entry.path.name)
            item.setData(FILE_ROLE, entry)
            self.file_list.addItem(item)
            if previous is not None and entry.path == previous:
                self.file_list.setCurrentItem(item)
        self.file_list.blockSignals(False)
        self._apply_search()
        if previous is not None:
            self._load(self.current)

    def _apply_search(self, *_: Any) -> None:
        needle = self.search.text()
        for i in range(self.file_list.count()):
            item = self.file_list.item(i)
            entry = item.data(FILE_ROLE)
            item.setHidden(not mod_settings.matches(entry, item.text(), needle))

    def _on_file_chosen(self, current: QListWidgetItem | None, previous: Any) -> None:
        if current is None:
            return
        entry = current.data(FILE_ROLE)
        if self.current is not None and entry.path == self.current.path:
            return
        if not self._confirm_discard():
            self.file_list.blockSignals(True)
            self.file_list.setCurrentItem(previous)
            self.file_list.blockSignals(False)
            return
        self._load(entry)

    # ------------------------------------------------------------ editor

    def _load(self, entry: SettingsFile | None) -> None:
        self.current = entry
        self.tree_data = None
        self.editor.blockSignals(True)
        self.editor.clear()
        self.dirty = False
        if entry is None:
            self.title.setText("")
            self.editor.blockSignals(False)
            self._update_buttons()
            return
        self.title.setText(f"<b>{self.display_name(entry)}</b><br>{entry.path.name}")
        try:
            self.tree_data = mod_settings.load(entry.path)
        except (OSError, ET.ParseError) as e:
            self.title.setText(
                self.title.text()
                + "<br>"
                + self.tr("Could not read this file: {error}").format(error=e)
            )
            self.editor.blockSignals(False)
            self._update_buttons()
            return
        root = self.tree_data.getroot()
        if root is not None:
            self._add_element(None, root)
        self.editor.expandToDepth(2)
        self.editor.blockSignals(False)
        self._update_buttons()

    def _add_element(self, parent: QTreeWidgetItem | None, element: ET.Element) -> None:
        children = list(element)
        text = (element.text or "").strip()
        item = QTreeWidgetItem([element.tag, "" if children else text])
        item.setData(0, NODE_ROLE, (element, None))
        if not children:
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
        if parent is None:
            self.editor.addTopLevelItem(item)
        else:
            parent.addChild(item)
        for name, value in element.attrib.items():
            attr = QTreeWidgetItem([f"@{name}", value])
            attr.setData(0, NODE_ROLE, (element, name))
            attr.setFlags(attr.flags() | Qt.ItemFlag.ItemIsEditable)
            item.addChild(attr)
        for child in children:
            self._add_element(item, child)

    def _on_value_edited(self, item: QTreeWidgetItem, column: int) -> None:
        if column == 0:
            # Names are not editable; put the original back
            element, attr = item.data(0, NODE_ROLE)
            self.editor.blockSignals(True)
            item.setText(0, f"@{attr}" if attr else element.tag)
            self.editor.blockSignals(False)
            return
        element, attr = item.data(0, NODE_ROLE)
        value = item.text(1)
        if attr is None:
            element.text = value
        else:
            element.set(attr, value)
        self.dirty = True
        self._update_buttons()

    def save(self) -> None:
        if self.current is None or self.tree_data is None:
            return
        try:
            mod_settings.save(self.tree_data, self.current.path, _backup_dir())
        except OSError as e:
            logger.warning(f"Could not save {self.current.path}: {e}")
            QMessageBox.warning(self, self.tr("Save failed"), str(e))
            return
        self.dirty = False
        self._update_buttons()

    def _revert(self) -> None:
        self.dirty = False
        self._load(self.current)

    def _reset(self) -> None:
        if self.current is None:
            return
        answer = QMessageBox.question(
            self,
            self.tr("Reset to defaults"),
            self.tr(
                "Delete {name}? The mod will use its default settings next time "
                "RimWorld starts. A backup is kept."
            ).format(name=self.current.path.name),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            mod_settings.reset(self.current.path, _backup_dir())
        except OSError as e:
            QMessageBox.warning(self, self.tr("Reset failed"), str(e))
            return
        self.dirty = False
        self.current = None
        self._load(None)
        self.reload()

    def _open_file(self) -> None:
        if self.current is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.current.path)))

    def _open_backups(self) -> None:
        folder = _backup_dir()
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    def _confirm_discard(self) -> bool:
        if not self.dirty:
            return True
        answer = QMessageBox.question(
            self,
            self.tr("Unsaved changes"),
            self.tr("Discard your changes to this file?"),
        )
        if answer == QMessageBox.StandardButton.Yes:
            self.dirty = False
            return True
        return False

    def _update_buttons(self) -> None:
        has_file = self.current is not None
        self.save_button.setEnabled(has_file and self.dirty)
        self.revert_button.setEnabled(has_file and self.dirty)
        self.reset_button.setEnabled(has_file)
        self.open_button.setEnabled(has_file)
