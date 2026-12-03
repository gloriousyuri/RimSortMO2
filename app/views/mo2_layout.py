"""
Mod Organizer 2 style arrangement of the main window.

Nothing is rebuilt here: the existing widgets (with all their signals) are
moved into a new arrangement.

- The tool tabs (Main Content, ACF Log Reader, ...) sit in the menu bar row.
- A toolbar holds Refresh, Clear, Restore, the two database checks, the
  instance switcher, the game version and a large Run button.
- The left side is the mod library, the right side a tab widget with the
  load order (Active list, with Sort and Save) and the mod info panel.
"""

import json
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger
from PySide6.QtCore import QByteArray, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QStandardItemModel
from PySide6.QtWidgets import (
    QAbstractButton,
    QHBoxLayout,
    QHeaderView,
    QMenu,
    QSplitter,
    QTabBar,
    QTabWidget,
    QToolButton,
)

from app.utils.app_info import AppInfo
from app.utils.event_bus import EventBus
from app.views.loading_overlay import LoadingOverlay
from app.views.mo2_icons import line_icon

if TYPE_CHECKING:
    from app.models.settings import Settings
    from app.views.main_window import MainWindow

LAYOUT_STATE_FILE = "mo2_layout.json"
TOOLBAR_BUTTON_SIZE = 32


