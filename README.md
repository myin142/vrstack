# VR Stack

A GTK4/libadwaita desktop app (plus CLI) that downloads, updates and switches versions of the
Linux VR dependencies from their GitHub releases, and generates a command prefix to launch games with them.

| Component      | Source                               | Used in launch command as            |
|----------------|--------------------------------------|--------------------------------------|
| xrizer         | Supreeeme/xrizer                     | `VR_OVERRIDE`, `PRESSURE_VESSEL_IMPORT_OPENXR_1_RUNTIMES=1` |
| GE-Proton      | GloriousEggroll/proton-ge-custom     | `PROTONPATH`                         |
| GE-Proton RTSP | SpookySkeletons/proton-ge-rtsp       | `PROTONPATH`                         |
| Spout2PW       | tasokait/spout2pw                    | wrapper `spout2pw.sh`                |
| umu-launcher   | Open-Wine-Components/umu-launcher    | wrapper `umu-run`                    |
| WayVR          | wlx-team/wayvr                       | standalone app (Launch button)       |

## Install

No dependencies beyond Python 3.11+, GTK4, libadwaita and PyGObject.

```sh
./install.sh        # links ~/.local/bin/vrstack and adds a "VR Stack" desktop entry
vrstack             # opens the GUI
```

## Layout

```
~/.local/share/vrstack/            (install folder, configurable in Preferences)
  xrizer/v0.6/  xrizer/current -> v0.6
  umu/1.4.4/    umu/current    -> 1.4.4
  ge-proton/current -> ~/.steam/steam/compatibilitytools.d/GE-Proton11-16-x86_64
  bin/vrstack-<profile>            generated wrapper scripts
  state.json
```

Protons are installed into Steam's `compatibilitytools.d`, so Steam can use them too. Protons already in
that folder are detected automatically. Updating keeps old versions so you can roll back. **Pin** a component
to keep using its current version even when an update is downloaded.

## Launch command

A profile picks the Proton and the components a game needs, and produces:

* **Command prefix**: `VR_OVERRIDE=… PROTONPATH=… …/spout2pw.sh …/umu-run`, which goes in front of your command
* **Wrapper script**: `~/.local/share/vrstack/bin/vrstack-<profile> <command>`
* **Steam launch options**: `…/vrstack-<profile> %command%`

By default these use the `current` links, so they keep working after updates.
Variables from *Extra Environment* (e.g. `WINEPREFIX`) are defaults in the wrapper; an already-set
variable takes precedence.

## CLI

```sh
vrstack list --check            # installed / active / latest
vrstack update                  # update everything installed (pinned ones download but stay inactive)
vrstack install xrizer v0.5     # specific version
vrstack use umu 1.4.3           # switch active version
vrstack pin umu [--unpin]
vrstack remove xrizer v0.5
vrstack prefix vrchat [-w]      # print the prefix (or wrapper path)
vrstack run vrchat -- launch.exe
```

GitHub API calls use `GITHUB_TOKEN`/`GH_TOKEN` or `gh auth token` if available (avoids the 60 req/h limit).

## Using a fork

Expand a component and edit **GitHub project** (`owner/name`) and, if the fork names its files differently,
**Release file pattern** (a regex matched against release file names). Press the check mark to apply;
**Reset to Default** goes back to upstream. From the CLI:

```sh
vrstack source xrizer someone/xrizer --asset '\.zip$'
vrstack source xrizer --reset
```

Fork versions are stored as `owner/tag` (e.g. `someone/v0.6`), so they sit next to upstream versions with the
same tag and you can switch between them. Overrides are saved under `sources` in the config file.

## Custom components

Add entries to `custom_components` in `~/.config/vrstack/config.json` using the same fields as
`vrstack/components.py`, e.g.:

```json
{"id": "yt-dlp-stub", "name": "yt-dlp stub", "repo": "FurDra64/yt-dlp-stub",
 "asset": "^yt-dlp\\.exe$", "kind": "file", "category": "Custom"}
```

## Tests

```sh
python3 -m unittest discover -s tests -t .
```
