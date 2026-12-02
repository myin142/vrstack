import copy
import hashlib
import io
import subprocess
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from vrstack import github, profiles
from vrstack.config import DEFAULTS, Config
from vrstack.installer import InstallError, Manager


def make_tar(path: Path, files: dict[str, bytes], mode="w:gz") -> None:
    with tarfile.open(path, mode) as tf:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(data))


def make_zip(path: Path, files: dict[str, bytes]) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)


def release(tag: str, *files: Path) -> github.Release:
    return github.Release(tag, tag, "", False, "", [github.Asset(f.name, f.as_uri(), f.stat().st_size) for f in files])


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.src = self.tmp / "src"
        self.src.mkdir()
        self.compat = self.tmp / "compat"
        self.compat.mkdir()
        data = copy.deepcopy(DEFAULTS)
        data.update(root=str(self.tmp / "root"), compat_dir=str(self.compat))
        self.config = Config(data, self.tmp / "config.json")
        self.releases: dict[str, list[github.Release]] = {}
        patcher = mock.patch.object(github, "releases", lambda repo, **_: self.releases.get(repo, []))
        patcher.start()
        self.addCleanup(patcher.stop)

    def manager(self) -> Manager:
        return Manager(self.config)


class ManagerTest(Base):
    def test_install_update_switch_remove_zip(self):
        for v in ("0.5", "0.6"):
            make_zip(self.src / f"xrizer-v{v}.zip", {f"xrizer-v{v}/bin/linux64/vrclient.so": b"so" + v.encode()})
        make_zip(self.src / "dependencies.zip", {"x": b""})
        self.releases["Supreeeme/xrizer"] = [release("v0.5", self.src / "xrizer-v0.5.zip", self.src / "dependencies.zip")]
        m = self.manager()
        c = m.component("xrizer")

        m.install(c, m.find_release(c, None))
        link = m.current_link(c)
        self.assertEqual((link / "bin/linux64/vrclient.so").read_bytes(), b"so0.5")
        self.assertEqual(m.active(c), "v0.5")

        self.releases["Supreeeme/xrizer"].insert(0, release("v0.6", self.src / "xrizer-v0.6.zip"))
        m.set_pinned(c, True)
        self.assertEqual(m.update(c), "v0.6")
        self.assertEqual(m.active(c), "v0.5", "pinned components keep their active version")
        self.assertIsNone(m.update(c))

        m.set_active(c, "v0.6")
        self.assertEqual((link / "bin/linux64/vrclient.so").read_bytes(), b"so0.6")
        m.remove(c, "v0.6")
        self.assertEqual(m.active(c), "v0.5")
        self.assertEqual((link / "bin/linux64/vrclient.so").read_bytes(), b"so0.5")
        self.assertEqual(list((m.root / ".cache").iterdir()), [])
        self.assertEqual(self.manager().active(c), "v0.5", "state persists")

    def test_tar_without_top_dir_and_file_kind(self):
        make_tar(self.src / "spout2pw-bin-0.4.5.tar.gz", {"spout2pw.sh": b"#!/bin/sh\nexec \"$@\"\n"})
        appimage = self.src / "WayVR-v26.8.0-x86_64.AppImage"
        appimage.write_bytes(b"ELF")
        self.releases["tasokait/spout2pw"] = [release("v0.4.5", self.src / "spout2pw-bin-0.4.5.tar.gz")]
        self.releases["wlx-team/wayvr"] = [release("v26.8.0", appimage)]
        m = self.manager()
        sp, wv = m.component("spout2pw"), m.component("wayvr")
        m.install(sp, m.find_release(sp, None))
        m.install(wv, m.find_release(wv, None))
        self.assertTrue((m.current_link(sp) / "spout2pw.sh").stat().st_mode & 0o100)
        exe = m.current_link(wv) / "WayVR.AppImage"
        self.assertEqual(exe.read_bytes(), b"ELF")
        self.assertTrue(exe.stat().st_mode & 0o100)

    def test_proton_checksum_and_compat_dir(self):
        tar = self.src / "GE-Proton11-16-x86_64.tar.gz"
        make_tar(tar, {"GE-Proton11-16-x86_64/proton": b"#!/bin/sh\n"})
        good = self.src / "GE-Proton11-16-x86_64.sha512sum"
        good.write_text(hashlib.sha512(tar.read_bytes()).hexdigest() + "  GE-Proton11-16-x86_64.tar.gz\n")
        self.releases["GloriousEggroll/proton-ge-custom"] = [release("GE-Proton11-16", tar, good)]
        m = self.manager()
        c = m.component("ge-proton")
        m.install(c, m.find_release(c, None))
        self.assertTrue((self.compat / "GE-Proton11-16-x86_64" / "proton").exists())
        self.assertEqual(m.current_link(c).resolve(), (self.compat / "GE-Proton11-16-x86_64").resolve())

        bad_tar = self.src / "GE-Proton11-17-x86_64.tar.gz"
        make_tar(bad_tar, {"GE-Proton11-17-x86_64/proton": b"x"})
        bad = self.src / "GE-Proton11-17-x86_64.sha512sum"
        bad.write_text("0" * 128 + "  x\n")
        with self.assertRaises(InstallError):
            m.install(c, release("GE-Proton11-17", bad_tar, bad))
        self.assertFalse((self.compat / "GE-Proton11-17-x86_64").exists())
        self.assertEqual([p.name for p in self.compat.iterdir()], ["GE-Proton11-16-x86_64"])

    def test_adopts_existing_protons(self):
        for name in ("GE-Proton10-34", "GE-Proton11-14-x86_64", "GE-Proton10-33-rtsp23-4",
                     "proton-rtsp-11.0-20260609-4", "UMU-Proton-10.0-4"):
            (self.compat / name).mkdir()
            (self.compat / name / "proton").write_text("")
        m = self.manager()
        self.assertEqual(sorted(m.installed(m.component("ge-proton"))), ["GE-Proton10-34", "GE-Proton11-14"])
        self.assertEqual(m.active(m.component("ge-proton")), "GE-Proton11-14")
        self.assertEqual(sorted(m.installed(m.component("proton-rtsp"))),
                         ["GE-Proton10-33-rtsp23-4", "proton-rtsp-11.0-20260609-4"])

    def test_fork_source_with_same_tags(self):
        make_zip(self.src / "xrizer-v0.6.zip", {"xrizer-v0.6/bin/lib.so": b"upstream"})
        fork_dir = self.src / "fork"
        fork_dir.mkdir()
        make_zip(fork_dir / "xrizer-fork-v0.6.zip", {"xrizer-v0.6/bin/lib.so": b"fork"})
        self.releases["Supreeeme/xrizer"] = [release("v0.6", self.src / "xrizer-v0.6.zip")]
        self.releases["someone/xrizer"] = [release("v0.6", fork_dir / "xrizer-fork-v0.6.zip")]
        m = self.manager()
        m.install(m.component("xrizer"), m.find_release(m.component("xrizer"), None))

        with self.assertRaises(InstallError):
            m.set_source("xrizer", "not a repo")
        with self.assertRaises(InstallError):
            m.set_source("xrizer", "someone/xrizer", "([")
        c = m.set_source("xrizer", "https://github.com/someone/xrizer/", r"^xrizer-fork-v[\d.]+\.zip$")
        self.assertTrue(c.is_fork)
        self.assertEqual(Config.load(self.config.path).sources["xrizer"]["repo"], "someone/xrizer")

        self.assertEqual(m.update(c), "someone/v0.6")
        self.assertEqual((m.current_link(c) / "bin/lib.so").read_bytes(), b"fork")
        self.assertEqual(sorted(m.installed(c)), ["someone/v0.6", "v0.6"])

        c = m.reset_source("xrizer")
        self.assertFalse(c.overridden)
        self.assertNotIn("xrizer", self.config.sources)
        m.fetch_releases(c)
        self.assertFalse(m.update_available(c))
        m.set_active(c, "v0.6")
        self.assertEqual((m.current_link(c) / "bin/lib.so").read_bytes(), b"upstream")

        c = m.set_source("xrizer", "Supreeeme/xrizer", r"^xrizer-v[\d.]+\.zip$")
        self.assertFalse(c.overridden, "setting the defaults explicitly clears the override")

    def test_remove_refuses_outside_paths(self):
        m = self.manager()
        c = m.component("umu")
        m._entry(c)["versions"]["x"] = {"path": str(self.tmp / "src"), "asset": None, "installed": ""}
        with self.assertRaises(InstallError):
            m.remove(c, "x")
        self.assertTrue((self.tmp / "src").exists())


