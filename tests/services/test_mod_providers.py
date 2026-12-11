import json
import zipfile
from pathlib import Path

import pytest

from app.services import mod_providers
from app.services.mod_providers import InstalledInfo, Provider, ProviderSettings
from app.services.zip_installer import InstalledMod
from app.utils.pygit2_loader import pygit2


def _doc(**mods: dict) -> dict:
    return {"version": 1, "providers": {"core": mods}}


def test_parse_skips_bad_entries_and_rejects_unknown_version() -> None:
    doc = _doc(
        good={
            "type": "git",
            "name": "Good",
            "url": "https://example.com/good.git",
            "description": "d",
            "mod_id": "A.B",
            "depends": ["C.D"],
        },
        bad={
            "type": "git",
            "name": "bad name!",
            "url": "https://x",
            "description": "d",
        },
    )
    providers = mod_providers.parse_providers(doc)
    assert [p.name for p in providers] == ["Good"]
    assert providers[0].mod_id == "a.b" and providers[0].depends == ["c.d"]
    with pytest.raises(mod_providers.ProviderListError):
        mod_providers.parse_providers({"version": 2, "providers": {}})


def test_detect_states(tmp_path: Path) -> None:
    mods = tmp_path / "Mods"
    (mods / "Folder").mkdir(parents=True)
    (mods / "Repo").mkdir()
    git = {mods / "Repo": ("abc", "https://Example.com/repo.git/")}
    p_repo = Provider("c", "r", "git", "Repo", "https://example.com/repo")
    p_folder = Provider("c", "f", "zip", "Folder", "https://example.com/f.zip")
    p_steam = Provider("c", "s", "git", "Other", "https://x/y", mod_id="s.id")
    p_missing = Provider("c", "m", "git", "Nope", "https://x/z", mod_id="n.id")
    installed = [InstalledMod("u", tmp_path / "ws" / "1", "S.ID", "1", True)]
    found = {
        p.key: mod_providers.detect(p, mods, installed, git.get)
        for p in (p_repo, p_folder, p_steam, p_missing)
    }
    assert found["r"].state == "git" and found["r"].remote_matches
    assert found["f"].state == "folder"
    assert found["s"].state == "steam"
    assert found["m"].state == "missing"


def test_missing_dependencies_walks_the_chain() -> None:
    a = Provider("c", "a", "git", "A", "u", mod_id="a", depends=["b"])
    b = Provider("c", "b", "git", "B", "u", mod_id="b", depends=["c"])
    c = Provider("c", "c", "git", "C", "u", mod_id="c")
    extra = mod_providers.missing_dependencies([a], [a, b, c], {"core"})
    assert {p.mod_id for p in extra} == {"b", "c"}
    assert mod_providers.missing_dependencies([a], [a, b, c], {"b"}) == []


def test_settings_round_trip_and_custom(tmp_path: Path) -> None:
    path = tmp_path / "s.json"
    settings = ProviderSettings(token="t")
    settings.custom.append({"url": "https://x/y.git", "name": "Y"})
    settings.save(path)
    loaded = ProviderSettings.load(path)
    assert loaded.token == "t"
    assert loaded.custom_providers()[0].name == "Y"
    assert ProviderSettings.load(tmp_path / "missing.json").list_url


def _make_repo(path: Path, version: str) -> str:
    repo = pygit2.init_repository(str(path), initial_head="main")
    (path / "About").mkdir(parents=True, exist_ok=True)
    (path / "About" / "About.xml").write_text(
        f"<ModMetaData><packageId>t.mod</packageId><modVersion>{version}"
        "</modVersion></ModMetaData>"
    )
    repo.index.add_all()
    repo.index.write()
    sig = pygit2.Signature("t", "t@example.com")
    parents = [] if repo.head_is_unborn else [repo.head.target]
    oid = repo.create_commit(
        "HEAD", sig, sig, version, repo.index.write_tree(), parents
    )
    return str(oid)


def test_git_install_update_and_pin(tmp_path: Path) -> None:
    upstream = tmp_path / "upstream"
    first = _make_repo(upstream, "1")
    mods = tmp_path / "Mods"
    mods.mkdir()
    provider = Provider("c", "t", "git", "TestMod", upstream.as_uri())
    result = mod_providers.install_or_update(provider, InstalledInfo("missing"), mods)
    assert result.created and (mods / "TestMod" / "About" / "About.xml").exists()
    info = mod_providers.detect(provider, mods, [], mod_providers.pygit_info)
    assert info.state == "git" and info.remote_matches and info.head == first

    second = _make_repo(upstream, "2")
    assert mod_providers.remote_commit(mods / "TestMod", provider) == second
    result = mod_providers.install_or_update(provider, info, mods)
    assert not result.created and result.message.endswith(second[:7])
    assert "2" in (mods / "TestMod" / "About" / "About.xml").read_text()

    pinned = Provider("c", "t", "git", "TestMod", upstream.as_uri(), branch=first)
    info = mod_providers.detect(pinned, mods, [], mod_providers.pygit_info)
    mod_providers.install_or_update(pinned, info, mods)
    assert "<modVersion>1<" in (mods / "TestMod" / "About" / "About.xml").read_text()


def test_zip_provider_replaces_manual_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mods = tmp_path / "Mods"
    (mods / "ZipMod" / "About").mkdir(parents=True)
    (mods / "ZipMod" / "Old.txt").write_text("old")
    archive = tmp_path / "src.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(
            "ZipMod-main/About/About.xml",
            "<ModMetaData><packageId>z.mod</packageId></ModMetaData>",
        )
    monkeypatch.setattr(
        mod_providers,
        "download",
        lambda url, token, target: target.write_bytes(archive.read_bytes()),
    )
    provider = Provider("c", "z", "zip", "ZipMod", "https://x/z.zip")
    info = mod_providers.detect(provider, mods, [], mod_providers.pygit_info)
    result = mod_providers.install_or_update(provider, info, mods)
    assert result.path == mods / "ZipMod" and not result.created
    assert not (mods / "ZipMod" / "Old.txt").exists()
    assert (mods / "_RimSortMO2_Backup" / "ZipMod" / "Old.txt").exists()
    assert not [p for p in mods.iterdir() if p.name.startswith(".rimsortmo2_")]


def test_cache_round_trip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = _doc(
        a={"type": "git", "name": "Aa", "url": "https://x/a", "description": "d"}
    )
    monkeypatch.setattr(mod_providers, "_get_json", lambda url, token: doc)
    settings = ProviderSettings()
    _providers, fetched = mod_providers.fetch_providers(settings, "latest", tmp_path)
    cached = mod_providers.load_cached(tmp_path, settings.list_url)
    assert cached is not None and cached[0][0].name == "Aa" and cached[1] == fetched
    assert json.loads(next(tmp_path.glob("*.json")).read_text())["document"] == doc
