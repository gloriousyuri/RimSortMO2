"""
Mod providers: curated lists of mods hosted on git forges.

A provider list is a JSON document (format version 1) that groups mods by
category. Each entry says where the mod lives (a git repository or a zip
file), which folder name it should get in the Mods folder and, when the
list maintainers enriched it, the package ID and dependencies from its
About.xml.

This module is UI free: it reads and caches lists, works out what is
already installed, and installs or updates a single provider.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import requests
from loguru import logger

from app.services import zip_installer
from app.utils.pygit2_loader import ResetMode, pygit2

DEFAULT_LIST_URL = (
    "https://gitgud.io/api/v4/projects/AblativeAbsolute%2Flibidinous_loader_providers"
    "/packages/generic/provider_nopin/latest/providers.json"
)
DEFAULT_PINNED_INDEX_URL = (
    "https://gitgud.io/api/v4/projects/AblativeAbsolute%2Flibidinous_loader_providers"
    "/packages?per_page=100"
)
DEFAULT_PINNED_TEMPLATE_URL = (
    "https://gitgud.io/api/v4/projects/AblativeAbsolute%2Flibidinous_loader_providers"
    "/packages/generic/provider_pin/{}/providers.json"
)
SUPPORTED_LIST_VERSIONS = {1}
LATEST = "latest"
CUSTOM_CATEGORY = "my-repos"
STALE_AFTER_SECONDS = 3 * 60 * 60
HTTP_TIMEOUT = 30
UNSHALLOW = 2147483647
_SHA_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_FOLDER_RE = re.compile(r"^[A-Za-z0-9._-]+$")


class ProviderListError(Exception):
    """A provider list could not be fetched or understood."""


@dataclass
class Provider:
    category: str
    key: str
    type: str
    name: str
    url: str
    display_name: str = ""
    description: str = ""
    info_url: str = ""
    authors: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    disabled: bool = False
    branch: str = ""
    subdir: str = ""
    mod_id: str = ""
    depends: list[str] = field(default_factory=list)
    custom: bool = False

    @property
    def title(self) -> str:
        return self.display_name or self.name

    @property
    def is_git(self) -> bool:
        return self.type.lower() == "git"

    @property
    def pinned_commit(self) -> str:
        return self.branch if _SHA_RE.match(self.branch or "") else ""


@dataclass
class ProviderSettings:
    list_url: str = DEFAULT_LIST_URL
    pinned_index_url: str = DEFAULT_PINNED_INDEX_URL
    pinned_template_url: str = DEFAULT_PINNED_TEMPLATE_URL
    token: str = ""
    selected: str = LATEST
    custom: list[dict[str, str]] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> ProviderSettings:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except OSError, ValueError:
            return cls()
        settings = cls()
        for key in asdict(settings):
            if key in data and isinstance(data[key], type(getattr(settings, key))):
                setattr(settings, key, data[key])
        return settings

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")

    def custom_providers(self) -> list[Provider]:
        result: list[Provider] = []
        for entry in self.custom:
            url = entry.get("url", "").strip()
            name = entry.get("name", "").strip()
            if not url or not name:
                continue
            result.append(
                Provider(
                    category=CUSTOM_CATEGORY,
                    key=name.lower(),
                    type=entry.get("type", "git") or "git",
                    name=name,
                    url=url,
                    display_name=entry.get("display_name", ""),
                    branch=entry.get("branch", ""),
                    custom=True,
                )
            )
        return result


# ---------------------------------------------------------------- list parsing


def _strings(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v) for v in value if isinstance(v, (str, int, float))]
    return []


def parse_providers(document: Any) -> list[Provider]:
    """Turn a provider list document into Provider entries."""
    if not isinstance(document, dict):
        raise ProviderListError("The provider list is not a JSON object.")
    version = document.get("version")
    if version not in SUPPORTED_LIST_VERSIONS:
        raise ProviderListError(
            f"Unsupported provider list version: {version!r}. "
            "RimSortMO2 needs an update to read it."
        )
    categories = document.get("providers")
    if not isinstance(categories, dict):
        raise ProviderListError("The provider list has no providers.")
    result: list[Provider] = []
    for category, mods in categories.items():
        if not isinstance(mods, dict):
            continue
        for key, raw in mods.items():
            if not isinstance(raw, dict):
                continue
            kind = str(raw.get("type", "")).strip()
            name = str(raw.get("name", "")).strip()
            url = str(raw.get("url", "")).strip()
            if not kind or not url or not _FOLDER_RE.match(name):
                logger.debug(f"Skipping malformed provider {category}/{key}")
                continue
            result.append(
                Provider(
                    category=str(category),
                    key=str(key),
                    type=kind,
                    name=name,
                    url=url,
                    display_name=str(raw.get("display_name", "") or ""),
                    description=str(raw.get("description", "") or ""),
                    info_url=str(raw.get("info_url", "") or ""),
                    authors=_strings(raw.get("authors")),
                    tags=_strings(raw.get("tags")),
                    disabled=bool(raw.get("disabled", False)),
                    branch=str(raw.get("branch", "") or ""),
                    subdir=str(raw.get("subdir", "") or ""),
                    mod_id=str(raw.get("mod_id", "") or "").lower(),
                    depends=[d.lower() for d in _strings(raw.get("depends"))],
                )
            )
    return result


# ---------------------------------------------------------------- fetching


def _headers(token: str) -> dict[str, str]:
    headers = {"User-Agent": "RimSortMO2"}
    if token:
        headers["PRIVATE-TOKEN"] = token
    return headers


def _get_json(url: str, token: str) -> Any:
    try:
        response = requests.get(url, headers=_headers(token), timeout=HTTP_TIMEOUT)
    except requests.RequestException as e:
        raise ProviderListError(f"Could not reach {url}: {e}") from e
    if response.status_code != 200:
        raise ProviderListError(f"{url} answered HTTP {response.status_code}.")
    try:
        return response.json()
    except ValueError as e:
        raise ProviderListError(f"{url} did not return JSON.") from e


def list_url_for(settings: ProviderSettings, selected: str) -> str:
    if selected == LATEST:
        return settings.list_url
    return settings.pinned_template_url.replace("{}", selected)


def fetch_pinned_versions(settings: ProviderSettings) -> list[str]:
    """Pinned list names, newest first."""
    data = _get_json(settings.pinned_index_url, settings.token)
    versions: list[str] = []
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict) or item.get("name") != "provider_pin":
                continue
            version = str(item.get("version", "")).strip()
            if version and version not in versions:
                versions.append(version)
    return sorted(versions, key=_version_key, reverse=True)


def _version_key(text: str) -> tuple[Any, ...]:
    return tuple(
        (0, int(part)) if part.isdigit() else (1, part)
        for part in re.split(r"[._-]", text)
    )


def _cache_file(cache_dir: Path, url: str) -> Path:
    digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
    return cache_dir / f"providers_{digest}.json"


def load_cached(cache_dir: Path, url: str) -> tuple[list[Provider], float] | None:
    """Return (providers, fetched_at) from the cache, if usable."""
    try:
        data = json.loads(_cache_file(cache_dir, url).read_text(encoding="utf-8"))
        return parse_providers(data["document"]), float(data["fetched_at"])
    except Exception:
        return None


def fetch_providers(
    settings: ProviderSettings, selected: str, cache_dir: Path
) -> tuple[list[Provider], float]:
    """Download, check and cache a provider list."""
    url = list_url_for(settings, selected)
    document = _get_json(url, settings.token)
    providers = parse_providers(document)
    fetched_at = time.time()
    cache_dir.mkdir(parents=True, exist_ok=True)
    _cache_file(cache_dir, url).write_text(
        json.dumps({"fetched_at": fetched_at, "document": document}),
        encoding="utf-8",
    )
    return providers, fetched_at


def test_settings(settings: ProviderSettings) -> list[tuple[str, str]]:
    """Check each address. Returns (label, result) pairs."""
    results: list[tuple[str, str]] = []
    try:
        count = len(parse_providers(_get_json(settings.list_url, settings.token)))
        results.append(("Latest list", f"OK, {count} mods"))
    except ProviderListError as e:
        results.append(("Latest list", str(e)))
    try:
        versions = fetch_pinned_versions(settings)
        results.append(("Pinned lists", f"OK, {len(versions)} lists"))
    except ProviderListError as e:
        results.append(("Pinned lists", str(e)))
    return results


# ---------------------------------------------------------------- detection


@dataclass
class InstalledInfo:
    """What the Mods folder holds for one provider."""

    state: str  # "missing", "git", "folder", "elsewhere", "steam"
    path: Path | None = None
    head: str = ""
    remote_matches: bool = False


def normalize_url(url: str) -> str:
    url = url.strip().lower().rstrip("/").removesuffix(".git")
    url = re.sub(r"^git@([^:]+):", r"https://\1/", url)
    return re.sub(r"^https?://", "", url)


def detect(
    provider: Provider,
    mods_dir: Path,
    installed: list[zip_installer.InstalledMod],
    git_info: Callable[[Path], tuple[str, str] | None],
) -> InstalledInfo:
    """
    Work out whether a provider is installed.

    ``git_info(path)`` returns (head sha, origin url) for a git folder, or
    None when the folder is not a git repository.
    """
    folder = mods_dir / provider.name
    if folder.is_dir():
        info = git_info(folder)
        if info is not None:
            head, remote = info
            return InstalledInfo(
                "git",
                folder,
                head=head,
                remote_matches=normalize_url(remote) == normalize_url(provider.url),
            )
        return InstalledInfo("folder", folder)
    if provider.mod_id:
        for mod in installed:
            if mod.package_id.lower() != provider.mod_id:
                continue
            if mod.managed_by_steam:
                return InstalledInfo("steam", mod.path)
            info = git_info(mod.path)
            if info is not None:
                head, remote = info
                return InstalledInfo(
                    "git",
                    mod.path,
                    head=head,
                    remote_matches=normalize_url(remote) == normalize_url(provider.url),
                )
            return InstalledInfo("elsewhere", mod.path)
    return InstalledInfo("missing")


def pygit_info(path: Path) -> tuple[str, str] | None:
    """(head sha, origin url) for a git working folder, else None."""
    if not (path / ".git").exists():
        return None
    try:
        repo = pygit2.Repository(str(path))
        head = "" if repo.head_is_unborn else str(repo.head.target)
        remote = repo.remotes["origin"].url if "origin" in repo.remotes.names() else ""
        return head, remote or ""
    except Exception:
        return None


# ---------------------------------------------------------------- git work


def _remote_heads(remote: Any) -> dict[str, str]:
    heads: dict[str, str] = {}
    for head in remote.list_heads(proxy=True):
        heads[str(head.name)] = str(head.oid)
        symref = getattr(head, "symref_target", None)
        if symref and head.name == "HEAD":
            heads["HEAD->"] = str(symref)
    return heads


def _current_branch(repo: Any) -> str:
    try:
        return "" if repo.head_is_detached else str(repo.head.shorthand)
    except Exception:
        return ""


def remote_commit(path: Path, provider: Provider) -> str:
    """The commit the provider wants, asking the remote when needed."""
    if provider.pinned_commit:
        return provider.pinned_commit.lower()
    repo = pygit2.Repository(str(path))
    heads = _remote_heads(repo.remotes["origin"])
    branch = provider.branch or _current_branch(repo)
    if branch and f"refs/heads/{branch}" in heads:
        return heads[f"refs/heads/{branch}"].lower()
    return heads.get("HEAD", "").lower()


def clone(provider: Provider, target: Path) -> None:
    """Clone a provider into ``target`` (must not exist yet)."""
    sha = provider.pinned_commit
    # The bundled pygit2 takes ``proxy``; its type stubs are older
    options: dict[str, Any] = {"proxy": True}
    if sha:
        repo = pygit2.clone_repository(provider.url, str(target), **options)
        repo.reset(pygit2.Oid(hex=sha), ResetMode.HARD)
    else:
        if provider.branch:
            options["checkout_branch"] = provider.branch
        try:
            pygit2.clone_repository(provider.url, str(target), depth=1, **options)
        except pygit2.GitError as e:
            if "shallow" not in str(e).lower():
                raise
            # Some transports (local paths, old servers) refuse shallow clones
            shutil.rmtree(target, ignore_errors=True)
            pygit2.clone_repository(provider.url, str(target), **options)


def pull(path: Path, provider: Provider) -> tuple[str, str]:
    """Bring a git mod to the provider's commit. Returns (old, new) sha."""
    repo = pygit2.Repository(str(path))
    old = "" if repo.head_is_unborn else str(repo.head.target)
    remote = repo.remotes["origin"]
    sha = provider.pinned_commit
    if sha:
        target_sha = sha.lower()
        if old == target_sha:
            return old, old
        if repo.get(target_sha) is None:
            # Unshallow: a pinned commit may be older than a depth=1 clone
            remote.fetch(proxy=True, depth=UNSHALLOW if repo.is_shallow else 0)
    else:
        branch = provider.branch or _current_branch(repo)
        if not branch:
            heads = _remote_heads(remote)
            branch = heads.get("HEAD->", "refs/heads/main").removeprefix("refs/heads/")
        refspec = f"+refs/heads/{branch}:refs/remotes/origin/{branch}"
        try:
            remote.fetch([refspec], proxy=True, depth=1 if repo.is_shallow else 0)
        except pygit2.GitError as e:
            if "shallow" not in str(e).lower():
                raise
            remote.fetch([refspec], proxy=True)
        target_sha = str(repo.references[f"refs/remotes/origin/{branch}"].target)
    if target_sha != old:
        repo.reset(pygit2.Oid(hex=target_sha), ResetMode.HARD)
    return old, target_sha


