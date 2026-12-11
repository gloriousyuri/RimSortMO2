"""
Providers tab: install and update mods from curated provider lists and your
own git repositories, and see which of them you already have.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QFont
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.services import mod_providers
from app.services.mod_providers import InstalledInfo, Provider, ProviderSettings
from app.utils.app_info import AppInfo
from app.views.install_finish import finish_installs
from app.views.zip_install_dialog import installed_mods

KEY_ROLE = Qt.ItemDataRole.UserRole
OTHER_GIT_CATEGORY = "other-git-mods"
FILTERS = ("all", "installed", "missing", "updates")


def _settings_path() -> Path:
    return Path(AppInfo().app_storage_folder) / "mo2_providers.json"


def _cache_dir() -> Path:
    return Path(AppInfo().app_storage_folder) / "mo2_providers_cache"


def _category_title(category: str) -> str:
    return category.replace("-", " ").replace("_", " ").title()


class _Task(QObject):
    """Run a function on a worker thread and report back on the GUI thread."""

    done = Signal(object, object)

    def __init__(self, parent: QObject, fn: Callable[[], Any]) -> None:
        super().__init__(parent)
        self._fn = fn

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        try:
            result = self._fn()
        except Exception as e:
            logger.warning(f"Provider task failed: {e}")
            self.done.emit(None, e)
            return
        self.done.emit(result, None)


class SourcesDialog(QDialog):
    """Edit where the provider lists come from."""

    def __init__(self, parent: QWidget | None, settings: ProviderSettings) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Provider list sources"))
        self.resize(720, 260)
        self._tasks: list[_Task] = []
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.list_url = QLineEdit(settings.list_url)
        self.pinned_index = QLineEdit(settings.pinned_index_url)
        self.pinned_template = QLineEdit(settings.pinned_template_url)
        self.token = QLineEdit(settings.token)
        self.token.setEchoMode(QLineEdit.EchoMode.Password)
        self.token.setPlaceholderText(self.tr("Optional gitgud.io token (read_api)"))
        form.addRow(self.tr("Latest list"), self.list_url)
        form.addRow(self.tr("Pinned list index"), self.pinned_index)
        form.addRow(self.tr("Pinned list ({} = version)"), self.pinned_template)
        form.addRow(self.tr("Token"), self.token)
        layout.addLayout(form)
        self.result_label = QLabel()
        self.result_label.setWordWrap(True)
        layout.addWidget(self.result_label)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        test = buttons.addButton(
            self.tr("Test"), QDialogButtonBox.ButtonRole.ActionRole
        )
        reset = buttons.addButton(
            self.tr("Reset to defaults"), QDialogButtonBox.ButtonRole.ResetRole
        )
        test.clicked.connect(self._test)
        reset.clicked.connect(self._reset)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def apply_to(self, settings: ProviderSettings) -> None:
        settings.list_url = self.list_url.text().strip()
        settings.pinned_index_url = self.pinned_index.text().strip()
        settings.pinned_template_url = self.pinned_template.text().strip()
        settings.token = self.token.text().strip()

    def _reset(self) -> None:
        defaults = ProviderSettings()
        self.list_url.setText(defaults.list_url)
        self.pinned_index.setText(defaults.pinned_index_url)
        self.pinned_template.setText(defaults.pinned_template_url)

    def _test(self) -> None:
        probe = ProviderSettings()
        self.apply_to(probe)
        self.result_label.setText(self.tr("Testing..."))
        task = _Task(self, partial(mod_providers.test_settings, probe))
        task.done.connect(self._on_tested)
        self._tasks.append(task)
        task.start()

    def _on_tested(self, result: Any, error: Any) -> None:
        if error is not None:
            self.result_label.setText(str(error))
            return
        self.result_label.setText(
            "<br>".join(f"<b>{label}:</b> {text}" for label, text in result)
        )


class AddRepoDialog(QDialog):
    """Add your own git repository (or zip link) to the Providers tab."""

    def __init__(self, parent: QWidget | None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.tr("Add repository"))
        self.resize(560, 180)
        layout = QFormLayout(self)
        self.url = QLineEdit()
        self.url.setPlaceholderText("https://gitgud.io/owner/repo.git")
        self.folder = QLineEdit()
        self.folder.setPlaceholderText(self.tr("Folder name in Mods"))
        self.branch = QLineEdit()
        self.branch.setPlaceholderText(self.tr("Default branch"))
        self.url.textChanged.connect(self._suggest_folder)
        layout.addRow(self.tr("Repository or zip link"), self.url)
        layout.addRow(self.tr("Folder"), self.folder)
        layout.addRow(self.tr("Branch"), self.branch)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)
        self._folder_edited = False
        self.folder.textEdited.connect(lambda _: setattr(self, "_folder_edited", True))

    def _suggest_folder(self, url: str) -> None:
        if self._folder_edited:
            return
        tail = url.strip().rstrip("/").split("/")[-1]
        for suffix in (".git", ".zip"):
            tail = tail.removesuffix(suffix)
        self.folder.setText("".join(c for c in tail if c.isalnum() or c in "._-"))

    def _accept(self) -> None:
        url = self.url.text().strip()
        folder = self.folder.text().strip()
        if not url.startswith(("http://", "https://")) or not folder:
            QMessageBox.warning(
                self,
                self.tr("Add repository"),
                self.tr("Enter an http(s) link and a folder name."),
            )
            return
        self.accept()

    def entry(self) -> dict[str, str]:
        url = self.url.text().strip()
        return {
            "url": url,
            "name": self.folder.text().strip(),
            "branch": self.branch.text().strip(),
            "type": "zip" if url.lower().endswith(".zip") else "git",
        }


class ProvidersPanel(QWidget):
    """The Providers tab."""

    def __init__(self, window: Any) -> None:
        super().__init__()
        self.setObjectName("mo2ProvidersPanel")
        self.window_ref = window
        self.settings = ProviderSettings.load(_settings_path())
        self.providers: list[Provider] = []
        self.all_providers: list[Provider] = []
        self.fetched_at = 0.0
        self.info: dict[str, InstalledInfo] = {}
        self.remote: dict[str, str] = {}
        self.pinned_versions: list[str] = []
        self._tasks: list[_Task] = []
        self._loaded = False
        self._busy = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        top = QHBoxLayout()
        self.list_combo = QComboBox()
        self.list_combo.setToolTip(
            self.tr(
                "Latest: newest version of every mod. Pinned: versions that "
                "worked together for one RJW release."
            )
        )
        self.refresh_button = QPushButton(self.tr("Refresh list"))
        self.age_label = QLabel()
        self.sources_button = QPushButton(self.tr("Sources..."))
        top.addWidget(QLabel(self.tr("List:")))
        top.addWidget(self.list_combo, 1)
        top.addWidget(self.refresh_button)
        top.addWidget(self.sources_button)
        layout.addLayout(top)
        layout.addWidget(self.age_label)

        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText(self.tr("Search mods, authors, tags..."))
        self.search.setClearButtonEnabled(True)
        self.filter_combo = QComboBox()
        self.filter_combo.addItems(
            [
                self.tr("All"),
                self.tr("Installed"),
                self.tr("Not installed"),
                self.tr("Updates available"),
            ]
        )
        self.check_button = QPushButton(self.tr("Check for updates"))
        filters.addWidget(self.search, 1)
        filters.addWidget(self.filter_combo)
        filters.addWidget(self.check_button)
        layout.addLayout(filters)

        self.tree = QTreeWidget()
        self.tree.setObjectName("mo2ProvidersTree")
        self.tree.setHeaderLabels(
            [self.tr("Mod"), self.tr("Status"), self.tr("Type"), self.tr("Authors")]
        )
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(True)
        self.tree.setColumnWidth(0, 260)
        self.tree.setColumnWidth(1, 170)
        self.tree.setColumnWidth(2, 50)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        layout.addWidget(self.tree, 1)

        self.details = QLabel()
        self.details.setWordWrap(True)
        self.details.setOpenExternalLinks(True)
        self.details.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextBrowserInteraction
        )
        self.details.setMinimumHeight(54)
        self.details.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.addWidget(self.details)

        bottom = QHBoxLayout()
        self.add_button = QPushButton(self.tr("Add repo..."))
        self.install_button = QPushButton()
        bottom.addWidget(self.add_button)
        bottom.addStretch(1)
        bottom.addWidget(self.install_button)
        layout.addLayout(bottom)

        self.refresh_button.clicked.connect(self.refresh_list)
        self.sources_button.clicked.connect(self._edit_sources)
        self.list_combo.activated.connect(self._on_list_chosen)
        self.search.textChanged.connect(self._apply_filter)
        self.filter_combo.currentIndexChanged.connect(self._apply_filter)
        self.check_button.clicked.connect(self.check_updates)
        self.tree.itemChanged.connect(self._update_install_button)
        self.tree.currentItemChanged.connect(self._show_details)
        self.tree.customContextMenuRequested.connect(self._context_menu)
        self.add_button.clicked.connect(self._add_repo)
        self.install_button.clicked.connect(self.install_ticked)
        metadata_controller = window.main_content_panel.metadata_controller
        metadata_controller.metadata_refreshed.connect(self._on_metadata_changed)
        self._rebuild_list_combo()
        self._update_install_button()

    # ------------------------------------------------------------ paths

    def _mods_dir(self) -> Path:
        settings = self.window_ref.main_content_panel.settings
        return Path(settings.instances[settings.current_instance].local_folder)

    def _metadata_controller(self) -> Any:
        return self.window_ref.main_content_panel.metadata_controller

    # ------------------------------------------------------------ lists

    def showEvent(self, event: Any) -> None:
        super().showEvent(event)
        if not self._loaded:
            self._loaded = True
            self._load_selected(fetch_if_missing=True)
            self._fetch_pinned_versions()

    def _rebuild_list_combo(self) -> None:
        self.list_combo.blockSignals(True)
        self.list_combo.clear()
        self.list_combo.addItem(self.tr("Latest"), mod_providers.LATEST)
        for version in self.pinned_versions:
            self.list_combo.addItem(
                self.tr("Pinned: {version}").format(version=version), version
            )
        if (
            self.settings.selected != mod_providers.LATEST
            and self.settings.selected not in self.pinned_versions
        ):
            self.list_combo.addItem(
                self.tr("Pinned: {version}").format(version=self.settings.selected),
                self.settings.selected,
            )
        index = self.list_combo.findData(self.settings.selected)
        self.list_combo.setCurrentIndex(max(0, index))
        self.list_combo.blockSignals(False)

    def _fetch_pinned_versions(self) -> None:
        self._run(
            partial(mod_providers.fetch_pinned_versions, self.settings),
            self._on_pinned_versions,
        )

    def _on_pinned_versions(self, result: Any, error: Any) -> None:
        if error is None and result:
            self.pinned_versions = list(result)
            self._rebuild_list_combo()

    def _on_list_chosen(self, index: int) -> None:
        self.settings.selected = str(self.list_combo.itemData(index))
        self.settings.save(_settings_path())
        self._load_selected(fetch_if_missing=True)

    def _load_selected(self, fetch_if_missing: bool) -> None:
        url = mod_providers.list_url_for(self.settings, self.settings.selected)
        cached = mod_providers.load_cached(_cache_dir(), url)
        if cached is not None:
            self.providers, self.fetched_at = cached
            self._redetect()
            if mod_providers.is_stale(self.fetched_at):
                self.refresh_list()
        else:
            self.providers, self.fetched_at = [], 0.0
            self._redetect()
            if fetch_if_missing:
                self.refresh_list()

    def refresh_list(self) -> None:
        if self._busy:
            return
        self._set_busy(True, self.tr("Downloading provider list..."))
        self._run(
            partial(
                mod_providers.fetch_providers,
                self.settings,
                self.settings.selected,
                _cache_dir(),
            ),
            self._on_list_fetched,
        )

    def _on_list_fetched(self, result: Any, error: Any) -> None:
        self._set_busy(False)
        if error is not None:
            self.age_label.setText(
                self.tr("Could not download the list: {error}").format(error=error)
            )
            self.age_label.setStyleSheet("color: #e57373;")
            return
        self.providers, self.fetched_at = result
        self._redetect()

    def _edit_sources(self) -> None:
        dialog = SourcesDialog(self, self.settings)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        dialog.apply_to(self.settings)
        self.settings.save(_settings_path())
        self._fetch_pinned_versions()
        self._load_selected(fetch_if_missing=True)

    def _add_repo(self) -> None:
        dialog = AddRepoDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        entry = dialog.entry()
        self.settings.custom = [
            e for e in self.settings.custom if e.get("name") != entry["name"]
        ] + [entry]
        self.settings.save(_settings_path())
        self._redetect()

    # ------------------------------------------------------------ detection

    def _all_providers(self) -> list[Provider]:
        result = [*self.settings.custom_providers(), *self.providers]
        known = {p.name.lower() for p in result}
        for mod in installed_mods(self._metadata_controller()):
            if mod.managed_by_steam or mod.path.name.lower() in known:
                continue
            info = mod_providers.pygit_info(mod.path)
            if info is None or not info[1]:
                continue
            known.add(mod.path.name.lower())
            result.append(
                Provider(
                    category=OTHER_GIT_CATEGORY,
                    key=f"other:{mod.path.name}",
                    type="git",
                    name=mod.path.name,
                    url=info[1],
                    mod_id=mod.package_id.lower(),
                )
            )
        return result

    def _key(self, provider: Provider) -> str:
        return f"{provider.category}/{provider.key}"

    def _on_metadata_changed(self, *_: Any) -> None:
        if self._loaded:
            self._redetect()

    def _redetect(self) -> None:
        mods_dir = self._mods_dir()
        installed = installed_mods(self._metadata_controller())
        self.all_providers = self._all_providers()
        self.info = {
            self._key(p): mod_providers.detect(
                p, mods_dir, installed, mod_providers.pygit_info
            )
            for p in self.all_providers
        }
        self._populate()
        self._update_age_label()

    def _update_age_label(self) -> None:
        if not self.fetched_at:
            self.age_label.setText(self.tr("No provider list downloaded yet."))
            self.age_label.setStyleSheet("")
            return
        hours = (time.time() - self.fetched_at) / 3600
        text = self.tr("{count} mods. List downloaded {age} ago.").format(
            count=len(self.providers),
            age=self.tr("{n} min").format(n=int(hours * 60))
            if hours < 1
            else self.tr("{n} h").format(n=int(hours)),
        )
        if mod_providers.is_stale(self.fetched_at):
            text += " " + self.tr("It may be outdated; press Refresh list.")
            self.age_label.setStyleSheet("color: #e0a050;")
        else:
            self.age_label.setStyleSheet("")
        self.age_label.setText(text)

    def status_text(self, provider: Provider) -> tuple[str, bool]:
        """(status text, can be ticked)."""
        info = self.info.get(self._key(provider), InstalledInfo("missing"))
        key = self._key(provider)
        if info.state == "steam":
            return self.tr("Workshop copy"), False
        if info.state == "missing":
            if provider.disabled:
                return self.tr("Disabled by list curators"), False
            return self.tr("Not installed"), True
        if info.state == "git" and info.remote_matches:
            remote = self.remote.get(key)
            if remote is None:
                return self.tr("Installed (git)"), True
            if remote and remote != info.head:
                return self.tr("Update available"), True
            return self.tr("Up to date"), True
        folder = info.path.name if info.path else ""
        if info.state == "git":
            return self.tr("Installed from another repo ({folder})").format(
                folder=folder
            ), True
        return self.tr("Installed as {folder}").format(folder=folder), True

    # ------------------------------------------------------------ tree

    def _populate(self) -> None:
        ticked = {
            str(item.data(0, KEY_ROLE))
            for item in self._iter_rows()
            if item.checkState(0) == Qt.CheckState.Checked
        }
        self.tree.blockSignals(True)
        self.tree.clear()
        categories: dict[str, QTreeWidgetItem] = {}
        bold = QFont()
        bold.setBold(True)
        for provider in self.all_providers:
            category = categories.get(provider.category)
            if category is None:
                if provider.category == mod_providers.CUSTOM_CATEGORY:
                    title = self.tr("My repos")
                elif provider.category == OTHER_GIT_CATEGORY:
                    title = self.tr("Other git mods")
                else:
                    title = _category_title(provider.category)
                category = QTreeWidgetItem([title])
                category.setFont(0, bold)
                category.setFlags(Qt.ItemFlag.ItemIsEnabled)
                categories[provider.category] = category
                self.tree.addTopLevelItem(category)
            status, tickable = self.status_text(provider)
            key = self._key(provider)
            item = QTreeWidgetItem(
                [
                    provider.title,
                    status,
                    provider.type,
                    ", ".join(provider.authors),
                ]
            )
            item.setData(0, KEY_ROLE, key)
            flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            if tickable:
                flags |= Qt.ItemFlag.ItemIsUserCheckable
                item.setCheckState(
                    0,
                    Qt.CheckState.Checked if key in ticked else Qt.CheckState.Unchecked,
                )
            item.setFlags(flags)
            if status == self.tr("Update available"):
                item.setForeground(1, Qt.GlobalColor.green)
            if provider.disabled:
                item.setForeground(0, Qt.GlobalColor.gray)
            item.setToolTip(0, provider.description or provider.url)
            category.addChild(item)
        for category in categories.values():
            category.setExpanded(True)
            category.setFirstColumnSpanned(True)
        self.tree.blockSignals(False)
        self._apply_filter()
        self._update_install_button()

    def _iter_rows(self) -> list[QTreeWidgetItem]:
        rows: list[QTreeWidgetItem] = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if top is None:
                continue
            rows.extend(
                child for j in range(top.childCount()) if (child := top.child(j))
            )
        return rows

    def _provider_for(self, item: QTreeWidgetItem | None) -> Provider | None:
        if item is None:
            return None
        key = item.data(0, KEY_ROLE)
        return next((p for p in self.all_providers if self._key(p) == key), None)

    def _apply_filter(self, *_: Any) -> None:
        needle = self.search.text().strip().lower()
        mode = FILTERS[max(0, self.filter_combo.currentIndex())]
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if top is None:
                continue
            visible_children = 0
            for j in range(top.childCount()):
                child = top.child(j)
                provider = self._provider_for(child)
                if child is None or provider is None:
                    continue
                state = self.info.get(self._key(provider), InstalledInfo("missing"))
                text = " ".join(
                    [
                        provider.title,
                        provider.name,
                        provider.description,
                        *provider.authors,
                        *provider.tags,
                    ]
                ).lower()
                show = not needle or needle in text
                if mode == "installed":
                    show = show and state.state != "missing"
                elif mode == "missing":
                    show = show and state.state == "missing"
                elif mode == "updates":
                    show = show and child.text(1) == self.tr("Update available")
                child.setHidden(not show)
                visible_children += int(show)
            top.setHidden(visible_children == 0)

    def _ticked(self) -> list[Provider]:
        result: list[Provider] = []
        for item in self._iter_rows():
            if item.checkState(0) == Qt.CheckState.Checked:
                provider = self._provider_for(item)
                if provider is not None:
                    result.append(provider)
        return result

    def _update_install_button(self, *_: Any) -> None:
        count = len(self._ticked())
        self.install_button.setText(
            self.tr("Install / update ticked ({n})").format(n=count)
        )
        self.install_button.setEnabled(count > 0 and not self._busy)

    def _show_details(self, current: QTreeWidgetItem | None, *_: Any) -> None:
        provider = self._provider_for(current)
        if provider is None:
            self.details.setText("")
            return
        info = self.info.get(self._key(provider), InstalledInfo("missing"))
        parts = [f"<b>{provider.title}</b>"]
        if provider.description:
            parts.append(provider.description)
        link = provider.info_url or provider.url
        parts.append(f'<a href="{link}">{link}</a>')
        if info.path is not None:
            parts.append(self.tr("Folder: {path}").format(path=info.path))
        if provider.depends:
            parts.append(
                self.tr("Needs: {mods}").format(mods=", ".join(provider.depends))
            )
        self.details.setText("<br>".join(parts))

    def _context_menu(self, pos: Any) -> None:
        item = self.tree.itemAt(pos)
        provider = self._provider_for(item)
        if provider is None:
            return
        info = self.info.get(self._key(provider), InstalledInfo("missing"))
        menu = QMenu(self)
        link = provider.info_url or provider.url
        menu.addAction(
            self.tr("Open web page"),
            lambda: QDesktopServices.openUrl(QUrl(link)),
        )
        if info.path is not None:
            path = info.path
            menu.addAction(
                self.tr("Open folder"),
                lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))),
            )
        if provider.custom:
            menu.addAction(
                self.tr("Remove from my repos"),
                lambda: self._remove_custom(provider.name),
            )
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _remove_custom(self, name: str) -> None:
        self.settings.custom = [
            e for e in self.settings.custom if e.get("name") != name
        ]
        self.settings.save(_settings_path())
        self._redetect()

    # ------------------------------------------------------------ updates

    def check_updates(self) -> None:
        targets = [
            (self._key(p), p, info.path)
            for p in self.all_providers
            if (info := self.info.get(self._key(p))) is not None
            and info.state == "git"
            and info.remote_matches
            and info.path is not None
        ]
        if not targets or self._busy:
            return
        self._set_busy(True, self.tr("Checking {n} git mods...").format(n=len(targets)))

        def work() -> dict[str, str]:
            found: dict[str, str] = {}
            for key, provider, path in targets:
                try:
                    found[key] = mod_providers.remote_commit(path, provider)
                except Exception as e:
                    logger.warning(f"Update check failed for {provider.name}: {e}")
                    found[key] = ""
            return found

        self._run(work, self._on_checked)

    def _on_checked(self, result: Any, error: Any) -> None:
        self._set_busy(False)
        if error is None:
            self.remote.update(result)
        self._populate()
        updates = sum(
            1
            for item in self._iter_rows()
            if item.text(1) == self.tr("Update available")
        )
        self._update_age_label()
        self.age_label.setText(
            self.age_label.text()
            + " "
            + self.tr("{n} update(s) available.").format(n=updates)
        )

    # ------------------------------------------------------------ installing

    def install_ticked(self) -> None:
        chosen = self._ticked()
        if not chosen or self._busy:
            return
        installed_ids = {
            m.package_id.lower() for m in installed_mods(self._metadata_controller())
        }
        extra = mod_providers.missing_dependencies(
            chosen, self.all_providers, installed_ids
        )
        if extra:
            answer = QMessageBox.question(
                self,
                self.tr("Dependencies"),
                self.tr(
                    "These mods are needed too and are not installed:\n\n{mods}"
                    "\n\nInstall them as well?"
                ).format(mods="\n".join(p.title for p in extra)),
                QMessageBox.StandardButton.Yes
                | QMessageBox.StandardButton.No
                | QMessageBox.StandardButton.Cancel,
            )
            if answer == QMessageBox.StandardButton.Cancel:
                return
            if answer == QMessageBox.StandardButton.Yes:
                chosen = [*chosen, *extra]
        lines = []
        for provider in chosen:
            info = self.info.get(self._key(provider), InstalledInfo("missing"))
            if info.state == "missing":
                verb = self.tr("Install")
            elif info.state == "git" and info.remote_matches:
                verb = self.tr("Update")
            else:
                verb = self.tr("Replace (old folder backed up)")
            lines.append(f"{verb}: {provider.title}")
        if (
            QMessageBox.question(
                self,
                self.tr("Install / update"),
                "\n".join(lines),
                QMessageBox.StandardButton.Ok | QMessageBox.StandardButton.Cancel,
            )
            != QMessageBox.StandardButton.Ok
        ):
            return
        mods_dir = self._mods_dir()
        jobs = [
            (p, self.info.get(self._key(p), InstalledInfo("missing"))) for p in chosen
        ]
        token = self.settings.token

        def work() -> list[tuple[Provider, Any]]:
            results: list[tuple[Provider, Any]] = []
            for provider, info in jobs:
                try:
                    results.append(
                        (
                            provider,
                            mod_providers.install_or_update(
                                provider, info, mods_dir, token
                            ),
                        )
                    )
                except Exception as e:
                    logger.exception(f"Provider install failed: {provider.name}")
                    results.append((provider, e))
            return results

        content = self.window_ref.main_content_panel
        results = content.do_threaded_loading_animation(
            gif_path=str(AppInfo().theme_data_folder / "default-icons" / "rimsort.gif"),
            target=work,
            text=self.tr("Installing {n} mod(s)...").format(n=len(jobs)),
        )
        if results is None:
            return
        self._after_install(mods_dir, results)

    def _after_install(
        self, mods_dir: Path, results: list[tuple[Provider, Any]]
    ) -> None:
        updated: list[Path] = []
        created: list[Path] = []
        failed: list[str] = []
        for provider, outcome in results:
            if isinstance(outcome, Exception):
                failed.append(f"{provider.title}: {outcome}")
                continue
            (created if outcome.created else updated).append(outcome.path)
            self.remote.pop(self._key(provider), None)
        finish_installs(self.window_ref, mods_dir, updated, created)
        self._redetect()
        if failed:
            QMessageBox.warning(
                self,
                self.tr("Some mods failed"),
                "\n".join(failed),
            )

    # ------------------------------------------------------------ helpers

    def _set_busy(self, busy: bool, text: str = "") -> None:
        self._busy = busy
        for button in (self.refresh_button, self.check_button, self.sources_button):
            button.setEnabled(not busy)
        if busy and text:
            self.age_label.setText(text)
            self.age_label.setStyleSheet("")
        self._update_install_button()

    def _run(self, fn: Callable[[], Any], on_done: Callable[[Any, Any], None]) -> None:
        task = _Task(self, fn)
        task.done.connect(on_done)
        task.done.connect(lambda *_: self._tasks.remove(task))
        self._tasks.append(task)
        task.start()
