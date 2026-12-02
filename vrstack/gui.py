import os
import subprocess
import sys
import threading

# GTK's default Vulkan renderer takes ~2 s to initialise on radv; GL is near-instant and plenty for this UI.
os.environ.setdefault("GSK_RENDERER", "ngl")

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from . import APP_ID, APP_NAME, __version__  # noqa: E402
from .components import CATEGORIES, Component  # noqa: E402
from .config import Config  # noqa: E402
from .installer import InstallError, Manager, version_key  # noqa: E402
from .profiles import (Profile, format_env, inline_prefix, parse_env, regenerate_wrappers,  # noqa: E402
                       resolve, wrapper_path, write_wrapper)


def idle(fn, *args):
    def call():
        fn(*args)
        return False
    GLib.idle_add(call)


def run_bg(fn, done=None, error=None):
    def worker():
        try:
            result = fn()
        except Exception as e:  # noqa: BLE001
            if error:
                idle(error, e)
            return
        if done:
            idle(done, result)
    threading.Thread(target=worker, daemon=True).start()


def esc(text: str) -> str:
    return GLib.markup_escape_text(str(text))


def icon_button(icon: str, tooltip: str, callback, *css) -> Gtk.Button:
    btn = Gtk.Button(icon_name=icon, tooltip_text=tooltip, valign=Gtk.Align.CENTER)
    for c in ("flat", *css):
        btn.add_css_class(c)
    btn.connect("clicked", lambda *_: callback())
    return btn