# ---------------------------------------------------------------- installing


@dataclass
class InstallResult:
    path: Path
    created: bool
    message: str = ""


def download(url: str, token: str, target: Path) -> None:
    headers = _headers(token) if "gitgud.io" in url else {"User-Agent": "RimSortMO2"}
    with requests.get(url, headers=headers, timeout=HTTP_TIMEOUT, stream=True) as r:
        if r.status_code != 200:
            raise ProviderListError(f"{url} answered HTTP {r.status_code}.")
        with target.open("wb") as handle:
            for chunk in r.iter_content(chunk_size=1 << 16):
                handle.write(chunk)


def _swap_in(new_folder: Path, destination: Path, mods_dir: Path) -> None:
    """Replace ``destination`` with ``new_folder``, keeping a backup."""
    backup_root = mods_dir / zip_installer.BACKUP_FOLDER_NAME
    backup_root.mkdir(parents=True, exist_ok=True)
    backup = backup_root / destination.name
    if backup.exists():
        shutil.rmtree(backup, onerror=_force_remove)
    shutil.move(str(destination), str(backup))
    shutil.move(str(new_folder), str(destination))


def _force_remove(func: Callable[..., Any], path: str, _exc: Any) -> None:
    """git keeps read-only files; make them writable and retry."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _zip_mod_for(provider: Provider, archive: Path) -> zip_installer.ZipMod:
    mods = zip_installer.inspect_zip(archive)
    if not mods:
        raise ProviderListError(f"No mod found inside {provider.url}.")
    if provider.subdir:
        wanted = provider.subdir.strip("/").lower()
        for mod in mods:
            if mod.root.lower().endswith(wanted):
                return mod
    if provider.mod_id:
        for mod in mods:
            if mod.package_id.lower() == provider.mod_id:
                return mod
    return mods[0]


def install_or_update(
    provider: Provider,
    info: InstalledInfo,
    mods_dir: Path,
    token: str = "",
) -> InstallResult:
    """
    Install a provider, or bring an installed copy up to date.

    - git copy of this repo: pulled in place.
    - other local copy (zip, manual, other repo): replaced with a backup.
    - missing: installed under the provider's folder name.
    """
    if info.state == "steam":
        raise ProviderListError("This mod is installed from the Workshop.")
    if provider.is_git and info.state == "git" and info.remote_matches and info.path:
        old, new = pull(info.path, provider)
        message = "already up to date" if old == new else f"{old[:7]} -> {new[:7]}"
        return InstallResult(info.path, created=False, message=message)

    replacing = info.path if info.state in ("git", "folder", "elsewhere") else None
    parent = replacing.parent if replacing else mods_dir
    parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".rimsortmo2_", dir=parent))
    try:
        new_folder = staging / "mod"
        if provider.is_git:
            clone(provider, new_folder)
            if provider.subdir:
                inner = new_folder / provider.subdir.strip("/")
                if inner.is_dir():
                    moved = staging / "inner"
                    shutil.move(str(inner), str(moved))
                    shutil.rmtree(new_folder, onerror=_force_remove)
                    new_folder = moved
        else:
            archive = staging / "download.zip"
            download(provider.url, token, archive)
            zip_installer._extract_mod(_zip_mod_for(provider, archive), new_folder)
        if replacing is not None:
            _swap_in(new_folder, replacing, mods_dir)
            return InstallResult(replacing, created=False, message="replaced")
        destination = zip_installer._unique_folder(mods_dir, provider.name)
        shutil.move(str(new_folder), str(destination))
        return InstallResult(destination, created=True, message="installed")
    finally:
        shutil.rmtree(staging, onerror=_force_remove)


def missing_dependencies(
    chosen: list[Provider],
    providers: list[Provider],
    installed_ids: set[str],
) -> list[Provider]:
    """Providers that ticked mods depend on and nobody has yet."""
    by_id = {p.mod_id: p for p in providers if p.mod_id and not p.disabled}
    have = set(installed_ids) | {p.mod_id for p in chosen if p.mod_id}
    extra: list[Provider] = []
    queue = list(chosen)
    while queue:
        provider = queue.pop()
        for dep in provider.depends:
            if dep in have or dep not in by_id:
                continue
            have.add(dep)
            extra.append(by_id[dep])
            queue.append(by_id[dep])
    return extra


def is_stale(fetched_at: float) -> bool:
    return time.time() - fetched_at > STALE_AFTER_SECONDS