class GitHubTest(unittest.TestCase):
    def test_token_loaded_once_for_concurrent_callers(self):
        import threading
        import time

        calls = []

        def slow_gh(*_a, **_k):
            calls.append(1)
            time.sleep(0.2)
            return subprocess.CompletedProcess([], 0, stdout="tok\n")

        results = []
        with mock.patch.object(github, "_token_loaded", False), mock.patch.object(github, "_token", None), \
                mock.patch.dict("os.environ", {}, clear=True), \
                mock.patch.object(github.shutil, "which", return_value="/usr/bin/gh"), \
                mock.patch.object(github.subprocess, "run", slow_gh):
            threads = [threading.Thread(target=lambda: results.append(github.token())) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(results, ["tok"] * 6)
        self.assertEqual(len(calls), 1)

    def test_release_cache(self):
        tmp = Path(tempfile.mkdtemp())
        payload = [{"tag_name": "v1", "assets": []}]
        with mock.patch.object(github, "CACHE_DIR", tmp), \
                mock.patch.object(github, "api_get", return_value=payload) as api:
            self.assertEqual(github.releases("o/r")[0].tag, "v1")
            github.releases("o/r")
            self.assertEqual(api.call_count, 1, "second call served from cache")
            github.releases("o/r", max_age=0)
            self.assertEqual(api.call_count, 2, "forced refresh bypasses cache")
            api.side_effect = github.GitHubError("rate limit")
            with mock.patch.object(github.time, "time", return_value=10**12):
                self.assertEqual(github.releases("o/r")[0].tag, "v1", "stale cache used when GitHub fails")
            with self.assertRaises(github.GitHubError):
                github.releases("o/r", max_age=0)


class ProfileTest(Base):
    def test_prefix_and_wrapper_run(self):
        make_tar(self.src / "spout2pw-bin-0.4.5.tar.gz", {"spout2pw.sh": b'#!/bin/sh\nexport SPOUT=1\nexec "$@"\n'})
        make_tar(self.src / "umu-launcher-1.4.4-zipapp.tar",
                 {"umu/umu-run": b'#!/bin/sh\necho "$PROTONPATH|$VR_OVERRIDE|$SPOUT|$WINEPREFIX|$*"\n'}, mode="w")
        make_zip(self.src / "xrizer-v0.6.zip", {"xrizer-v0.6/bin/version.txt": b""})
        (self.compat / "proton-rtsp-11.0-20260609-4").mkdir()
        (self.compat / "proton-rtsp-11.0-20260609-4" / "proton").write_text("")
        self.releases.update({
            "tasokait/spout2pw": [release("v0.4.5", self.src / "spout2pw-bin-0.4.5.tar.gz")],
            "Open-Wine-Components/umu-launcher": [release("1.4.4", self.src / "umu-launcher-1.4.4-zipapp.tar")],
            "Supreeeme/xrizer": [release("v0.6", self.src / "xrizer-v0.6.zip")],
        })
        m = self.manager()
        for cid in ("spout2pw", "umu", "xrizer"):
            c = m.component(cid)
            m.install(c, m.find_release(c, None))

        prof = profiles.Profile("VRChat", ["umu", "xrizer", "spout2pw"], "proton-rtsp",
                                {"WINEPREFIX": "$HOME/Games/VRC"})
        r = profiles.resolve(m, prof)
        self.assertEqual(r.problems, [])
        self.assertEqual([Path(a).name for a in r.argv], ["spout2pw.sh", "umu-run"])
        self.assertTrue(r.env["PROTONPATH"].endswith("proton-rtsp/current"))
        prefix = profiles.inline_prefix(r, multiline=False)
        self.assertIn('WINEPREFIX="$HOME/Games/VRC"', prefix)
        self.assertIn("PRESSURE_VESSEL_IMPORT_OPENXR_1_RUNTIMES=1", prefix)

        wrapper = profiles.write_wrapper(m, prof)
        self.assertEqual(wrapper.name, "vrstack-vrchat")
        out = subprocess.run([str(wrapper), "launch.exe", "-x"], capture_output=True, text=True, check=True,
                             env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home())}).stdout.strip()
        proton, vr, spout, prefix_dir, args = out.split("|")
        self.assertTrue(proton.endswith("proton-rtsp/current"))
        self.assertTrue(vr.endswith("xrizer/current"))
        self.assertEqual((spout, args), ("1", "launch.exe -x"))
        self.assertEqual(prefix_dir, str(Path.home() / "Games/VRC"))

        out = subprocess.run(["sh", "-c", f'eval "WINEPREFIX=/custom {prefix} launch.exe"'], capture_output=True,
                             text=True, check=True).stdout
        self.assertIn("|/custom|", subprocess.run([str(wrapper), "a"], capture_output=True, text=True,
                                                  env={"PATH": "/usr/bin:/bin", "WINEPREFIX": "/custom",
                                                       "HOME": str(Path.home())}).stdout)
        self.assertIn("launch.exe", out)

        multi = profiles.inline_prefix(r)
        self.assertEqual(len(multi.splitlines()), 6)
        self.assertTrue(multi.endswith(" \\"))
        script = f"{multi}\n    launch.exe -x\n"
        out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout
        self.assertTrue(out.strip().endswith(f"|1|{Path.home()}/Games/VRC|launch.exe -x"), out)

    def test_missing_components_reported(self):
        m = self.manager()
        r = profiles.resolve(m, profiles.Profile("x", ["xrizer"], "ge-proton"))
        self.assertEqual(len(r.problems), 2)

    def test_parse_env(self):
        self.assertEqual(profiles.parse_env("WINEPREFIX=$HOME/Games/VRC-New DRI_PRIME=1"),
                         {"WINEPREFIX": "$HOME/Games/VRC-New", "DRI_PRIME": "1"})
        env = profiles.parse_env('A="x y"\n# comment\nB=2 # trailing\nnot-a-var=1 junk\nC=')
        self.assertEqual(env, {"A": "x y", "B": "2", "C": ""})
        self.assertEqual(profiles.parse_env('A="unterminated'), {"A": '"unterminated'})
        self.assertEqual(profiles.parse_env(profiles.format_env(env)), env)
        self.assertEqual(profiles.format_env({"W": "$HOME/x", "A": "x y"}), "W=$HOME/x\nA='x y'")

    def test_shell_quote(self):
        home = str(Path.home())
        self.assertEqual(profiles.shell_quote(home + "/a b/c"), '"$HOME"\'/a b/c\'')
        self.assertEqual(profiles.shell_quote(home + "/a/b"), '"$HOME/a/b"')
        self.assertEqual(profiles.shell_quote("/opt/x y"), "'/opt/x y'")


if __name__ == "__main__":
    unittest.main()
