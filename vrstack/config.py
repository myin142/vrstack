import copy
import json
import os
from pathlib import Path

HOME = Path.home()
CONFIG_FILE = Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config")) / "vrstack" / "config.json"
DEFAULT_ROOT = Path(os.environ.get("XDG_DATA_HOME", HOME / ".local" / "share")) / "vrstack"
DEFAULT_COMPAT = HOME / ".steam" / "steam" / "compatibilitytools.d"

DEFAULTS = {
    "root": str(DEFAULT_ROOT),
    "compat_dir": str(DEFAULT_COMPAT),
    "prereleases": False,
    "profiles": [
        {
            "name": "vrchat",
            "components": ["xrizer", "spout2pw", "umu"],
            "proton": "proton-rtsp",
            "env": {},
            "pinned_paths": False,
        }
    ],
    "custom_components": [],
    "sources": {},
}


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    os.replace(tmp, path)


class Config:
    def __init__(self, data: dict, path: Path):
        self.data = data
        self.path = path

    @classmethod
    def load(cls, path: Path | None = None) -> "Config":
        path = path or Path(os.environ.get("VRSTACK_CONFIG", CONFIG_FILE))
        data = copy.deepcopy(DEFAULTS)
        if path.exists():
            data.update(json.loads(path.read_text()))
        return cls(data, path)

    def save(self) -> None:
        write_json(self.path, self.data)

    @property
    def root(self) -> Path:
        return Path(self.data["root"]).expanduser()

    @property
    def compat_dir(self) -> Path:
        return Path(self.data["compat_dir"]).expanduser()

    @property
    def prereleases(self) -> bool:
        return bool(self.data["prereleases"])

    @property
    def profiles(self) -> list[dict]:
        return self.data["profiles"]

    @property
    def custom_components(self) -> list[dict]:
        return self.data["custom_components"]

    @property
    def sources(self) -> dict[str, dict]:
        return self.data["sources"]
