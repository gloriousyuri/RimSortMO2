"""Confirm-and-run window for installing or updating mods from zip files."""

from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.models.metadata.metadata_structure import AboutXmlMod, ModType
from app.services import zip_installer
from app.services.zip_installer import InstalledMod, ZipAction, ZipMod
from app.utils.app_info import AppInfo
from app.views import dialogue
from app.views.install_finish import finish_installs

WARNING_COLOR = "#e0a030"


class ZipInstallDialog(QDialog):
    def __init__(self, parent: QWidget, actions: list[ZipAction]) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Install or update mods from zip"))
        self.setObjectName("mo2ZipDialog")
        self.setMinimumSize(820, 360)
        self.zip_actions = actions
        layout = QVBoxLayout(self)
        layout.addWidget(
            QLabel(
                self.tr(
                    "Tick what to do. Updated mods keep their place in the load "
                    "order; the old version is moved to Mods\\{folder}."
                ).format(folder=zip_installer.BACKUP_FOLDER_NAME)
            )
        )
        if any(action.missing for action in actions):
            warning = QLabel(
                self.tr(
                    "Some zips look incomplete: the installed mod has things the "
                    "zip does not. An update replaces the whole folder, so those "
                    "would be gone. These are left unticked."
                )
            )
            warning.setObjectName("mo2ZipWarning")
            warning.setWordWrap(True)
            warning.setStyleSheet(f"color: {WARNING_COLOR};")
            layout.addWidget(warning)
        self.table = QTreeWidget()
        self.table.setObjectName("mo2ZipTable")
        self.table.setRootIsDecorated(False)
        self.table.setColumnCount(3)
        self.table.setHeaderLabels([self.tr("Mod"), self.tr("Action"), self.tr("Zip")])
        self.table.setColumnWidth(0, 220)
        self.table.setColumnWidth(1, 400)
        for action in actions:
            item = QTreeWidgetItem(
                [
                    action.zip_mod.name,
                    self._describe(action),
                    action.zip_mod.zip_path.name,
                ]
            )
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                0, Qt.CheckState.Checked if action.selected else Qt.CheckState.Unchecked
            )
            item.setToolTip(1, self._describe(action))
            if action.missing:
                item.setForeground(1, QColor(WARNING_COLOR))
            self.table.addTopLevelItem(item)
        layout.addWidget(self.table, 1)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        ok = QPushButton(self.tr("Install"))
        cancel = QPushButton(self.tr("Cancel"))
        ok.clicked.connect(self.accept)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(ok)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

    def _describe(self, action: ZipAction) -> str:
        new = action.zip_mod.version or self.tr("unknown version")
        if action.kind == "update" and action.installed is not None:
            old = action.installed.version or self.tr("unknown")
            text = (
                self.tr("Reinstall {version}").format(version=new)
                if old == new
                else self.tr("Update {old} → {new}").format(old=old, new=new)
            )
            if action.missing:
                return self.tr("Zip lacks {things} ({action})").format(
                    things=", ".join(action.missing), action=text
                )
            return text
        if action.kind == "steam":
            return self.tr(
                "Installed from Steam (not replaced). Tick to add {version} as a "
                "separate local copy"
            ).format(version=new)
        return self.tr("Install new ({version})").format(version=new)

    def chosen(self) -> list[ZipAction]:
        result = []
        for i, action in enumerate(self.zip_actions):
            item = self.table.topLevelItem(i)
            if item is not None and item.checkState(0) == Qt.CheckState.Checked:
                result.append(action)
        return result


def installed_mods(metadata_controller: Any) -> list[InstalledMod]:
    installed: list[InstalledMod] = []
    for uuid, mod in metadata_controller.mods_metadata.items():
        if not isinstance(mod, AboutXmlMod) or not mod.package_id:
            continue
        if mod.mod_type == ModType.LUDEON or not mod.mod_path:
            continue
        installed.append(
            InstalledMod(
                uuid=uuid,
                path=Path(mod.mod_path),
                package_id=str(mod.package_id),
                version=str(mod.mod_version or ""),
                managed_by_steam=mod.mod_type
                in (ModType.STEAM_WORKSHOP, ModType.STEAM_CMD),
            )
        )
    return installed


def run_zip_install(window: Any, zip_mods: list[ZipMod]) -> None:
    """Show the plan, carry out what the user ticks, then update those rows."""
    content = window.main_content_panel
    if not zip_mods:
        dialogue.show_warning(
            title=window.tr("No mods found"),
            text=window.tr("No mods (folders with About/About.xml) were found."),
        )
        return
    settings = content.settings
    mods_dir = Path(settings.instances[settings.current_instance].local_folder)
    actions = zip_installer.plan(
        zip_mods, installed_mods(content.mods_panel.metadata_controller)
    )
    dialog = ZipInstallDialog(window, actions)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return
    done: list[str] = []
    failed: list[str] = []
    updated: list[Path] = []
    created: list[Path] = []
    for action in dialog.chosen():
        try:
            folder = zip_installer.apply(action, mods_dir)
            done.append(action.zip_mod.name)
            if action.kind == "update":
                updated.append(folder)
            else:
                created.append(folder)
        except Exception as e:
            logger.exception(f"Zip install failed for {action.zip_mod.name}")
            failed.append(f"{action.zip_mod.name}: {e}")
    finish_installs(window, mods_dir, updated, created)
    if failed:
        dialogue.show_warning(
            title=window.tr("Some mods were not installed"),
            text=window.tr("{ok} done, {bad} failed.").format(
                ok=len(done), bad=len(failed)
            ),
            information="<br>".join(failed),
        )


def install_from_zips(window: Any, paths: list[str]) -> None:
    zip_mods: list[ZipMod] = []
    for path in paths:
        try:
            zip_mods.extend(zip_installer.inspect_zip(Path(path)))
        except Exception as e:
            logger.warning(f"Could not read {path}: {e}")
    run_zip_install(window, zip_mods)


def pick_zips(window: Any) -> None:
    paths, _ = QFileDialog.getOpenFileNames(
        window, window.tr("Choose mod zip files"), "", "Zip files (*.zip)"
    )
    if paths:
        install_from_zips(window, paths)


def _update_folder_file() -> Path:
    return Path(AppInfo().app_storage_folder) / "mo2_update_folder.txt"


def update_from_folder(window: Any, choose: bool = False) -> None:
    """Newest zip of each mod in the remembered update folder."""
    try:
        folder = _update_folder_file().read_text(encoding="utf-8").strip()
    except OSError:
        folder = ""
    if choose or not folder or not Path(folder).is_dir():
        folder = QFileDialog.getExistingDirectory(
            window, window.tr("Choose the folder with your mod zips"), folder
        )
        if not folder:
            return
        try:
            _update_folder_file().write_text(folder, encoding="utf-8")
        except OSError as e:
            logger.warning(f"Could not remember the update folder: {e}")
    run_zip_install(window, zip_installer.scan_folder(Path(folder)))
