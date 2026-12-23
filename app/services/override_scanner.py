"""
Find which active mods override each other's textures and sounds.

RimWorld loads textures and sounds by their path inside a mod's ``Textures``
or ``Sounds`` folder, without the file extension. When two active mods ship
the same path, the one later in the load order wins. This module works out,
per mod, which folders RimWorld actually loads (``LoadFolders.xml``, version
folders, ``Common``), lists the asset paths in them, and compares the lists.

Pure Python, no Qt: safe to run on a worker thread.
"""

import os
import re
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from loguru import logger

ASSET_FOLDERS = ("Textures", "Sounds")
ASSET_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".psd",
    ".dds",
    ".wav",
    ".ogg",
    ".mp3",
}
_VERSION_DIR = re.compile(r"^v?(\d+)\.(\d+)$", re.IGNORECASE)


def _parse_version(text: str) -> tuple[int, int] | None:
    match = _VERSION_DIR.match(text.strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def _children_ci(folder: Path) -> dict[str, Path]:
    """Sub-folders of ``folder`` by lowercase name (RimWorld is case-lenient)."""
    try:
        return {
            entry.name.lower(): Path(entry.path)
            for entry in os.scandir(folder)
            if entry.is_dir()
        }
    except OSError:
        return {}


def _condition_met(element: ET.Element, active_ids: set[str]) -> bool:
    def ids(attribute: str) -> list[str]:
        value = element.get(attribute)
        if not value:
            return []
        return [part.strip().lower() for part in value.split(",") if part.strip()]

    any_active = ids("IfModActive")
    if any_active and not any(i in active_ids for i in any_active):
        return False
    all_active = ids("IfModActiveAll")
    if all_active and not all(i in active_ids for i in all_active):
        return False
    not_active = ids("IfModNotActive")
    return not (not_active and any(i in active_ids for i in not_active))


def load_folders(
    mod_path: Path, game_version: tuple[int, int] | None, active_ids: set[str]
) -> list[Path]:
    """
    The folders of a mod that RimWorld loads content from, in load order.

    :param mod_path: The mod's root folder.
    :param game_version: (major, minor) of the game, e.g. (1, 6).
    :param active_ids: Lowercase package ids of active mods, for
        ``IfModActive`` style conditions in ``LoadFolders.xml``.
    """
    load_folders_xml = next(
        (
            mod_path / name
            for name in ("LoadFolders.xml", "loadFolders.xml", "loadfolders.xml")
            if (mod_path / name).is_file()
        ),
        None,
    )
    if load_folders_xml is not None:
        try:
            root = ET.parse(load_folders_xml).getroot()
            nodes = {child.tag.lower(): child for child in root}
            node = None
            if game_version is not None:
                node = nodes.get(f"v{game_version[0]}.{game_version[1]}")
            if node is None:
                node = nodes.get("default")
            if node is not None:
                folders: list[Path] = []
                for li in node:
                    text = (li.text or "").strip()
                    if not _condition_met(li, active_ids):
                        continue
                    if text in ("", "/", "\\"):
                        folders.append(mod_path)
                    else:
                        folders.append(mod_path / text.strip("/\\"))
                return [f for f in folders if f.is_dir()]
        except Exception as e:
            logger.debug(f"Override scan: unreadable {load_folders_xml}: {e}")

    # Default layout: root, Common, and the folder for this game version
    # (or the newest older one when there is none for this exact version)
    folders = [mod_path]
    children = _children_ci(mod_path)
    if "common" in children:
        folders.append(children["common"])
    if game_version is not None:
        versioned = [
            (parsed, path)
            for name, path in children.items()
            if (parsed := _parse_version(name)) is not None and parsed <= game_version
        ]
        if versioned:
            folders.append(max(versioned)[1])
    return folders


def list_assets(folders: list[Path]) -> frozenset[str]:
    """Asset keys (``textures/things/foo``) found in the given load folders."""
    keys: set[str] = set()
    for folder in folders:
        children = _children_ci(folder)
        for asset_folder in ASSET_FOLDERS:
            base = children.get(asset_folder.lower())
            if base is None:
                continue
            prefix = asset_folder.lower()
            for directory, _, files in os.walk(base):
                rel_dir = os.path.relpath(directory, base).replace("\\", "/")
                rel_dir = "" if rel_dir == "." else rel_dir.lower() + "/"
                for name in files:
                    stem, ext = os.path.splitext(name)
                    if ext.lower() in ASSET_EXTENSIONS:
                        keys.add(f"{prefix}/{rel_dir}{stem.lower()}")
    return frozenset(keys)


@dataclass
class OverrideInfo:
    """Conflicts of one mod with the other active mods."""

    # other mod -> number of shared asset paths this mod wins
    wins: dict[str, int] = field(default_factory=dict)
    # other mod -> number of shared asset paths this mod loses
    loses: dict[str, int] = field(default_factory=dict)
    # other mod -> a few example paths, for tooltips
    examples: dict[str, list[str]] = field(default_factory=dict)


def compute_overrides(
    load_order: list[str], assets: dict[str, frozenset[str]], max_examples: int = 3
) -> dict[str, OverrideInfo]:
    """
    Compare asset lists of mods in load order. Later mods win.

    :param load_order: Active mod ids, first loaded first.
    :param assets: Asset keys per mod id (mods missing here are skipped).
    :return: Conflicts per mod id; mods without conflicts are left out.
    """
    owners: dict[str, list[str]] = defaultdict(list)
    for mod in load_order:
        for key in assets.get(mod, ()):
            owners[key].append(mod)
    result: dict[str, OverrideInfo] = defaultdict(OverrideInfo)
    for key, mods in owners.items():
        if len(mods) < 2:
            continue
        for i, loser in enumerate(mods):
            for winner in mods[i + 1 :]:
                if winner == loser:
                    continue
                win_info = result[winner]
                win_info.wins[loser] = win_info.wins.get(loser, 0) + 1
                lose_info = result[loser]
                lose_info.loses[winner] = lose_info.loses.get(winner, 0) + 1
                for info, other in ((win_info, loser), (lose_info, winner)):
                    examples = info.examples.setdefault(other, [])
                    if len(examples) < max_examples:
                        examples.append(key)
    return dict(result)


def find_asset_file(
    mod_path: Path,
    key: str,
    game_version: tuple[int, int] | None,
    active_ids: set[str],
) -> Path | None:
    """
    The file a mod actually supplies for an asset key, or None.

    Later load folders win, like in the game. Names are matched without
    regard to case, and any of the known asset extensions is accepted.
    """
    parts = key.split("/")
    for folder in reversed(load_folders(mod_path, game_version, active_ids)):
        current: Path | None = folder
        for part in parts[:-1]:
            current = _children_ci(current).get(part.lower()) if current else None
            if current is None:
                break
        if current is None:
            continue
        try:
            for entry in os.scandir(current):
                stem, ext = os.path.splitext(entry.name)
                if (
                    entry.is_file()
                    and stem.lower() == parts[-1]
                    and ext.lower() in ASSET_EXTENSIONS
                ):
                    return Path(entry.path)
        except OSError:
            continue
    return None


def locate_assets(
    mod_path: Path,
    keys: frozenset[str],
    game_version: tuple[int, int] | None,
    active_ids: set[str],
) -> dict[str, Path]:
    """
    The file a mod supplies for each of the given asset keys.

    Like :func:`find_asset_file`, but walks the mod once for all keys.
    """
    found: dict[str, Path] = {}
    if not keys:
        return found
    for folder in load_folders(mod_path, game_version, active_ids):
        children = _children_ci(folder)
        for asset_folder in ASSET_FOLDERS:
            base = children.get(asset_folder.lower())
            if base is None:
                continue
            for directory, _, files in os.walk(base):
                rel_dir = os.path.relpath(directory, base).replace("\\", "/")
                rel_dir = "" if rel_dir == "." else rel_dir.lower() + "/"
                for name in files:
                    stem, ext = os.path.splitext(name)
                    key = f"{asset_folder.lower()}/{rel_dir}{stem.lower()}"
                    if key in keys and ext.lower() in ASSET_EXTENSIONS:
                        found[key] = Path(directory) / name
    return found
