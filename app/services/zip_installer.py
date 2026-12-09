"""
Install or update mods from zip files.

A zip may hold one or more mods, each a folder with ``About/About.xml``
somewhere inside. Mods are matched to installed ones by package id. An
update swaps the whole mod folder (so files the new version dropped do not
linger) and moves the old folder to a backup folder first. Updates keep the
installed folder's name, so the mod keeps its place in the load order.

Pure Python, no Qt.
"""

import re
import shutil
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from loguru import logger

BACKUP_FOLDER_NAME = "_RimSortMO2_Backup"


@dataclass
class ZipMod:
    """One mod found inside a zip."""

    zip_path: Path
    root: str  # folder inside the zip that holds About/ ("" for the zip root)
    package_id: str
    name: str
    version: str


@dataclass
class InstalledMod:
    uuid: str
    path: Path
    package_id: str
    version: str
    managed_by_steam: bool  # Workshop or SteamCMD copy


@dataclass
class ZipAction:
    """What will happen to one zipped mod."""

    zip_mod: ZipMod
    kind: str  # "update", "install" or "steam" (matches a Steam-managed copy)
    installed: InstalledMod | None = None
    selected: bool = True


def _version_key(version: str) -> tuple[int, ...]:
    numbers = re.findall(r"\d+", version)
    return tuple(int(n) for n in numbers) if numbers else (0,)


def _text(root: ET.Element, tag: str) -> str:
    for child in root:
        if child.tag.lower() == tag.lower():
            return (child.text or "").strip()
    return ""


def inspect_zip(zip_path: Path) -> list[ZipMod]:
    """Find the mods inside a zip (one per About/About.xml)."""
    mods: list[ZipMod] = []
    with zipfile.ZipFile(zip_path) as archive:
        for entry in archive.namelist():
            parts = PurePosixPath(entry).parts
            if (
                len(parts) >= 2
                and parts[-1].lower() == "about.xml"
                and parts[-2].lower() == "about"
            ):
                root = "/".join(parts[:-2])
                try:
                    about = ET.fromstring(archive.read(entry))
                except ET.ParseError as e:
                    logger.warning(f"{zip_path.name}: unreadable {entry}: {e}")
                    continue
                package_id = _text(about, "packageId")
                if not package_id:
                    continue
                mods.append(
                    ZipMod(
                        zip_path=zip_path,
                        root=root,
                        package_id=package_id,
                        name=_text(about, "name") or package_id,
                        version=_text(about, "modVersion"),
                    )
                )
    return mods


def newest_per_mod(zip_mods: list[ZipMod]) -> list[ZipMod]:
    """Keep only the newest version of each package id."""
    best: dict[str, ZipMod] = {}
    for mod in zip_mods:
        key = mod.package_id.lower()
        current = best.get(key)
        if current is None or (
            _version_key(mod.version),
            mod.zip_path.stat().st_mtime,
        ) > (_version_key(current.version), current.zip_path.stat().st_mtime):
            best[key] = mod
    return sorted(best.values(), key=lambda m: m.name.lower())


def scan_folder(folder: Path) -> list[ZipMod]:
    """All mods in all zips of a folder, newest version per mod."""
    found: list[ZipMod] = []
    for zip_path in sorted(folder.glob("*.zip")):
        try:
            found.extend(inspect_zip(zip_path))
        except (zipfile.BadZipFile, OSError) as e:
            logger.warning(f"Skipping {zip_path.name}: {e}")
    return newest_per_mod(found)


def plan(zip_mods: list[ZipMod], installed: list[InstalledMod]) -> list[ZipAction]:
    """Decide update / install / Steam-managed for each zipped mod."""
    by_package: dict[str, list[InstalledMod]] = {}
    for mod in installed:
        by_package.setdefault(mod.package_id.lower(), []).append(mod)
    actions: list[ZipAction] = []
    for zip_mod in zip_mods:
        matches = by_package.get(zip_mod.package_id.lower(), [])
        local = [m for m in matches if not m.managed_by_steam]
        if local:
            actions.append(ZipAction(zip_mod, "update", local[0]))
        elif matches:
            # Steam would overwrite it; only install as a separate local copy
            actions.append(ZipAction(zip_mod, "steam", matches[0], selected=False))
        else:
            actions.append(ZipAction(zip_mod, "install"))
    return actions


def _extract_mod(zip_mod: ZipMod, target: Path) -> None:
    """Extract one mod's folder from its zip into ``target`` (must not exist)."""
    prefix = f"{zip_mod.root}/" if zip_mod.root else ""
    target.mkdir(parents=True)
    resolved_target = target.resolve()
    with zipfile.ZipFile(zip_mod.zip_path) as archive:
        for info in archive.infolist():
            if not info.filename.startswith(prefix) or info.filename == prefix:
                continue
            relative = info.filename[len(prefix) :]
            destination = (target / relative).resolve()
            # Never write outside the target folder
            if not str(destination).startswith(str(resolved_target)):
                logger.warning(f"Skipping unsafe zip entry {info.filename}")
                continue
            if info.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, open(destination, "wb") as out:
                shutil.copyfileobj(source, out)


def _unique_folder(mods_dir: Path, name: str) -> Path:
    candidate = mods_dir / name
    counter = 2
    while candidate.exists():
        candidate = mods_dir / f"{name}_{counter}"
        counter += 1
    return candidate


def apply(action: ZipAction, mods_dir: Path) -> Path:
    """
    Carry out one action. Returns the mod's folder.

    Updates go through a temporary folder next to the mod, so a failed
    extract never leaves a half-replaced mod behind.
    """
    zip_mod = action.zip_mod
    folder_name = (
        PurePosixPath(zip_mod.root).name if zip_mod.root else zip_mod.zip_path.stem
    )
    if action.kind == "update" and action.installed is not None:
        destination = action.installed.path
        staging = Path(tempfile.mkdtemp(prefix=".rimsortmo2_", dir=destination.parent))
        new_folder = staging / "mod"
        try:
            _extract_mod(zip_mod, new_folder)
            backup_root = mods_dir / BACKUP_FOLDER_NAME
            backup_root.mkdir(parents=True, exist_ok=True)
            backup = backup_root / destination.name
            if backup.exists():
                shutil.rmtree(backup)
            shutil.move(str(destination), str(backup))
            shutil.move(str(new_folder), str(destination))
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return destination
    destination = _unique_folder(mods_dir, folder_name)
    _extract_mod(zip_mod, destination)
    return destination
