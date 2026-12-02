import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

API = "https://api.github.com"
USER_AGENT = "vrstack"
CHUNK = 256 * 1024
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "vrstack" / "releases"
CACHE_TTL = 15 * 60


class GitHubError(Exception):
    pass


@dataclass
class Asset:
    name: str
    url: str
    size: int


@dataclass
class Release:
    tag: str
    name: str
    published: str
    prerelease: bool
    url: str
    assets: list[Asset]

    def find_asset(self, pattern: str) -> Asset | None:
        return next((a for a in self.assets if re.search(pattern, a.name)), None)

    def checksum_for(self, asset: Asset) -> Asset | None:
        stem = re.sub(r"\.(tar\.\w+|zip|tar)$", "", asset.name)
        for name in (asset.name + ".sha512sum", stem + ".sha512sum", asset.name + ".sha256sum", stem + ".sha256sum"):
            match = next((a for a in self.assets if a.name == name), None)
            if match:
                return match
        return None


_token: str | None = None
_token_loaded = False
_token_lock = threading.Lock()


def token() -> str | None:
    global _token, _token_loaded
    with _token_lock:
        if _token_loaded:
            return _token
        _token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        if not _token and shutil.which("gh"):
            try:
                out = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=5)
                _token = out.stdout.strip() or None
            except (OSError, subprocess.SubprocessError):
                _token = None
        _token_loaded = True
        return _token


def api_get(path: str):
    req = urllib.request.Request(API + path, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
    })
    if tok := token():
        req.add_header("Authorization", f"Bearer {tok}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429) and e.headers.get("X-RateLimit-Remaining") == "0":
            raise GitHubError("GitHub API rate limit reached. Set GITHUB_TOKEN or log in with `gh auth login`.") from e
        if e.code == 404:
            raise GitHubError(f"Not found on GitHub: {path}") from e
        raise GitHubError(f"GitHub API error {e.code}: {e.reason}") from e
    except urllib.error.URLError as e:
        raise GitHubError(f"Network error: {e.reason}") from e


def _cached_releases(repo: str, per_page: int, max_age: float) -> list[dict]:
    cache = CACHE_DIR / (repo.lower().replace("/", "__") + ".json")
    age = time.time() - cache.stat().st_mtime if cache.exists() else None
    if age is not None and age < max_age:
        try:
            return json.loads(cache.read_text())
        except ValueError:
            pass
    try:
        data = api_get(f"/repos/{repo}/releases?per_page={per_page}")
    except GitHubError:
        if age is None or max_age == 0:
            raise
        return json.loads(cache.read_text())
    cache.parent.mkdir(parents=True, exist_ok=True)
    tmp = cache.with_name(f"{cache.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data))
    os.replace(tmp, cache)
    return data


def releases(repo: str, per_page: int = 30, max_age: float = CACHE_TTL) -> list[Release]:
    result = []
    for r in _cached_releases(repo, per_page, max_age):
        if r.get("draft"):
            continue
        result.append(Release(
            tag=r["tag_name"],
            name=r.get("name") or r["tag_name"],
            published=r.get("published_at") or "",
            prerelease=bool(r.get("prerelease")),
            url=r.get("html_url", ""),
            assets=[Asset(a["name"], a["browser_download_url"], a.get("size", 0)) for a in r.get("assets", [])],
        ))
    return result


def download(url: str, dest: Path, progress: Callable[[int, int], None] | None = None) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            while chunk := resp.read(CHUNK):
                out.write(chunk)
                done += len(chunk)
                if progress:
                    progress(done, total)
    except urllib.error.URLError as e:
        raise GitHubError(f"Download failed: {getattr(e, 'reason', e)}") from e


def fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode(errors="replace")
