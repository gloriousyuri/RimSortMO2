from pathlib import Path

from app.services.override_scanner import (
    compute_overrides,
    find_asset_file,
    list_assets,
    load_folders,
    locate_assets,
)


def _touch(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")


def test_default_folders_use_common_and_newest_matching_version(tmp_path: Path) -> None:
    mod = tmp_path / "Mod"
    for name in ("Common", "1.5", "1.6", "1.8"):
        (mod / name).mkdir(parents=True)
    folders = load_folders(mod, (1, 7), set())
    assert folders == [mod, mod / "Common", mod / "1.6"]


def test_load_folders_xml_picks_version_and_conditions(tmp_path: Path) -> None:
    mod = tmp_path / "Mod"
    for name in ("1.6", "Compat", "Other"):
        (mod / name).mkdir(parents=True)
    (mod / "LoadFolders.xml").write_text(
        "<loadFolders><v1.6><li>/</li><li>1.6</li>"
        '<li IfModActive="some.mod">Compat</li>'
        '<li IfModNotActive="some.mod">Other</li></v1.6></loadFolders>',
        encoding="utf-8",
    )
    assert load_folders(mod, (1, 6), {"some.mod"}) == [mod, mod / "1.6", mod / "Compat"]
    assert load_folders(mod, (1, 6), set()) == [mod, mod / "1.6", mod / "Other"]


def test_list_assets_ignores_extension_and_case(tmp_path: Path) -> None:
    _touch(tmp_path / "Textures" / "Things" / "Gun.PNG")
    _touch(tmp_path / "Sounds" / "Shot.ogg")
    _touch(tmp_path / "Textures" / "readme.txt")
    assert list_assets([tmp_path]) == frozenset({"textures/things/gun", "sounds/shot"})


def test_later_mod_wins() -> None:
    assets = {
        "a": frozenset({"textures/x", "textures/y"}),
        "b": frozenset({"textures/x"}),
        "c": frozenset({"textures/x", "textures/y"}),
        "d": frozenset({"textures/z"}),
    }
    result = compute_overrides(["a", "b", "c", "d"], assets)
    assert result["c"].wins == {"a": 2, "b": 1}
    assert result["a"].loses == {"b": 1, "c": 2}
    assert result["b"].wins == {"a": 1}
    assert result["b"].loses == {"c": 1}
    assert "d" not in result


def test_find_asset_file_prefers_later_folder(tmp_path: Path) -> None:

    mod = tmp_path / "Mod"
    _touch(mod / "Textures" / "Things" / "Gun.png")
    _touch(mod / "1.6" / "Textures" / "things" / "GUN.png")
    found = find_asset_file(mod, "textures/things/gun", (1, 6), set())
    assert found == mod / "1.6" / "Textures" / "things" / "GUN.png"
    assert find_asset_file(mod, "textures/things/none", (1, 6), set()) is None


def test_locate_assets_matches_find_asset_file(tmp_path: Path) -> None:
    for folder in ("Textures/Things", "1.6/Textures/Things"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "Gun.png").write_text("x")
    (tmp_path / "Textures/Things/Other.png").write_text("x")
    key = "textures/things/gun"
    found = locate_assets(tmp_path, frozenset({key}), (1, 6), set())
    assert found == {key: find_asset_file(tmp_path, key, (1, 6), set())}