class ComponentRow(Adw.ExpanderRow):
    def __init__(self, win: "Window", comp: Component):
        super().__init__(title=esc(comp.name))
        self.win = win
        self.cid = comp.id
        self.busy = False
        self.checking = False
        self.error: str | None = None
        self.children: list[Gtk.Widget] = []

        self.progress = Gtk.ProgressBar(valign=Gtk.Align.CENTER, width_request=140, show_text=True, visible=False)
        self.action = Gtk.Button(valign=Gtk.Align.CENTER)
        self.action.connect("clicked", self.on_action)
        self.add_suffix(self.progress)
        if comp.launch:
            self.launch_btn = icon_button("media-playback-start-symbolic", f"Launch {comp.name}", self.on_launch)
            self.add_suffix(self.launch_btn)
        self.add_suffix(self.action)
        self.refresh()

    @property
    def m(self) -> Manager:
        return self.win.manager

    @property
    def comp(self) -> Component:
        return self.m.component(self.cid)

    def has_update(self) -> bool:
        return not self.busy and bool(self.m.installed(self.comp)) and self.m.update_available(self.comp)

    def refresh(self) -> None:
        m, c = self.m, self.comp
        installed = m.installed(c)
        active = m.active(c)
        latest = m.latest(c)

        parts = [f"Using {active}" if active else "Not installed"]
        if m.pinned(c) and active:
            parts[0] += " (pinned)"
        if latest:
            parts.append(f"latest {c.version_id(latest.tag)}")
        elif self.checking:
            parts.append("checking…")
        elif self.error:
            parts.append("update check failed")
        elif c.id in m.releases:
            parts.append(f"no releases in {c.repo} match the file pattern")
        if c.is_fork:
            parts.append(f"fork: {c.repo}")
        self.set_subtitle(esc(" · ".join(parts)))
        self.set_tooltip_text(self.error)

        self.progress.set_visible(self.busy)
        self.action.set_visible(not self.busy)
        for css in ("suggested-action", "flat"):
            self.action.remove_css_class(css)
        if not installed:
            self.action.set_label("Install")
            self.action.set_sensitive(latest is not None)
            self.action.add_css_class("suggested-action")
        elif latest and c.version_id(latest.tag) not in installed:
            self.action.set_label("Update")
            self.action.set_sensitive(True)
            self.action.add_css_class("suggested-action")
        else:
            self.action.set_label("Up to date" if latest else "Installed")
            self.action.set_sensitive(False)
            self.action.add_css_class("flat")
        if self.comp.launch:
            self.launch_btn.set_sensitive(active is not None and not self.busy)
        self._rebuild_children(installed, active)

    def _rebuild_children(self, installed: dict, active: str | None) -> None:
        for child in self.children:
            self.remove(child)
        self.children = []
        m, c = self.m, self.comp

        info = Adw.ActionRow(title=esc(c.description or c.name), subtitle=esc(f"github.com/{c.repo}"))
        info.add_suffix(Gtk.LinkButton(uri=f"https://github.com/{c.repo}/releases", label="Releases",
                                       valign=Gtk.Align.CENTER))
        self._add(info)
        self._add_source_rows(c)

        if installed:
            pin = Adw.SwitchRow(title="Pin active version",
                                subtitle="Updates still download, but this version stays in use")
            pin.set_active(m.pinned(c))
            pin.connect("notify::active", lambda row, _: self._set_pinned(row.get_active()))
            self._add(pin)

        group_leader = None
        for tag in sorted(installed, key=version_key, reverse=True):
            meta = installed[tag]
            row = Adw.ActionRow(title=esc(tag), subtitle=esc(meta["path"]))
            row.set_subtitle_lines(1)
            check = Gtk.CheckButton(valign=Gtk.Align.CENTER, tooltip_text="Use this version")
            if group_leader:
                check.set_group(group_leader)
            else:
                group_leader = check
            check.set_active(tag == active)
            check.connect("toggled", self._on_select, tag)
            row.add_prefix(check)
            row.set_activatable_widget(check)
            row.add_suffix(icon_button("folder-symbolic", "Open folder",
                                       lambda p=meta["path"]: self.win.open_uri(GLib.filename_to_uri(p))))
            row.add_suffix(icon_button("user-trash-symbolic", "Remove this version",
                                       lambda t=tag: self._confirm_remove(t)))
            self._add(row)

        others = [r for r in m.releases.get(c.id, []) if c.version_id(r.tag) not in installed]
        if others:
            combo = Adw.ComboRow(title="Install another version",
                                 model=Gtk.StringList.new([c.version_id(r.tag) for r in others]))
            combo.add_suffix(icon_button("folder-download-symbolic", "Download and install",
                                         lambda: self.install(others[combo.get_selected()], activate=False)))
            self._add(combo)

    def _add_source_rows(self, c: Component) -> None:
        repo = Adw.EntryRow(title="GitHub project (owner/name)", text=c.repo, show_apply_button=True)
        asset = Adw.EntryRow(title="Release file pattern (regex)", text=c.asset, show_apply_button=True)
        repo.connect("apply", lambda *_: self._apply_source(repo.get_text(), asset.get_text()))
        asset.connect("apply", lambda *_: self._apply_source(repo.get_text(), asset.get_text()))
        self._add(repo)
        self._add(asset)
        if c.overridden:
            reset = Adw.ActionRow(title="Custom source",
                                  subtitle=esc(f"Default: {c.upstream_repo} · {c.upstream_asset}"))
            reset.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
            btn = Gtk.Button(label="Reset to Default", valign=Gtk.Align.CENTER)
            btn.connect("clicked", lambda *_: self._apply_source(None, None))
            reset.add_suffix(btn)
            self._add(reset)

    def _apply_source(self, repo: str | None, asset: str | None) -> None:
        try:
            c = self.m.set_source(self.cid, repo, asset)
        except InstallError as e:
            self.win.toast(str(e))
            return
        self.win.toast(f"{c.name}: using {c.repo}" + (" (default)" if not c.overridden else ""))
        self.check()

    def _add(self, row: Gtk.Widget) -> None:
        self.add_row(row)
        self.children.append(row)

    def _set_pinned(self, value: bool) -> None:
        self.m.set_pinned(self.comp, value)
        self.refresh()

    def _on_select(self, check: Gtk.CheckButton, tag: str) -> None:
        if not check.get_active() or self.m.active(self.comp) == tag:
            return
        self.m.set_active(self.comp, tag)
        self.win.state_changed()
        self.win.toast(f"{self.comp.name}: now using {tag}")

    def check(self, force: bool = True) -> None:
        self.checking = True
        self.error = None
        self.refresh()
        run_bg(lambda: self.m.fetch_releases(self.comp, force=force), self._checked, self._check_failed)

    def _checked(self, _result) -> None:
        self.checking = False
        self.refresh()
        self.win.updates_changed()

    def _check_failed(self, e: Exception) -> None:
        self.checking = False
        self.error = str(e)
        self.refresh()
        self.win.updates_changed()

    def on_action(self, _btn) -> None:
        latest = self.m.latest(self.comp)
        if latest:
            self.install(latest, activate=not self.m.pinned(self.comp))

    def install(self, release, activate: bool = True) -> None:
        if self.busy:
            return
        self.busy = True
        self.progress.set_fraction(0)
        self.progress.set_text("Starting…")
        self.refresh()
        self.win.updates_changed()

        def progress(done, total):
            idle(self._set_progress, done, total)

        run_bg(lambda: self.m.install(self.comp, release, progress, activate),
               lambda tag: self._finished(f"{self.comp.name} {tag} installed"),
               lambda e: self._finished(f"{self.comp.name}: {e}"))

    def _set_progress(self, done: int, total: int) -> None:
        if total:
            self.progress.set_fraction(done / total)
            self.progress.set_text(f"{done / 1e6:.0f} / {total / 1e6:.0f} MB")
        else:
            self.progress.pulse()
            self.progress.set_text(f"{done / 1e6:.0f} MB")

    def _finished(self, message: str) -> None:
        self.busy = False
        self.win.state_changed()
        self.win.updates_changed()
        self.win.toast(message)

    def _confirm_remove(self, tag: str) -> None:
        path = self.m.installed(self.comp)[tag]["path"]
        body = f"This deletes {path}."
        if self.comp.is_proton:
            body += "\nSteam games configured to use this Proton version will stop working."
        dialog = Adw.AlertDialog(heading=f"Remove {self.comp.name} {tag}?", body=body)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("remove", "Remove")
        dialog.set_response_appearance("remove", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")
        dialog.connect("response", lambda _d, r: r == "remove" and self._remove(tag))
        dialog.present(self.win)

    def _remove(self, tag: str) -> None:
        self.busy = True
        self.progress.set_text("Removing…")
        self.refresh()
        run_bg(lambda: self.m.remove(self.comp, tag),
               lambda _: self._finished(f"Removed {self.comp.name} {tag}"),
               lambda e: self._finished(f"{self.comp.name}: {e}"))

    def on_launch(self) -> None:
        path = self.m.current_link(self.comp) / self.comp.launch
        try:
            subprocess.Popen([str(path)], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.win.toast(f"Started {self.comp.name}")
        except OSError as e:
            self.win.toast(f"Could not start {self.comp.name}: {e}")


class ComponentsPage(Adw.PreferencesPage):
    def __init__(self, win: "Window"):
        super().__init__()
        self.win = win
        self.rows: list[ComponentRow] = []
        self.groups: list[Adw.PreferencesGroup] = []
        self.rebuild()

    def rebuild(self) -> None:
        for g in self.groups:
            self.remove(g)
        self.groups, self.rows = [], []
        comps = self.win.manager.components()
        for cat in CATEGORIES + sorted({c.category for c in comps} - set(CATEGORIES)):
            members = [c for c in comps if c.category == cat]
            if not members:
                continue
            group = Adw.PreferencesGroup(title=esc(cat))
            for c in members:
                row = ComponentRow(self.win, c)
                group.add(row)
                self.rows.append(row)
            self.add(group)
            self.groups.append(group)

    def refresh(self) -> None:
        for row in self.rows:
            row.refresh()

    def check_all(self, force: bool = True) -> None:
        for row in self.rows:
            row.check(force)


class CommandRow(Adw.ActionRow):
    def __init__(self, win: "Window", title: str):
        super().__init__(title=title, subtitle_selectable=True)
        self.add_css_class("property")
        self.set_subtitle_lines(0)
        self.text = ""
        self.add_suffix(icon_button("edit-copy-symbolic", "Copy", lambda: win.copy(self.text)))

    def set_text(self, text: str) -> None:
        self.text = text
        self.set_subtitle(f"<tt>{esc(text)}</tt>")


class ProfilesPage(Adw.PreferencesPage):
    def __init__(self, win: "Window"):
        super().__init__()
        self.win = win
        self.index = 0
        self.groups: list[Adw.PreferencesGroup] = []

        select = Adw.PreferencesGroup(
            title="Launch Profile",
            description="Pick the components a game needs. The generated command goes in front of "
                        "the game's command, in a script or in Steam launch options.")
        self.selector = Adw.ComboRow(title="Profile")
        self.selector.connect("notify::selected", self._on_select)
        self.selector.add_suffix(icon_button("list-add-symbolic", "New profile", self._new_profile))
        self.selector.add_suffix(icon_button("user-trash-symbolic", "Delete profile", self._delete_profile))
        select.add(self.selector)
        self.add(select)

        out = Adw.PreferencesGroup(title="Command")
        self.problem_row = Adw.ActionRow(title="Missing components")
        self.problem_row.add_prefix(Gtk.Image(icon_name="dialog-warning-symbolic"))
        self.problem_row.add_css_class("warning")
        self.prefix_row = CommandRow(win, "Command prefix (put your command on the line after it)")
        self.wrapper_row = CommandRow(win, "Wrapper script")
        self.steam_row = CommandRow(win, "Steam launch options")
        for row in (self.problem_row, self.prefix_row, self.wrapper_row, self.steam_row):
            out.add(row)
        self.output_group = out
        self.add(out)
        self.reload()

    @property
    def profiles(self) -> list[dict]:
        return self.win.config.profiles

    @property
    def profile(self) -> Profile | None:
        if not self.profiles:
            return None
        return Profile.from_dict(self.profiles[self.index])

    def reload(self) -> None:
        self.index = min(self.index, max(len(self.profiles) - 1, 0))
        self.selector.set_model(Gtk.StringList.new([p["name"] for p in self.profiles]))
        self.selector.set_selected(self.index)
        self.rebuild()

    def _on_select(self, *_):
        sel = self.selector.get_selected()
        if sel != Gtk.INVALID_LIST_POSITION and sel != self.index:
            self.index = sel
            self.rebuild()

    def rebuild(self) -> None:
        for g in self.groups:
            self.remove(g)
        self.groups = []
        self.remove(self.output_group)
        prof = self.profile
        if prof is not None:
            self._build_editor(prof)
        self.add(self.output_group)
        self.output_group.set_visible(prof is not None)
        self.update_output()

    def _build_editor(self, prof: Profile) -> None:
        m = self.win.manager
        comps = [c for c in m.components() if c.contributes]

        group = Adw.PreferencesGroup(title="Components")
        protons = [c for c in comps if c.is_proton]
        names = ["None"] + [c.name for c in protons]
        proton = Adw.ComboRow(title="Proton", subtitle="Sets PROTONPATH (used by umu-launcher)",
                              model=Gtk.StringList.new(names))
        ids = [None] + [c.id for c in protons]
        proton.set_selected(ids.index(prof.proton) if prof.proton in ids else 0)
        proton.connect("notify::selected", lambda row, _: self._edit(proton=ids[row.get_selected()]))
        group.add(proton)

        for c in sorted((c for c in comps if not c.is_proton), key=lambda c: c.order):
            row = Adw.SwitchRow(title=esc(c.name), subtitle=esc(self._describe(c)))
            row.set_active(c.id in prof.components)
            row.connect("notify::active", self._toggle_component, c.id)
            group.add(row)
        self._add_group(group)

        opts = Adw.PreferencesGroup(title="Options")
        pinned = Adw.SwitchRow(
            title="Use exact version paths",
            subtitle="Off: the command uses 'current' links, so it keeps working after updates")
        pinned.set_active(prof.pinned_paths)
        pinned.connect("notify::active", lambda row, _: self._edit(pinned_paths=row.get_active()))
        opts.add(pinned)
        self._add_group(opts)

        env_group = Adw.PreferencesGroup(
            title="Extra Environment",
            description="KEY=VALUE pairs, separated by spaces or new lines, e.g. "
                        "WINEPREFIX=$HOME/Games/VRChat DRI_PRIME=1. Quote values that contain spaces. "
                        "In the wrapper script these are defaults you can still override.")
        view = Gtk.TextView(monospace=True, top_margin=8, bottom_margin=8, left_margin=10, right_margin=10,
                            wrap_mode=Gtk.WrapMode.CHAR)
        view.add_css_class("card")
        view.get_buffer().set_text(format_env(prof.env))
        view.get_buffer().connect("changed", self._env_changed)
        env_group.add(view)
        self._add_group(env_group)

    @staticmethod
    def _describe(c: Component) -> str:
        bits = [f"{k}" for k in c.env] + [w.replace("{path}/", "") for w in c.wrapper]
        return ", ".join(bits)

    def _add_group(self, group: Adw.PreferencesGroup) -> None:
        self.add(group)
        self.groups.append(group)

    def _toggle_component(self, row: Adw.SwitchRow, _pspec, cid: str) -> None:
        comps = [c for c in self.profile.components if c != cid]
        if row.get_active():
            comps.append(cid)
        self._edit(components=comps)

    def _env_changed(self, buf: Gtk.TextBuffer) -> None:
        self._edit(env=parse_env(buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)))

    def _edit(self, **changes) -> None:
        prof = self.profile
        for k, v in changes.items():
            setattr(prof, k, v)
        self.profiles[self.index] = prof.to_dict()
        self.win.config.save()
        self.update_output()

    def update_output(self) -> None:
        prof = self.profile
        if prof is None:
            return
        m = self.win.manager
        r = resolve(m, prof)
        path = write_wrapper(m, prof)
        self.problem_row.set_visible(bool(r.problems))
        self.problem_row.set_subtitle(esc("; ".join(r.problems)))
        self.prefix_row.set_text(inline_prefix(r))
        self.wrapper_row.set_text(str(path))
        self.steam_row.set_text(f"{path} %command%")

    def _new_profile(self) -> None:
        entry = Gtk.Entry(placeholder_text="e.g. beat-saber", activates_default=True)
        dialog = Adw.AlertDialog(heading="New Profile", extra_child=entry)
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("create", "Create")
        dialog.set_response_appearance("create", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("create")
        dialog.set_close_response("cancel")

        def on_response(_d, response):
            name = entry.get_text().strip()
            if response != "create" or not name:
                return
            if any(Profile.from_dict(p).slug == Profile(name).slug for p in self.profiles):
                self.win.toast(f"A profile named '{name}' already exists")
                return
            base = self.profile or Profile(name, ["xrizer"])
            self.profiles.append(Profile(name, list(base.components), base.proton, {}, base.pinned_paths).to_dict())
            self.win.config.save()
            self.index = len(self.profiles) - 1
            self.reload()

        dialog.connect("response", on_response)
        dialog.present(self.win)

    def _delete_profile(self) -> None:
        prof = self.profile
        if prof is None:
            return
        dialog = Adw.AlertDialog(heading=f"Delete profile '{prof.name}'?",
                                 body=f"Its wrapper script {wrapper_path(self.win.manager, prof)} will be removed.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("delete", "Delete")
        dialog.set_response_appearance("delete", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_close_response("cancel")

        def on_response(_d, response):
            if response != "delete":
                return
            del self.profiles[self.index]
            self.win.config.save()
            regenerate_wrappers(self.win.manager)
            self.reload()

        dialog.connect("response", on_response)
        dialog.present(self.win)


class Window(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title=APP_NAME, default_width=860, default_height=780)
        self.config = Config.load()
        self.manager = Manager(self.config)

        header = Adw.HeaderBar()
        self.stack = Adw.ViewStack()
        header.set_title_widget(Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE))

        refresh = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Check for updates")
        refresh.connect("clicked", lambda *_: self.components.check_all())
        header.pack_start(refresh)
        self.update_all = Gtk.Button(label="Update All", sensitive=False)
        self.update_all.add_css_class("suggested-action")
        self.update_all.connect("clicked", self.on_update_all)
        header.pack_start(self.update_all)

        menu = Gio.Menu()
        menu.append("Preferences", "app.preferences")
        menu.append(f"About {APP_NAME}", "app.about")
        header.pack_end(Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True))

        self.components = ComponentsPage(self)
        self.profiles = ProfilesPage(self)
        self.stack.add_titled_with_icon(self.components, "components", "Components", "view-list-symbolic")
        self.stack.add_titled_with_icon(self.profiles, "launch", "Launch Command", "system-run-symbolic")

        self.toasts = Adw.ToastOverlay(child=self.stack)
        view = Adw.ToolbarView(content=self.toasts)
        view.add_top_bar(header)
        self.set_content(view)
        self.components.check_all(force=False)

    def toast(self, message: str) -> None:
        self.toasts.add_toast(Adw.Toast(title=esc(message), timeout=4))

    def copy(self, text: str) -> None:
        self.get_clipboard().set(text)
        self.toast("Copied to clipboard")

    def open_uri(self, uri: str) -> None:
        Gtk.UriLauncher(uri=uri).launch(self, None, None, None)

    def state_changed(self) -> None:
        regenerate_wrappers(self.manager)
        self.components.refresh()
        self.profiles.update_output()

    def updates_changed(self) -> None:
        count = sum(row.has_update() for row in self.components.rows)
        self.update_all.set_sensitive(count > 0)
        self.update_all.set_label(f"Update All ({count})" if count else "Update All")

    def on_update_all(self, _btn) -> None:
        for row in self.components.rows:
            if row.has_update():
                row.on_action(None)

    def reload_manager(self) -> None:
        self.manager = Manager(self.config)
        regenerate_wrappers(self.manager)
        self.components.rebuild()
        self.profiles.reload()
        self.components.check_all(force=False)


class PreferencesDialog(Adw.PreferencesDialog):
    def __init__(self, win: Window):
        super().__init__(title="Preferences")
        self.win = win
        page = Adw.PreferencesPage()
        group = Adw.PreferencesGroup(title="Locations")
        self.root = Adw.EntryRow(title="Install folder", text=win.config.data["root"])
        self.compat = Adw.EntryRow(title="Proton folder (Steam compatibilitytools.d)",
                                   text=win.config.data["compat_dir"])
        group.add(self.root)
        group.add(self.compat)
        page.add(group)
        other = Adw.PreferencesGroup(title="Updates")
        self.pre = Adw.SwitchRow(title="Include pre-releases", active=win.config.prereleases)
        other.add(self.pre)
        page.add(other)
        self.add(page)
        self.connect("closed", self.on_closed)

    def on_closed(self, *_):
        data = self.win.config.data
        new = {"root": self.root.get_text().strip() or data["root"],
               "compat_dir": self.compat.get_text().strip() or data["compat_dir"],
               "prereleases": self.pre.get_active()}
        if any(data[k] != v for k, v in new.items()):
            data.update(new)
            self.win.config.save()
            self.win.reload_manager()


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self._action("preferences", lambda: PreferencesDialog(self.props.active_window).present(
            self.props.active_window))
        self._action("about", self.on_about)
        self._action("quit", self.quit)
        self.set_accels_for_action("app.quit", ["<Ctrl>q"])
        self.set_accels_for_action("app.preferences", ["<Ctrl>comma"])

    def _action(self, name: str, callback) -> None:
        action = Gio.SimpleAction.new(name, None)
        action.connect("activate", lambda *_: callback())
        self.add_action(action)

    def do_activate(self):
        win = self.props.active_window or Window(self)
        win.present()

    def on_about(self) -> None:
        Adw.AboutDialog(application_name=APP_NAME, version=__version__, application_icon="applications-games",
                        comments="Keeps the Linux VR stack (xrizer, Proton, umu, WayVR…) up to date "
                                 "and builds the command to launch games with it.",
                        ).present(self.props.active_window)


def main() -> int:
    return App().run(sys.argv[:1])
