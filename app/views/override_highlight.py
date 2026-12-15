"""
MO2 style override highlighting.

Select a mod (in the library or the load order) and the other active mods
it shares textures or sounds with light up: green when the selected mod wins
(it loads later and overrides them), red when it loses. Small marks on the
scrollbars show where those mods are in long lists.

Asset lists are scanned on a worker thread and cached on disk, so the first
scan of a big mod list takes a while and later launches are quick.
"""

import json
import os
import threading
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from loguru import logger
from PySide6.QtCore import (
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QHelpEvent,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListWidget,
    QScrollBar,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionSlider,
    QStyleOptionViewItem,
    QToolTip,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from app.models.divider import is_divider_uuid
from app.models.metadata.metadata_structure import AboutXmlMod
from app.services.override_scanner import (
    OverrideInfo,
    compute_overrides,
    list_assets,
    load_folders,
)
from app.utils.app_info import AppInfo
from app.utils.event_bus import EventBus

WIN_COLOR = QColor(60, 170, 80, 110)
LOSE_COLOR = QColor(200, 60, 60, 120)
CACHE_FILE = "override_cache.json"
CACHE_VERSION = 1

ColorLookup = Callable[[str], QColor | None]
UuidLookup = Callable[[QModelIndex | QPersistentModelIndex], str | None]


class TintDelegate(QStyledItemDelegate):
    """Paints a tint behind rows of mods that conflict with the focused mod."""

    def __init__(
        self,
        parent: QObject,
        uuid_for: UuidLookup,
        color_for: ColorLookup,
        tooltip_for: Callable[[str], str] | None = None,
    ) -> None:
        super().__init__(parent)
        self._uuid_for = uuid_for
        self._color_for = color_for
        self._tooltip_for = tooltip_for

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> None:
        uuid = self._uuid_for(index)
        color = self._color_for(uuid) if uuid else None
        if color is not None:
            painter.fillRect(option.rect, color)
        super().paint(painter, option, index)

    def helpEvent(
        self,
        event: QHelpEvent,
        view: QAbstractItemView,
        option: QStyleOptionViewItem,
        index: QModelIndex | QPersistentModelIndex,
    ) -> bool:
        if self._tooltip_for is not None and event.type() == QEvent.Type.ToolTip:
            uuid = self._uuid_for(index)
            text = self._tooltip_for(uuid) if uuid else ""
            if text and index.column() == 0:
                QToolTip.showText(event.globalPos(), text, view)
                return True
        return super().helpEvent(event, view, option, index)


class ScrollMarkers(QWidget):
    """Coloured ticks drawn over a scrollbar's groove."""

    def __init__(self, scrollbar: QScrollBar) -> None:
        super().__init__(scrollbar)
        self._scrollbar = scrollbar
        self.markers: list[tuple[float, QColor]] = []
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        scrollbar.installEventFilter(self)
        self.setGeometry(scrollbar.rect())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._scrollbar and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            self.setGeometry(self._scrollbar.rect())
            self.raise_()
        return False

    def set_markers(self, markers: list[tuple[float, QColor]]) -> None:
        self.markers = markers
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        if not self.markers:
            return
        option = QStyleOptionSlider()
        self._scrollbar.initStyleOption(option)
        groove = self.style().subControlRect(
            QStyle.ComplexControl.CC_ScrollBar,
            option,
            QStyle.SubControl.SC_ScrollBarGroove,
            self._scrollbar,
        )
        if groove.height() <= 0:
            groove = self.rect()
        painter = QPainter(self)
        for fraction, color in self.markers:
            y = groove.top() + int(fraction * max(1, groove.height() - 3))
            solid = QColor(color)
            solid.setAlpha(255)
            painter.fillRect(groove.left() + 1, y, max(2, groove.width() - 2), 3, solid)
        painter.end()


def _folder_signature(folder: Path) -> list[int]:
    """Cheap change check for one load folder and its asset folders."""
    parts: list[int] = []
    try:
        parts.append(os.stat(folder).st_mtime_ns)
        for entry in os.scandir(folder):
            if entry.is_dir() and entry.name.lower() in ("textures", "sounds"):
                parts.append(entry.stat().st_mtime_ns)
    except OSError:
        parts.append(0)
    return parts


class OverrideHighlighter(QObject):
    """Connects the scanner to the library tree and the load order list."""

    _scan_finished = Signal(int, object, object)
    # Focus or scan results changed (for the Conflicts tab)
    changed = Signal()

    def __init__(
        self,
        library_tree: QTreeWidget,
        tree_uuid_role: int,
        active_list: QListWidget,
        metadata_controller: Any,
    ) -> None:
        super().__init__(active_list)
        self.tree = library_tree
        self.tree_uuid_role = tree_uuid_role
        self.active_list = active_list
        self.metadata_controller = metadata_controller
        self.focus: str | None = None
        self.overrides: dict[str, OverrideInfo] = {}
        self._colors: dict[str, QColor] = {}
        self._signatures: dict[str, list[Any]] = {}
        self._generation = 0
        self._cache_loaded = False
        # Folders whose cached asset list was confirmed this session; they are
        # not re-checked on every tick (only after a refresh or a rescan)
        self._confirmed_folders: set[str] = set()
        self.mod_assets: dict[str, frozenset[str]] = {}
        self.game_version: tuple[int, int] | None = None
        self.active_ids: set[str] = set()
        EventBus().refresh_started.connect(self._confirmed_folders.clear)
        updated = getattr(metadata_controller, "mod_metadata_updated_signal", None)
        if updated is not None and hasattr(updated, "connect"):
            updated.connect(self._on_mod_files_changed)

        self.tree.setItemDelegate(
            TintDelegate(self.tree, self._tree_uuid, self._color, self._tooltip)
        )
        self.active_list.setItemDelegate(
            TintDelegate(self.active_list, self._list_uuid, self._color)
        )
        self.tree_markers = ScrollMarkers(self.tree.verticalScrollBar())
        self.list_markers = ScrollMarkers(self.active_list.verticalScrollBar())

        self._scan_timer = QTimer(self)
        self._scan_timer.setSingleShot(True)
        self._scan_timer.setInterval(1500)
        self._scan_timer.timeout.connect(self.start_scan)
        self._scan_finished.connect(self._on_scan_finished)
        self.active_list.list_update_signal.connect(  # type: ignore[attr-defined]
            lambda *_: self._scan_timer.start()
        )
        self.tree.currentItemChanged.connect(self._on_tree_current)
        self.active_list.currentItemChanged.connect(self._on_list_current)
        for view in (self.tree, self.active_list):
            view.installEventFilter(self)
            view.viewport().installEventFilter(self)
        self.tree.itemExpanded.connect(lambda *_: self._update_markers())
        self.tree.itemCollapsed.connect(lambda *_: self._update_markers())

    # ------------------------------------------------------------------
    # Lookups used by the delegates
    # ------------------------------------------------------------------

    def _tree_uuid(self, index: QModelIndex | QPersistentModelIndex) -> str | None:
        value = index.sibling(index.row(), 0).data(self.tree_uuid_role)
        return value if isinstance(value, str) else None

    @staticmethod
    def _list_uuid(index: QModelIndex | QPersistentModelIndex) -> str | None:
        data = index.data(Qt.ItemDataRole.UserRole)
        path = getattr(data, "path", None)
        return path if isinstance(path, str) else None

    def _color(self, uuid: str | None) -> QColor | None:
        return self._colors.get(uuid) if uuid else None

    def _name(self, uuid: str) -> str:
        mod = self.metadata_controller.get_mod(uuid)
        return str(getattr(mod, "name", None) or Path(uuid).name)

    def _tooltip(self, uuid: str | None) -> str:
        if not uuid or not self.focus or self.focus not in self.overrides:
            return ""
        info = self.overrides[self.focus]
        focus_name = self._name(self.focus)
        if uuid == self.focus:
            return self.tr(
                "{name}: overrides {wins} mod(s), overridden by {loses} mod(s)"
            ).format(name=focus_name, wins=len(info.wins), loses=len(info.loses))
        examples = "\n".join(info.examples.get(uuid, []))
        if uuid in info.wins:
            return self.tr(
                "{focus} overrides {count} file(s) of this mod, e.g.\n{examples}"
            ).format(focus=focus_name, count=info.wins[uuid], examples=examples)
        if uuid in info.loses:
            return self.tr(
                "This mod overrides {count} file(s) of {focus}, e.g.\n{examples}"
            ).format(focus=focus_name, count=info.loses[uuid], examples=examples)
        return ""

    # ------------------------------------------------------------------
    # Focus
    # ------------------------------------------------------------------

    def _on_tree_current(
        self, current: QTreeWidgetItem | None, previous: QTreeWidgetItem | None
    ) -> None:
        if current is not None:
            value = current.data(0, self.tree_uuid_role)
            if isinstance(value, str):
                self.set_focus(value)

    def _on_list_current(self, current: Any, previous: Any) -> None:
        if current is None:
            return
        data = current.data(Qt.ItemDataRole.UserRole)
        path = getattr(data, "path", None)
        if isinstance(path, str) and not is_divider_uuid(path):
            self.set_focus(path)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """Esc, or a click on empty space, clears the selection and highlights."""
        if event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            if event.key() == Qt.Key.Key_Escape and watched in (
                self.tree,
                self.active_list,
            ):
                self.clear_focus()
                return True
        elif (
            event.type() == QEvent.Type.MouseButtonPress
            and isinstance(event, QMouseEvent)
            and event.button() == Qt.MouseButton.LeftButton
        ):
            for view in (self.tree, self.active_list):
                if (
                    watched is view.viewport()
                    and not view.indexAt(event.position().toPoint()).isValid()
                ):
                    self.clear_focus()
                    break
        return False

    def clear_focus(self) -> None:
        for view in (self.tree, self.active_list):
            view.clearSelection()
            view.setCurrentIndex(QModelIndex())
        self.set_focus(None)

    def set_focus(self, uuid: str | None) -> None:
        if uuid == self.focus:
            return
        self.focus = uuid
        self._apply()

    def _apply(self) -> None:
        colors: dict[str, QColor] = {}
        info = self.overrides.get(self.focus) if self.focus else None
        if info is not None:
            for other in info.wins:
                colors[other] = WIN_COLOR
            for other in info.loses:
                colors[other] = LOSE_COLOR
        self._colors = colors
        self.changed.emit()
        self.tree.viewport().update()
        self.active_list.viewport().update()
        self._update_markers()

    def _update_markers(self) -> None:
        if not self._colors:
            self.tree_markers.set_markers([])
            self.list_markers.set_markers([])
            return
        # Load order list: one row per mod
        rows: list[tuple[int, QColor]] = []
        visible = 0
        for row in range(self.active_list.count()):
            item = self.active_list.item(row)
            if item.isHidden():
                continue
            uuid = self._list_uuid(self.active_list.indexFromItem(item))
            if uuid in self._colors:
                rows.append((visible, self._colors[uuid]))
            visible += 1
        self.list_markers.set_markers([(r / max(1, visible), c) for r, c in rows])
        # Library tree: count only rows that are actually shown
        tree_rows: list[tuple[int, QColor]] = []
        visible = 0
        root = self.tree.invisibleRootItem()
        for i in range(root.childCount()):
            top = root.child(i)
            if top is None or top.isHidden():
                continue
            uuid = top.data(0, self.tree_uuid_role)
            if uuid in self._colors:
                tree_rows.append((visible, self._colors[uuid]))
            visible += 1
            if top.childCount() and top.isExpanded():
                for j in range(top.childCount()):
                    child = top.child(j)
                    if child is None or child.isHidden():
                        continue
                    uuid = child.data(0, self.tree_uuid_role)
                    if uuid in self._colors:
                        tree_rows.append((visible, self._colors[uuid]))
                    visible += 1
        self.tree_markers.set_markers([(r / max(1, visible), c) for r, c in tree_rows])

    # ------------------------------------------------------------------
    # Scanning
    # ------------------------------------------------------------------

    def _cache_path(self) -> Path:
        return Path(AppInfo().app_storage_folder) / CACHE_FILE

    def _load_cache(self) -> None:
        self._cache_loaded = True
        try:
            data = json.loads(self._cache_path().read_text(encoding="utf-8"))
            if data.get("version") != CACHE_VERSION:
                return
            # Only the signatures stay in memory; asset lists are read from
            # the cache file by the scan thread when it needs them
            for path, entry in data.get("mods", {}).items():
                self._signatures[path] = entry["sig"]
        except FileNotFoundError:
            pass
        except Exception as e:
            logger.warning(f"Override cache unreadable, rescanning: {e}")

    def _read_cached_assets(self) -> dict[str, frozenset[str]]:
        try:
            data = json.loads(self._cache_path().read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except Exception as e:
            logger.warning(f"Override cache unreadable, rescanning: {e}")
            return {}
        if data.get("version") != CACHE_VERSION:
            return {}
        return {
            path: frozenset(entry["assets"])
            for path, entry in data.get("mods", {}).items()
        }

    def _write_cache(
        self, assets: dict[str, frozenset[str]], signatures: dict[str, list[Any]]
    ) -> None:
        try:
            data = {
                "version": CACHE_VERSION,
                "mods": {
                    path: {"sig": signatures[path], "assets": sorted(found)}
                    for path, found in assets.items()
                    if path in signatures
                },
            }
            self._cache_path().write_text(json.dumps(data), encoding="utf-8")
        except Exception as e:
            logger.warning(f"Could not save override cache: {e}")

    def _on_mod_files_changed(self, mod_path: str) -> None:
        """Re-check a changed mod's folders on the next scan."""
        prefix = str(mod_path)
        self._confirmed_folders = {
            f for f in self._confirmed_folders if not f.startswith(prefix)
        }
        self._scan_timer.start()

    def clear_cache(self) -> None:
        """Forget all scanned asset lists and scan again."""
        self._confirmed_folders.clear()
        self._signatures.clear()
        try:
            self._cache_path().unlink(missing_ok=True)
        except OSError:
            pass
        self.start_scan()

    def start_scan(self) -> None:
        """Scan (changed) active mods on a worker thread, then compare."""
        if not self._cache_loaded:
            self._load_cache()
        parked: set[str] = getattr(self.active_list, "parked_uuids", set())
        order = [
            p
            for p in getattr(self.active_list, "paths", [])
            if not is_divider_uuid(p) and p not in parked
        ]
        jobs: list[tuple[str, Path]] = []
        active_ids: set[str] = set()
        for uuid in order:
            mod = self.metadata_controller.get_mod(uuid)
            if isinstance(mod, AboutXmlMod) and mod.package_id:
                active_ids.add(str(mod.package_id).lower())
            mod_path = getattr(mod, "mod_path", None) if mod is not None else None
            jobs.append((uuid, Path(mod_path) if mod_path else Path(uuid)))
        version_text = str(getattr(self.metadata_controller, "game_version", "") or "")
        parts = version_text.split(" ")[0].split(".")
        try:
            game_version: tuple[int, int] | None = (int(parts[0]), int(parts[1]))
        except ValueError, IndexError:
            game_version = None
        self._generation += 1
        generation = self._generation
        known_sigs = dict(self._signatures)
        confirmed = set(self._confirmed_folders)

        def work() -> None:
            # Asset lists are cached per load folder: which folders a mod
            # loads can change with the active mods (LoadFolders.xml), the
            # folder contents only change when files change.
            known_assets = self._read_cached_assets()
            new_assets: dict[str, frozenset[str]] = {}
            new_sigs: dict[str, list[Any]] = {}
            assets: dict[str, frozenset[str]] = {}
            for uuid, mod_path in jobs:
                combined: set[str] = set()
                try:
                    folders = load_folders(mod_path, game_version, active_ids)
                except Exception as e:
                    logger.debug(f"Override scan failed for {mod_path}: {e}")
                    folders = []
                for folder in folders:
                    key = str(folder)
                    if key in confirmed and key in known_assets:
                        combined.update(known_assets[key])
                        continue
                    confirmed.add(key)
                    sig = _folder_signature(folder)
                    if known_sigs.get(key) == sig and key in known_assets:
                        combined.update(known_assets[key])
                        continue
                    try:
                        found = list_assets([folder])
                    except Exception as e:
                        logger.debug(f"Override scan failed for {folder}: {e}")
                        found = frozenset()
                    combined.update(found)
                    new_assets[key] = found
                    new_sigs[key] = sig
                assets[uuid] = frozenset(combined)
            started = time.perf_counter()
            overrides = compute_overrides([u for u, _ in jobs], assets)
            logger.debug(
                f"Override compare of {len(jobs)} mods took "
                f"{time.perf_counter() - started:.2f}s"
            )
            if new_assets:
                # Written here, off the UI thread: the file can be several MB
                merged_assets = {**known_assets, **new_assets}
                merged_sigs = {**known_sigs, **new_sigs}
                self._write_cache(merged_assets, merged_sigs)
            # The Conflicts tab only needs files that more than one mod has
            counts = Counter(key for found in assets.values() for key in found)
            shared = {key for key, count in counts.items() if count > 1}
            conflict_assets = {
                uuid: frozenset(found & shared) for uuid, found in assets.items()
            }
            del counts, shared, assets, known_assets
            self._scan_finished.emit(
                generation,
                overrides,
                (new_sigs, confirmed, conflict_assets, game_version, active_ids),
            )

        threading.Thread(target=work, name="override-scan", daemon=True).start()

    def _on_scan_finished(self, generation: int, overrides: Any, cache: Any) -> None:
        new_sigs, confirmed, mod_assets, game_version, active_ids = cache
        self._confirmed_folders.update(confirmed)
        self._signatures.update(new_sigs)
        if generation != self._generation:
            return
        self.overrides = overrides
        # Kept for the Conflicts tab: asset keys per mod and the scan context
        self.mod_assets = mod_assets
        self.game_version = game_version
        self.active_ids = active_ids
        set_overridden = getattr(self.active_list, "set_overridden_uuids", None)
        if set_overridden is not None:
            set_overridden({uuid for uuid, info in overrides.items() if info.loses})
        self._apply()
