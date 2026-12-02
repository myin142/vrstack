#!/bin/sh
set -e
here="$(dirname "$(realpath "$0")")"
bindir="${XDG_BIN_HOME:-$HOME/.local/bin}"
appdir="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$bindir" "$appdir"
ln -sf "$here/bin/vrstack" "$bindir/vrstack"
sed "s|@BIN@|$here/bin/vrstack|" "$here/data/io.github.vrstack.VRStack.desktop" > "$appdir/io.github.vrstack.VRStack.desktop"
command -v update-desktop-database >/dev/null && update-desktop-database "$appdir" || true
echo "Installed: $bindir/vrstack and desktop entry 'VR Stack'"
