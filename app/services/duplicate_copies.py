"""
Find local mod folders that share a package ID and move the extras out.

RimWorld only loads one local folder per package ID, and which one wins
depends on folder order. Moving the unwanted copy out of the Mods folder is
the only reliable fix. Workshop copies are left alone: a Workshop copy and a
local copy can live side by side.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterable, Mapping
from pathlib import Path

from app.services.zip_installer import BACKUP_FOLDER_NAME

DUPLICATES_FOLDER_NAME = "RimSortMO2_Duplicates"


def _is_local(path: Path, mods_dir: Path) -> bool:
    try:
        relative = path.resolve().relative_to(mods_dir.resolve())
    except ValueError:
        return False
    return bool(relative.parts) and relative.parts[0] != BACKUP_FOLDER_NAME


def local_duplicates(
    packageid_to_paths: Mapping[str, Iterable[str]],
    focus_paths: Iterable[Path],
    mods_dir: Path,
) -> list[list[Path]]:
    """
    Groups of local copies sharing a package ID with one of ``focus_paths``.

    The focus path comes first in its group so it can be the default keeper.
    """
    focus = [Path(p) for p in focus_paths]
    focus_keys = {str(p.resolve()) for p in focus}
    groups: list[list[Path]] = []
    seen: set[str] = set()
    for package_id, paths in packageid_to_paths.items():
        key = package_id.lower()
        if key in seen:
            continue
        local = [Path(p) for p in paths if _is_local(Path(p), mods_dir)]
        if len(local) < 2:
            continue
        if not any(str(p.resolve()) in focus_keys for p in local):
            continue
        seen.add(key)
        local.sort(key=lambda p: (str(p.resolve()) not in focus_keys, str(p)))
        groups.append(local)
    return groups


def quarantine(path: Path, mods_dir: Path) -> Path:
    """Move a mod folder to a sibling folder of Mods. Returns the new place."""
    target_root = mods_dir.parent / DUPLICATES_FOLDER_NAME
    target_root.mkdir(parents=True, exist_ok=True)
    target = target_root / path.name
    counter = 2
    while target.exists():
        target = target_root / f"{path.name}_{counter}"
        counter += 1
    shutil.move(str(path), str(target))
    return target
