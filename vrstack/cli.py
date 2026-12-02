import argparse
import os
import sys

from . import __version__
from .config import Config
from .github import GitHubError
from .installer import InstallError, Manager, version_key
from .profiles import Profile, inline_prefix, regenerate_wrappers, resolve, run_env, write_wrapper


def _progress(label: str):
    def report(done: int, total: int) -> None:
        if total:
            sys.stderr.write(f"\r{label}: {done * 100 // total:3d}% of {total / 1e6:.1f} MB")
        else:
            sys.stderr.write(f"\r{label}: {done / 1e6:.1f} MB")
        sys.stderr.flush()
    return report


def _profile(cfg: Config, name: str) -> Profile:
    for p in cfg.profiles:
        prof = Profile.from_dict(p)
        if name in (prof.name, prof.slug):
            return prof
    raise SystemExit(f"No profile named '{name}'. Available: {', '.join(p['name'] for p in cfg.profiles)}")


def cmd_list(m: Manager, args) -> None:
    if args.check:
        for c in m.components():
            try:
                m.fetch_releases(c, force=True)
            except GitHubError as e:
                print(f"{c.id}: {e}", file=sys.stderr)
    rows = [("ID", "ACTIVE", "LATEST", "INSTALLED")]
    for c in m.components():
        latest = m.latest(c)
        mark = " *" if args.check and m.update_available(c) else ""
        installed = ", ".join(sorted(m.installed(c), key=version_key))
        latest_id = c.version_id(latest.tag) if latest else ("?" if args.check else "-")
        rows.append((c.id + (" (fork)" if c.is_fork else ""), m.active(c) or "-", latest_id + mark,
                     installed or "-"))
    widths = [max(len(r[i]) for r in rows) for i in range(3)]
    for r in rows:
        print("  ".join(r[i].ljust(widths[i]) for i in range(3)) + "  " + r[3])
    if args.check and any(m.update_available(c) for c in m.components()):
        print("\n* update available (run `vrstack update`)")


def cmd_install(m: Manager, args) -> None:
    c = m.component(args.component)
    release = m.find_release(c, args.version)
    tag = m.install(c, release, _progress(f"{c.name} {release.tag}"), activate=not args.no_activate)
    print(f"\nInstalled {c.name} {tag}")


def cmd_update(m: Manager, args) -> None:
    comps = [m.component(i) for i in args.components] if args.components else m.components()
    for c in comps:
        if not args.components and not m.installed(c):
            continue
        try:
            tag = m.update(c, _progress(f"{c.name}"))
        except (GitHubError, InstallError) as e:
            print(f"{c.name}: {e}", file=sys.stderr)
            continue
        if tag:
            note = " (pinned, not activated)" if m.pinned(c) else ""
            print(f"\n{c.name}: installed {tag}{note}")
        else:
            print(f"{c.name}: up to date ({m.active(c)})")


def cmd_use(m: Manager, args) -> None:
    c = m.component(args.component)
    m.set_active(c, args.version)
    print(f"{c.name}: now using {args.version}")


def cmd_pin(m: Manager, args) -> None:
    c = m.component(args.component)
    m.set_pinned(c, not args.unpin)
    print(f"{c.name}: {'unpinned' if args.unpin else 'pinned to ' + str(m.active(c))}")


def cmd_remove(m: Manager, args) -> None:
    c = m.component(args.component)
    m.remove(c, args.version)
    print(f"Removed {c.name} {args.version}")


def cmd_source(m: Manager, args) -> None:
    c = m.component(args.component)
    if args.reset:
        c = m.reset_source(c.id)
    elif args.repo or args.asset:
        c = m.set_source(c.id, args.repo or c.repo, args.asset or c.asset)
    print(f"{c.name}: github.com/{c.repo}  pattern {c.asset}")
    if c.overridden:
        print(f"  default: github.com/{c.upstream_repo}  pattern {c.upstream_asset}")


def cmd_prefix(m: Manager, args) -> None:
    prof = _profile(m.config, args.profile)
    r = resolve(m, prof)
    for p in r.problems:
        print(f"warning: {p}", file=sys.stderr)
    print(write_wrapper(m, prof) if args.wrapper else inline_prefix(r, multiline=not args.one_line))


def cmd_run(m: Manager, args) -> None:
    prof = _profile(m.config, args.profile)
    cmd = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not cmd:
        raise SystemExit("Nothing to run. Usage: vrstack run PROFILE -- COMMAND [ARGS...]")
    env, argv = run_env(m, prof)
    full = argv + cmd
    os.execvpe(full[0], full, env)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="vrstack", description="Manage VR dependencies for Linux.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="show components and installed versions")
    p.add_argument("-c", "--check", action="store_true", help="also check GitHub for new releases")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("install", help="install a component (latest or a given version)")
    p.add_argument("component")
    p.add_argument("version", nargs="?")
    p.add_argument("--no-activate", action="store_true", help="install without switching to it")
    p.set_defaults(func=cmd_install)

    p = sub.add_parser("update", help="update installed components (or the named ones)")
    p.add_argument("components", nargs="*")
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("use", help="switch the active version of a component")
    p.add_argument("component")
    p.add_argument("version")
    p.set_defaults(func=cmd_use)

    p = sub.add_parser("pin", help="keep the active version when updating")
    p.add_argument("component")
    p.add_argument("--unpin", action="store_true")
    p.set_defaults(func=cmd_pin)

    p = sub.add_parser("remove", help="delete an installed version")
    p.add_argument("component")
    p.add_argument("version")
    p.set_defaults(func=cmd_remove)

    p = sub.add_parser("source", help="show or change the GitHub project a component is downloaded from")
    p.add_argument("component")
    p.add_argument("repo", nargs="?", help="owner/name, e.g. someone/xrizer")
    p.add_argument("--asset", help="regex selecting the release file")
    p.add_argument("--reset", action="store_true", help="go back to the default project")
    p.set_defaults(func=cmd_source)

    p = sub.add_parser("prefix", help="print the command prefix for a profile")
    p.add_argument("profile")
    p.add_argument("-w", "--wrapper", action="store_true", help="print the wrapper script path instead")
    p.add_argument("-1", "--one-line", action="store_true", help="print the prefix on a single line")
    p.set_defaults(func=cmd_prefix)

    p = sub.add_parser("run", help="run a command with a profile's environment")
    p.add_argument("profile")
    p.add_argument("command", nargs=argparse.REMAINDER)
    p.set_defaults(func=cmd_run)

    args = ap.parse_args(argv)
    m = Manager(Config.load())
    try:
        args.func(m, args)
    except (GitHubError, InstallError, KeyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        if args.cmd in ("install", "update", "use", "remove"):
            regenerate_wrappers(m)
    return 0
