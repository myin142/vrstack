import hashlib
import json
import os
import re
import shutil
import tarfile
import tempfile
import threading
import zipfile
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from . import github
from .components import BUILTIN, Component
from .config import Config, write_json

Progress = Callable[[int, int], None]


class InstallError(Exception):
    pass


def version_key(tag: str):
    return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.split(r"(\d+)", tag) if t]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_name(tag: str) -> str:
    return re.sub(r"[^\w.+-]", "_", tag)


def extract(archive: Path, dest: Path) -> None:
    if archive.name.lower().endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                target = zf.extract(info, dest)
                mode = (info.external_attr >> 16) & 0o777
                if mode and not info.is_dir():
                    os.chmod(target, mode & 0o755)
    elif tarfile.is_tarfile(archive):
        with tarfile.open(archive) as tf:
            tf.extractall(dest, filter="data")
    else:
        raise InstallError(f"Unsupported archive format: {archive.name}")


def verify_checksum(file: Path, checksum_text: str) -> None:
    expected = checksum_text.split()[0].lower() if checksum_text.split() else ""
    algo = {128: hashlib.sha512, 64: hashlib.sha256}.get(len(expected))
    if not algo:
        raise InstallError("Unrecognised checksum file format")
    h = algo()
    with open(file, "rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    if h.hexdigest() != expected:
        raise InstallError(f"Checksum mismatch for {file.name}")


class Manager:
    def __init__(self, config: Config):
        self.config = config
        self.lock = threading.RLock()
        self.releases: dict[str, list[github.Release]] = {}
        self.state = self._load_state()
        self.adopt_all()

    @property
    def root(self) -> Path:
        return self.config.root

    @property
    def state_file(self) -> Path:
        return self.root / "state.json"

    def components(self) -> list[Component]:
        custom = [Component.from_dict(d) for d in self.config.custom_components]
        ids = {c.id for c in custom}
        comps = [c for c in BUILTIN if c.id not in ids] + custom
        return [self._with_source(c) for c in comps]

    def _with_source(self, c: Component) -> Component:
        src = self.config.sources.get(c.id)
        if not src:
            return c
        return replace(c, repo=src.get("repo") or c.repo, asset=src.get("asset") or c.asset,
                       upstream_repo=c.repo, upstream_asset=c.asset)

    def set_source(self, cid: str, repo: str | None = None, asset: str | None = None) -> Component:
        base = next((c for c in self.components() if c.id == cid), None)
        if base is None:
            raise KeyError(f"Unknown component: {cid}")
        default_repo = base.upstream_repo or base.repo
        default_asset = base.upstream_asset or base.asset
        repo = (repo or "").strip().removeprefix("https://github.com/").strip("/") or default_repo
        asset = (asset or "").strip() or default_asset
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise InstallError(f"'{repo}' is not a GitHub project (expected owner/name)")
        try:
            re.compile(asset)
        except re.error as e:
            raise InstallError(f"Invalid file pattern: {e}") from e
        src = {}
        if repo.lower() != default_repo.lower():
            src["repo"] = repo
        if asset != default_asset:
            src["asset"] = asset
        if src:
            self.config.sources[cid] = src
        else:
            self.config.sources.pop(cid, None)
        self.config.save()
        self.releases.pop(cid, None)
        return self.component(cid)

    def reset_source(self, cid: str) -> Component:
        return self.set_source(cid)

    def component(self, cid: str) -> Component:
        for c in self.components():
            if c.id == cid:
                return c
        raise KeyError(f"Unknown component: {cid}")

    def _load_state(self) -> dict:
        if self.state_file.exists():
            return json.loads(self.state_file.read_text())
        return {"components": {}}

    def _save(self) -> None:
        write_json(self.state_file, self.state)

    def _entry(self, c: Component) -> dict:
        return self.state["components"].setdefault(c.id, {"versions": {}, "active": None, "pinned": False})

    def install_parent(self, c: Component) -> Path:
        return self.config.compat_dir if c.is_proton else self.root / c.id

    def current_link(self, c: Component) -> Path:
        return self.root / c.id / "current"

    def installed(self, c: Component) -> dict[str, dict]:
        with self.lock:
            entry = self._entry(c)
            missing = [t for t, v in entry["versions"].items() if not Path(v["path"]).exists()]
            for tag in missing:
                del entry["versions"][tag]
            if entry["active"] in missing:
                entry["active"] = None
                self._relink(c)
            if missing:
                self._save()
            return dict(entry["versions"])

    def active(self, c: Component) -> str | None:
        active = self._entry(c)["active"]
        return active if active in self.installed(c) else None

    def active_path(self, c: Component) -> Path | None:
        tag = self.active(c)
        return Path(self._entry(c)["versions"][tag]["path"]) if tag else None

    def pinned(self, c: Component) -> bool:
        return bool(self._entry(c)["pinned"])

    def set_pinned(self, c: Component, value: bool) -> None:
        with self.lock:
            self._entry(c)["pinned"] = value
            self._save()

    def fetch_releases(self, c: Component, force: bool = False) -> list[github.Release]:
        if force or c.id not in self.releases:
            matching = [
                r for r in github.releases(c.repo, max_age=0 if force else github.CACHE_TTL)
                if r.find_asset(c.asset) and (self.config.prereleases or not r.prerelease)
            ]
            self.releases[c.id] = matching
        return self.releases[c.id]

    def latest(self, c: Component) -> github.Release | None:
        rels = self.releases.get(c.id)
        return rels[0] if rels else None

    def update_available(self, c: Component) -> bool:
        latest = self.latest(c)
        return bool(latest and c.version_id(latest.tag) not in self.installed(c))

    def find_release(self, c: Component, tag: str | None) -> github.Release:
        rels = self.fetch_releases(c)
        if not rels:
            raise InstallError(f"No releases with a matching asset found for {c.name}")
        if tag is None:
            return rels[0]
        for r in rels:
            if tag in (r.tag, c.version_id(r.tag)):
                return r
        raise InstallError(f"{c.name} has no release {tag}")

    def install(self, c: Component, release: github.Release, progress: Progress | None = None,
                activate: bool = True) -> str:
        key = c.version_id(release.tag)
        if key in self.installed(c):
            if activate:
                self.set_active(c, key)
            return key
        asset = release.find_asset(c.asset)
        if not asset:
            raise InstallError(f"Release {release.tag} has no asset matching {c.asset}")

        parent = self.install_parent(c)
        parent.mkdir(parents=True, exist_ok=True)
        cache = self.root / ".cache"
        cache.mkdir(parents=True, exist_ok=True)
        download = cache / f"{c.id}-{_safe_name(asset.name)}"
        staging = Path(tempfile.mkdtemp(prefix=".vrstack-", dir=parent))
        try:
            github.download(asset.url, download, progress)
            if checksum := release.checksum_for(asset):
                verify_checksum(download, github.fetch_text(checksum.url))

            if c.kind == "file":
                target = staging / (c.filename or asset.name)
                shutil.move(download, target)
                if c.executable:
                    target.chmod(0o755)
                content = staging
            else:
                extract(download, staging)
                entries = list(staging.iterdir())
                single_dir = len(entries) == 1 and entries[0].is_dir() and not entries[0].is_symlink()
                content = entries[0] if single_dir else staging

            if c.is_proton and content is not staging:
                final = parent / content.name
            else:
                final = parent / _safe_name(key)

            if final.exists():
                if any(Path(v["path"]) == final for v in self.installed(c).values()):
                    raise InstallError(f"{final} already exists")
            else:
                if content is staging:
                    staging.rename(final)
                else:
                    content.rename(final)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
            download.unlink(missing_ok=True)

        with self.lock:
            entry = self._entry(c)
            entry["versions"][key] = {"path": str(final), "asset": asset.name, "repo": c.repo, "installed": _now()}
            if activate or not entry["active"]:
                entry["active"] = key
                self._relink(c)
            self._save()
        return key

    def update(self, c: Component, progress: Progress | None = None) -> str | None:
        self.fetch_releases(c, force=True)
        if not self.update_available(c):
            return None
        return self.install(c, self.latest(c), progress, activate=not self.pinned(c))

    def set_active(self, c: Component, tag: str) -> None:
        with self.lock:
            if tag not in self.installed(c):
                raise InstallError(f"{c.name} {tag} is not installed")
            self._entry(c)["active"] = tag
            self._relink(c)
            self._save()

    def _relink(self, c: Component) -> None:
        link = self.current_link(c)
        tag = self._entry(c)["active"]
        if not tag:
            if link.is_symlink():
                link.unlink()
            return
        link.parent.mkdir(parents=True, exist_ok=True)
        tmp = link.with_name(".current.tmp")
        if tmp.is_symlink() or tmp.exists():
            tmp.unlink()
        tmp.symlink_to(self._entry(c)["versions"][tag]["path"], target_is_directory=True)
        os.replace(tmp, link)

    def remove(self, c: Component, tag: str) -> None:
        with self.lock:
            entry = self._entry(c)
            info = entry["versions"].get(tag)
            if not info:
                raise InstallError(f"{c.name} {tag} is not installed")
            path = Path(info["path"])
            allowed = (self.root.resolve(), self.config.compat_dir.resolve())
            if not any(path.resolve().is_relative_to(a) for a in allowed):
                raise InstallError(f"Refusing to delete {path}: outside managed folders")
            del entry["versions"][tag]
            if entry["active"] == tag:
                remaining = sorted(entry["versions"], key=version_key)
                entry["active"] = remaining[-1] if remaining else None
                self._relink(c)
            self._save()
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)

    def adopt_all(self) -> None:
        for c in self.components():
            if c.adopt:
                self.adopt(c)

    def adopt(self, c: Component) -> list[str]:
        compat = self.config.compat_dir
        if not c.adopt or not compat.is_dir():
            return []
        adopted = []
        with self.lock:
            entry = self._entry(c)
            known = {Path(v["path"]) for v in entry["versions"].values()}
            for d in sorted(compat.iterdir()):
                if d in known or not d.is_dir() or not (d / "proton").exists() or not re.search(c.adopt, d.name):
                    continue
                tag = re.sub(r"-x86_64$", "", d.name)
                if tag in entry["versions"]:
                    continue
                entry["versions"][tag] = {"path": str(d), "asset": None, "installed": _now(), "adopted": True}
                adopted.append(tag)
            if adopted:
                if not entry["active"]:
                    entry["active"] = max(entry["versions"], key=version_key)
                    self._relink(c)
                self._save()
        return adopted
