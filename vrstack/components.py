from dataclasses import dataclass, field

CATEGORIES = ["VR Runtime", "Proton", "Launchers & Wrappers", "Apps", "Custom"]


@dataclass
class Component:
    id: str
    name: str
    repo: str
    asset: str
    description: str = ""
    category: str = "Custom"
    kind: str = "archive"
    target: str = "root"
    filename: str | None = None
    executable: bool = False
    env: dict[str, str] = field(default_factory=dict)
    wrapper: list[str] = field(default_factory=list)
    order: int = 50
    launch: str | None = None
    adopt: str | None = None
    upstream_repo: str | None = None
    upstream_asset: str | None = None

    @property
    def is_fork(self) -> bool:
        return self.upstream_repo is not None and self.repo.lower() != self.upstream_repo.lower()

    @property
    def overridden(self) -> bool:
        return self.upstream_repo is not None

    def version_id(self, tag: str) -> str:
        return f"{self.repo.split('/')[0]}/{tag}" if self.is_fork else tag

    @property
    def is_proton(self) -> bool:
        return self.target == "compat"

    @property
    def contributes(self) -> bool:
        return bool(self.env or self.wrapper)

    @classmethod
    def from_dict(cls, data: dict) -> "Component":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in data.items() if k in known})


BUILTIN = [
    Component(
        id="xrizer",
        name="xrizer",
        repo="Supreeeme/xrizer",
        asset=r"^xrizer-v[\d.]+\.zip$",
        description="OpenVR to OpenXR translation layer (SteamVR replacement)",
        category="VR Runtime",
        env={"VR_OVERRIDE": "{path}", "PRESSURE_VESSEL_IMPORT_OPENXR_1_RUNTIMES": "1"},
        order=0,
    ),
    Component(
        id="ge-proton",
        name="GE-Proton",
        repo="GloriousEggroll/proton-ge-custom",
        asset=r"^GE-Proton(?!.*aarch64).*\.tar\.gz$",
        description="Proton fork with extra game fixes",
        category="Proton",
        target="compat",
        env={"PROTONPATH": "{path}"},
        order=1,
        adopt=r"^GE-Proton\d+-\d+(-x86_64)?$",
    ),
    Component(
        id="proton-rtsp",
        name="GE-Proton RTSP",
        repo="SpookySkeletons/proton-ge-rtsp",
        asset=r"\.tar\.gz$",
        description="GE-Proton with RTSP/video player fixes, recommended for VRChat",
        category="Proton",
        target="compat",
        env={"PROTONPATH": "{path}"},
        order=1,
        adopt=r"(?i)rtsp",
    ),
    Component(
        id="spout2pw",
        name="Spout2PW",
        repo="tasokait/spout2pw",
        asset=r"^spout2pw-bin-[\d.]+\.tar\.gz$",
        description="Spout2 to PipeWire video bridge",
        category="Launchers & Wrappers",
        wrapper=["{path}/spout2pw.sh"],
        order=10,
    ),
    Component(
        id="umu",
        name="umu-launcher",
        repo="Open-Wine-Components/umu-launcher",
        asset=r"^umu-launcher-[\d.]+-zipapp\.tar$",
        description="Run Windows games with Proton outside of Steam",
        category="Launchers & Wrappers",
        wrapper=["{path}/umu-run"],
        order=90,
    ),
    Component(
        id="wayvr",
        name="WayVR",
        repo="wlx-team/wayvr",
        asset=r"^WayVR-.*-x86_64\.AppImage$",
        description="Desktop overlay for OpenXR",
        category="Apps",
        kind="file",
        filename="WayVR.AppImage",
        executable=True,
        launch="WayVR.AppImage",
    ),
]
