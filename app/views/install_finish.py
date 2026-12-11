"""After installing or updating mods: update only those rows, then check
for duplicate local copies. No full refresh (that rescans Steam)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import QCoreApplication
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QLabel,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.services import duplicate_copies


def _tr(text: str) -> str:
    return QCoreApplication.translate("InstallFinish", text)


class DuplicateDialog(QDialog):
    """Pick which copy to keep for each package ID."""

    def __init__(self, parent: QWidget | None, groups: list[list[Path]]) -> None:
        super().__init__(parent)
        self.setWindowTitle(_tr("Duplicate mods"))
        self.resize(640, 420)
        layout = QVBoxLayout(self)
        info = QLabel(
            _tr(
                "These mods now exist in more than one local folder. RimWorld "
                "only loads one of them. Pick the copy to keep; the others are "
                "moved to the {folder} folder next to Mods."
            ).format(folder=duplicate_copies.DUPLICATES_FOLDER_NAME)
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        self._groups: list[tuple[list[Path], QButtonGroup]] = []
        for group in groups:
            box = QGroupBox(group[0].name)
            box_layout = QVBoxLayout(box)
            buttons = QButtonGroup(box)
            for index, path in enumerate(group):
                radio = QRadioButton(str(path))
                radio.setChecked(index == 0)
                buttons.addButton(radio, index)
                box_layout.addWidget(radio)
            body_layout.addWidget(box)
            self._groups.append((group, buttons))
        body_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)
        box_buttons = QDialogButtonBox()
        box_buttons.addButton(
            _tr("Move the others out"), QDialogButtonBox.ButtonRole.AcceptRole
        )
        box_buttons.addButton(_tr("Leave them"), QDialogButtonBox.ButtonRole.RejectRole)
        box_buttons.accepted.connect(self.accept)
        box_buttons.rejected.connect(self.reject)
        layout.addWidget(box_buttons)

    def to_move(self) -> list[Path]:
        result: list[Path] = []
        for group, buttons in self._groups:
            keep = buttons.checkedId()
            result.extend(p for i, p in enumerate(group) if i != keep)
        return result


def finish_installs(
    window: Any, mods_dir: Path, updated: list[Path], created: list[Path]
) -> None:
    """Re-read only the touched mods, then offer to fix duplicate copies."""
    metadata_controller = window.main_content_panel.metadata_controller
    for path in updated:
        metadata_controller.process_update("local", str(path))
    for path in created:
        metadata_controller.process_creation("local", str(path))
    touched = [*updated, *created]
    if not touched:
        return
    groups = duplicate_copies.local_duplicates(
        metadata_controller.packageid_to_paths, touched, mods_dir
    )
    if not groups:
        return
    dialog = DuplicateDialog(window, groups)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return
    for path in dialog.to_move():
        try:
            duplicate_copies.quarantine(path, mods_dir)
        except OSError as e:
            logger.warning(f"Could not move duplicate {path}: {e}")
            continue
        metadata_controller.process_deletion("local", str(path))
