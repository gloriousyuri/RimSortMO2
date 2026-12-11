"""
Mod settings files: RimWorld saves each mod's settings as
``Config/Mod_<folder>_<SettingsClass>.xml``. These helpers list, search,
back up and write those files.
"""

from __future__ import annotations

import re
import shutil
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

_NAME_RE = re.compile(r"^Mod_(?P<folder>.+)_(?P<cls>[^_]+)\.xml$", re.IGNORECASE)
KEEP_BACKUPS = 10


@dataclass
class SettingsFile:
    path: Path
    folder: str
    settings_class: str


def list_files(config_dir: Path) -> list[SettingsFile]:
    """Every mod settings file in the config folder, sorted by name."""
    result: list[SettingsFile] = []
    if not config_dir.is_dir():
        return result
    for path in sorted(config_dir.glob("Mod_*.xml"), key=lambda p: p.name.lower()):
        match = _NAME_RE.match(path.name)
        if match is None:
            result.append(SettingsFile(path, path.stem.removeprefix("Mod_"), ""))
        else:
            result.append(SettingsFile(path, match["folder"], match["cls"]))
    return result


def matches(entry: SettingsFile, display_name: str, needle: str) -> bool:
    """True when the needle is in the file name, mod name or file contents."""
    needle = needle.strip().lower()
    if not needle:
        return True
    if needle in entry.path.name.lower() or needle in display_name.lower():
        return True
    try:
        return needle in entry.path.read_text(encoding="utf-8", errors="ignore").lower()
    except OSError:
        return False


def backup(path: Path, backup_dir: Path, keep: int = KEEP_BACKUPS) -> Path:
    """Copy a settings file into the backup folder, keeping the newest few."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f")
    target = backup_dir / f"{path.stem}_{stamp}.xml"
    shutil.copy2(path, target)
    older = sorted(backup_dir.glob(f"{path.stem}_*.xml"))
    for stale in older[:-keep] if keep > 0 else older:
        stale.unlink(missing_ok=True)
    return target


def load(path: Path) -> ET.ElementTree[ET.Element]:
    return ET.parse(path)


def save(tree: ET.ElementTree[ET.Element], path: Path, backup_dir: Path) -> None:
    """Back up the current file, then write the edited tree."""
    if path.exists():
        backup(path, backup_dir)
    root = tree.getroot()
    if root is not None:
        ET.indent(root, space="\t")
    tree.write(path, encoding="utf-8", xml_declaration=True)


def reset(path: Path, backup_dir: Path) -> None:
    """Delete a settings file (after a backup) so the mod uses its defaults."""
    if path.exists():
        backup(path, backup_dir)
        path.unlink()
