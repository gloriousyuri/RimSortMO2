import zipfile
from pathlib import Path

from app.services import zip_installer
from app.services.zip_installer import InstalledMod


def _about(package_id: str, version: str, name: str = "Mod") -> str:
    return (
        f"<ModMetaData><name>{name}</name><packageId>{package_id}</packageId>"
        f"<modVersion>{version}</modVersion></ModMetaData>"
    )


def _make_zip(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return path


def test_inspect_finds_nested_mod(tmp_path: Path) -> None:
    z = _make_zip(
        tmp_path / "CheckEm_0.6.6.zip",
        {
            "outer/CheckEm/About/About.xml": _about("gy.checkem", "0.6.6", "Check 'Em"),
            "outer/CheckEm/Assemblies/CheckEm.dll": "x",
        },
    )
    mods = zip_installer.inspect_zip(z)
    assert len(mods) == 1
    assert mods[0].root == "outer/CheckEm"
    assert mods[0].package_id == "gy.checkem"
    assert mods[0].version == "0.6.6"


def test_newest_per_mod(tmp_path: Path) -> None:
    a = _make_zip(tmp_path / "a.zip", {"M/About/About.xml": _about("x.m", "0.9.10")})
    b = _make_zip(tmp_path / "b.zip", {"M/About/About.xml": _about("x.m", "0.9.9")})
    mods = zip_installer.inspect_zip(a) + zip_installer.inspect_zip(b)
    newest = zip_installer.newest_per_mod(mods)
    assert [m.version for m in newest] == ["0.9.10"]


def test_plan_update_install_and_steam(tmp_path: Path) -> None:
    z = _make_zip(
        tmp_path / "pack.zip",
        {
            "A/About/About.xml": _about("a.mod", "2"),
            "B/About/About.xml": _about("b.mod", "1"),
            "C/About/About.xml": _about("c.mod", "1"),
        },
    )
    installed = [
        InstalledMod("ua", tmp_path / "Mods" / "A", "A.MOD", "1", False),
        InstalledMod("uc", tmp_path / "ws" / "123", "c.mod", "1", True),
    ]
    actions = {
        a.zip_mod.package_id: a
        for a in zip_installer.plan(zip_installer.inspect_zip(z), installed)
    }
    assert actions["a.mod"].kind == "update"
    assert actions["b.mod"].kind == "install"
    assert actions["c.mod"].kind == "steam"
    assert actions["c.mod"].selected is False


def test_update_swaps_folder_keeps_name_and_backs_up(tmp_path: Path) -> None:
    mods_dir = tmp_path / "Mods"
    old = mods_dir / "MyCheckEm"
    (old / "About").mkdir(parents=True)
    (old / "About" / "About.xml").write_text(_about("gy.checkem", "0.6.5"))
    (old / "Stale.txt").write_text("old file the new version dropped")
    z = _make_zip(
        tmp_path / "CheckEm_0.6.6.zip",
        {"CheckEm/About/About.xml": _about("gy.checkem", "0.6.6")},
    )
    installed = [InstalledMod("u", old, "gy.checkem", "0.6.5", False)]
    (action,) = zip_installer.plan(zip_installer.inspect_zip(z), installed)
    result = zip_installer.apply(action, mods_dir)
    assert result == old
    assert "0.6.6" in (old / "About" / "About.xml").read_text()
    assert not (old / "Stale.txt").exists()
    backup = mods_dir / zip_installer.BACKUP_FOLDER_NAME / "MyCheckEm"
    assert (backup / "Stale.txt").exists()
    # No temporary folders left behind
    assert sorted(p.name for p in mods_dir.iterdir()) == [
        "MyCheckEm",
        zip_installer.BACKUP_FOLDER_NAME,
    ]


def test_install_new_and_unsafe_entries_skipped(tmp_path: Path) -> None:
    mods_dir = tmp_path / "Mods"
    mods_dir.mkdir()
    z = _make_zip(
        tmp_path / "New.zip",
        {
            "NewMod/About/About.xml": _about("n.mod", "1"),
            "NewMod/../../evil.txt": "nope",
        },
    )
    (action,) = zip_installer.plan(zip_installer.inspect_zip(z), [])
    result = zip_installer.apply(action, mods_dir)
    assert result == mods_dir / "NewMod"
    assert (result / "About" / "About.xml").exists()
    assert not (tmp_path / "evil.txt").exists()
