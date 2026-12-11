from pathlib import Path

from app.services import duplicate_copies


def test_local_duplicates_and_quarantine(tmp_path: Path) -> None:
    mods = tmp_path / "Mods"
    new, old, other = mods / "New", mods / "Old", mods / "Other"
    for folder in (new, old, other):
        folder.mkdir(parents=True)
    workshop = tmp_path / "workshop" / "123"
    workshop.mkdir(parents=True)
    mapping = {
        "a.b": {str(new), str(old), str(workshop)},
        "c.d": {str(other), str(workshop)},
    }
    groups = duplicate_copies.local_duplicates(mapping, [new, other], mods)
    assert groups == [[new, old]]
    moved = duplicate_copies.quarantine(old, mods)
    assert moved == tmp_path / duplicate_copies.DUPLICATES_FOLDER_NAME / "Old"
    assert moved.is_dir() and not old.exists()