def load_layout_state() -> dict[str, str]:
    """Read remembered splitter and column sizes."""
    path = Path(AppInfo().app_storage_folder) / LAYOUT_STATE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return (
            {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
        )
    except FileNotFoundError:
        return {}
    except Exception as e:
        logger.warning(f"Could not read {path}: {e}")
        return {}


def save_layout_value(key: str, value: QByteArray) -> None:
    """Remember one splitter or header state (base64)."""
    path = Path(AppInfo().app_storage_folder) / LAYOUT_STATE_FILE
    state = load_layout_state()
    state[key] = bytes(value.toBase64().data()).decode("ascii")
    try:
        path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    except Exception as e:
        logger.warning(f"Could not save {path}: {e}")


def switch_to_mo2_theme_once(settings: Settings) -> None:
    """
    Turn on the MO2 Dark theme the first time this build runs.

    Settings are shared with regular RimSort, so an existing install would
    otherwise keep its old theme. After this first switch the user's own
    theme choice is left alone.
    """
    marker = Path(AppInfo().app_storage_folder) / "mo2_theme_applied"
    if marker.exists():
        return
    settings.theme_name = "MO2Dark"
    settings.enable_themes = True
    try:
        settings.save()
        marker.write_text("1", encoding="utf-8")
    except Exception as e:
        logger.warning(f"Could not switch to the MO2 Dark theme: {e}")


def restore_layout_value(key: str) -> QByteArray | None:
    value = load_layout_state().get(key)
    if not value:
        return None
    return QByteArray.fromBase64(value.encode("ascii"))


class ColumnHeader(QHeaderView):
    """
    A draggable column header for widgets that are not table views.

    Section sizes are remembered between launches under ``state_key``.
    """

    def __init__(
        self,
        labels: list[str],
        stretch_column: int,
        fixed: dict[int, int],
        default_sizes: dict[int, int],
        state_key: str,
    ) -> None:
        super().__init__(Qt.Orientation.Horizontal)
        self.setObjectName("mo2ColumnHeader")
        self._header_model = QStandardItemModel(0, len(labels), self)
        self._header_model.setHorizontalHeaderLabels(labels)
        self.setModel(self._header_model)
        self.setStretchLastSection(False)
        self.setSectionsClickable(False)
        self.setHighlightSections(False)
        self.setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.setMinimumSectionSize(18)
        for column in range(len(labels)):
            if column == stretch_column:
                mode = QHeaderView.ResizeMode.Stretch
            elif column in fixed:
                mode = QHeaderView.ResizeMode.Fixed
            else:
                mode = QHeaderView.ResizeMode.Interactive
            self.setSectionResizeMode(column, mode)
        for column, size in {**default_sizes, **fixed}.items():
            self.resizeSection(column, size)
        state = restore_layout_value(state_key)
        if state is not None:
            self.restoreState(state)
            for column, size in fixed.items():
                self.resizeSection(column, size)
        self.setFixedHeight(self.sizeHint().height())
        self.sectionResized.connect(
            lambda *_: save_layout_value(state_key, self.saveState())
        )


def _icon(name: str) -> QIcon:
    return QIcon(str(Path(AppInfo().theme_data_folder) / "default-icons" / name))


def _toolbar_button(button: QAbstractButton, icon: str, tooltip: str) -> None:
    """Restyle an existing button as a square, icon-only toolbar button."""
    button.setIcon(line_icon(icon))
    button.setIconSize(QSize(20, 20))
    button.setText("")
    button.setToolTip(tooltip)
    button.setFixedSize(TOOLBAR_BUTTON_SIZE, TOOLBAR_BUTTON_SIZE)
    button.setObjectName("mo2ToolbarButton")
    button.setProperty("mo2Toolbar", True)


class InstanceButton(QToolButton):
    """Drop-down that shows the Instances menu and the current instance."""

    def __init__(self, menu: QMenu) -> None:
        super().__init__()
        self.setObjectName("mo2InstanceButton")
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.setMenu(menu)
        self._menu = menu
        menu.menuAction().changed.connect(self._sync)
        self._sync()

    def _sync(self) -> None:
        # The menu title is "Current: <name>"; show just the name
        title = self._menu.title()
        name = title.split(":", 1)[1].strip() if ":" in title else title
        self.setText(name.strip('"') or self.tr("Instance"))


def apply_mo2_layout(window: MainWindow) -> None:
    """Rearrange an already built MainWindow into the MO2 style layout."""
    content = window.main_content_panel
    mods_panel = content.mods_panel

    # 1. Tool tabs move up into the menu bar row
    tabs = window.tab_widget
    tabs.tabBar().hide()
    tabs.setDocumentMode(True)
    view_tabs = QTabBar()
    view_tabs.setObjectName("mo2ViewTabs")
    view_tabs.setDrawBase(False)
    view_tabs.setExpanding(False)
    for i in range(tabs.count()):
        text = tabs.tabText(i)
        if tabs.widget(i) is window.main_content_tab:
            text = window.tr("Mods")
        view_tabs.addTab(text)
    view_tabs.currentChanged.connect(tabs.setCurrentIndex)
    tabs.currentChanged.connect(view_tabs.setCurrentIndex)
    window.menuBar().setCornerWidget(view_tabs, Qt.Corner.TopRightCorner)
    window.mo2_view_tabs = view_tabs  # type: ignore[attr-defined]

    # 2. Toolbar
    toolbar = QHBoxLayout()
    toolbar.setSpacing(4)
    _toolbar_button(window.refresh_button, "refresh", window.tr("Refresh"))
    _toolbar_button(window.clear_button, "clear", window.tr("Clear active mods"))
    _toolbar_button(window.restore_button, "restore", window.tr("Restore last list"))
    _toolbar_button(
        mods_panel.use_this_instead_button,
        "swap",
        window.tr('Check the "Use This Instead" database'),
    )
    _toolbar_button(
        mods_panel.check_dependencies_button,
        "dependencies",
        window.tr("Check dependencies"),
    )
    # Groups, MO2 style: refresh | list actions | checks
    groups = (
        (window.refresh_button,),
        (window.clear_button, window.restore_button),
        (mods_panel.use_this_instead_button, mods_panel.check_dependencies_button),
    )
    for index, group in enumerate(groups):
        if index:
            toolbar.addSpacing(10)
        for button in group:
            toolbar.addWidget(button)
    toolbar.addSpacing(16)
    instance_button = InstanceButton(window.menu_bar.instances_submenu)
    instance_button.setToolTip(window.tr("Switch instance"))
    instance_button.setFixedHeight(TOOLBAR_BUTTON_SIZE)
    toolbar.addWidget(instance_button)
    window.mo2_instance_button = instance_button  # type: ignore[attr-defined]
    toolbar.addStretch(1)
    toolbar.addWidget(window.game_version_label)
    toolbar.addSpacing(8)
    run = window.run_button
    run.setIcon(_icon("rimworld.png"))
    run.setIconSize(QSize(30, 30))
    run.setText("")
    run.setToolTip(window.tr("Run RimWorld"))
    run.setObjectName("mo2RunButton")
    run.setMinimumWidth(64)
    run.setMinimumHeight(38)
    toolbar.addWidget(run)
    window.main_content_layout.insertLayout(0, toolbar)

    # 3. Sort and Save go in front of the load order search row
    for button, icon in (
        (window.save_button, "save"),
        (window.sort_button, "sort"),
    ):
        button.setIcon(line_icon(icon))
        button.setIconSize(QSize(16, 16))
        button.setMinimumWidth(0)
        mods_panel.active_mods_search_layout.insertWidget(0, button)

    # Save button shows whether the load order is saved
    window.save_button.setProperty("saveState", "clean")
    save_reset = QTimer(window.save_button)
    save_reset.setSingleShot(True)
    save_reset.setInterval(2500)

    def set_save_state(state: str) -> None:
        button = window.save_button
        if state == "clean" and button.property("saveState") == "saved":
            return  # let "Saved" show for its moment
        texts = {
            "clean": window.tr("Save"),
            "unsaved": window.tr("Save \u2022"),
            "saving": window.tr("Saving..."),
            "saved": window.tr("Saved \u2713"),
        }
        tooltips = {
            "clean": window.tr("The load order is saved"),
            "unsaved": window.tr("The load order has unsaved changes"),
            "saving": window.tr("Saving the load order..."),
            "saved": window.tr("Saved"),
        }
        button.setText(texts.get(state, window.tr("Save")))
        button.setToolTip(tooltips.get(state, ""))
        button.setProperty("saveState", state)
        button.style().unpolish(button)
        button.style().polish(button)
        if state == "saving":
            button.repaint()
        if state == "saved":
            save_reset.start()

    def _after_saved() -> None:
        if window.save_button.property("saveState") == "saved":
            window.save_button.setProperty("saveState", "clean")
            set_save_state("clean")
            EventBus().do_save_button_animation_start.emit()

    save_reset.timeout.connect(_after_saved)
    content.set_save_state = set_save_state  # type: ignore[attr-defined]

    # 4. Library on the left, Load order / Mod info tabs on the right
    right_tabs = QTabWidget()
    right_tabs.setObjectName("mo2RightTabs")
    right_tabs.setDocumentMode(True)
    right_tabs.addTab(mods_panel.active_container, window.tr("Load order"))
    right_tabs.addTab(content.mod_info_container, window.tr("Mod info"))
    window.mo2_right_tabs = right_tabs  # type: ignore[attr-defined]

    splitter: QSplitter = content.main_splitter
    content.mods_panel_container.hide()
    splitter.addWidget(mods_panel.left_stack)
    splitter.addWidget(right_tabs)
    # The bottom button row of the mods panel is empty now
    for i in range(mods_panel.button_panel.count()):
        item = mods_panel.button_panel.itemAt(i)
        widget = item.widget() if item is not None else None
        if widget is not None:
            widget.hide()
    splitter.setHandleWidth(4)
    splitter.setStretchFactor(splitter.indexOf(mods_panel.left_stack), 3)
    splitter.setStretchFactor(splitter.indexOf(right_tabs), 2)
    _restore_splitter(splitter)

    # 5. Loading animations show over both panes (Mod info is usually hidden)
    content.loading_overlay = LoadingOverlay(content.main_layout_frame)


def _restore_splitter(splitter: QSplitter) -> None:
    """Remember the library / load order split between launches."""
    state = restore_layout_value("main_splitter")
    if state is not None:
        splitter.restoreState(state)
    splitter.splitterMoved.connect(
        lambda *_: save_layout_value("main_splitter", splitter.saveState())
    )
