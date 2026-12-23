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


def _installed_tree(root: Path, names: list[str]) -> Path:
    for name in names:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x")
    return root


def test_incomplete_zip_is_flagged_and_left_unticked(tmp_path: Path) -> None:
    mod = _installed_tree(
        tmp_path / "Mods" / "V",
        [
            "About/About.xml",
            "1.7/Assemblies/V.dll",
            "1.7/Defs/a.xml",
            "Textures/a.png",
            "Source/V.cs",
        ],
    )
    installed = [InstalledMod("u", mod, "v.mod", "1", False)]
    about = {"V/About/About.xml": _about("v.mod", "2")}
    partial = _make_zip(tmp_path / "p.zip", {**about, "V/1.7/Defs/a.xml": "x"})
    action = zip_installer.plan(zip_installer.inspect_zip(partial), installed)[0]
    assert action.missing == ["Assemblies", "Textures"]
    assert not action.selected

    # Dropping Source or an old game version is a normal update
    _installed_tree(mod, ["1.5/Defs/a.xml"])
    full = _make_zip(
        tmp_path / "f.zip",
        {
            **about,
            "V/1.7/Assemblies/V.dll": "x",
            "V/1.7/Defs/a.xml": "x",
            "V/textures/a.png": "x",
        },
    )
    action = zip_installer.plan(zip_installer.inspect_zip(full), installed)[0]
    assert action.missing == [] and action.selected


def test_zip_with_few_of_the_files_is_flagged(tmp_path: Path) -> None:
    names = ["About/About.xml", *(f"Textures/{i}.png" for i in range(9))]
    mod = _installed_tree(tmp_path / "Mods" / "T", names)
    z = _make_zip(
        tmp_path / "t.zip",
        {"T/About/About.xml": _about("t.mod", "2"), "T/Textures/1.png": "x"},
    )
    assert zip_installer.missing_from_zip(zip_installer.inspect_zip(z)[0], mod) == [
        "8 of 10 files"
    ]
