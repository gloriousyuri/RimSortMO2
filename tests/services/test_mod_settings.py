from pathlib import Path

from app.services import mod_settings


def test_list_search_save_and_reset(tmp_path: Path) -> None:
    config = tmp_path / "Config"
    config.mkdir()
    target = config / "Mod_Some_Folder_MySettings.xml"
    target.write_text(
        '<?xml version="1.0"?><SettingsBlock><ModSettings><speed>1</speed>'
        "</ModSettings></SettingsBlock>"
    )
    (config / "ModsConfig.xml").write_text("<x/>")
    files = mod_settings.list_files(config)
    assert [(f.folder, f.settings_class) for f in files] == [
        ("Some_Folder", "MySettings")
    ]
    assert mod_settings.matches(files[0], "", "speed")
    assert not mod_settings.matches(files[0], "", "nothing-here")

    backups = tmp_path / "backups"
    tree = mod_settings.load(target)
    node = tree.getroot().find("./ModSettings/speed")
    assert node is not None
    node.text = "5"
    mod_settings.save(tree, target, backups)
    assert "<speed>5</speed>" in target.read_text()
    assert len(list(backups.glob("*.xml"))) == 1

    for _ in range(12):
        mod_settings.backup(target, backups, keep=3)
    assert len(list(backups.glob("*.xml"))) == 3

    mod_settings.reset(target, backups)
    assert not target.exists()
