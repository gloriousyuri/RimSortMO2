from types import SimpleNamespace
from typing import Any

import pytest

from app.windows import workshop_mod_updater_panel as panel_module
from app.windows.workshop_mod_updater_panel import WorkshopModUpdaterPanel


def test_broken_mod_skips_only_its_row(monkeypatch: pytest.MonkeyPatch) -> None:
    added: list[Any] = []
    fake = SimpleNamespace(
        _clear_table_model=lambda: None,
        _filter_eligible_mods=lambda: [("bad", {"name": "x"}), ("good", {"name": "y"})],
        _add_mod_row=added.append,
        eligible_metadata=[],
    )

    def from_metadata(uuid: str, metadata: dict[str, Any]) -> str:
        if uuid == "bad":
            raise ValueError("packageid cannot be empty")
        return uuid

    monkeypatch.setattr(
        panel_module.ModInfo, "from_metadata", staticmethod(from_metadata)
    )
    WorkshopModUpdaterPanel._populate_from_metadata(fake)  # type: ignore[arg-type]
    assert added == ["good"]
