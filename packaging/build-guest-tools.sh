#!/bin/bash
# Usage: build-guest-tools.sh <version> <output.iso>
# Builds the disc that adds copy and paste to Debian-family Linux machines.
set -euo pipefail
version=$1 out=$2
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT; chmod 755 "$work"
mkdir -p "$work"/{pkg/DEBIAN,pkg/usr/share/doc/tuxvm-guest-tools,disc}
install -m644 "$(dirname "$0")/copyright" "$work/pkg/usr/share/doc/tuxvm-guest-tools/copyright"
cat > "$work/pkg/DEBIAN/control" <<X
Package: tuxvm-guest-tools
Version: $version
Architecture: all
Maintainer: Shawn M. Clarady <tuxsync@outlook.com>
Section: utils
Priority: optional
Depends: spice-vdagent
Description: copy, paste and file dropping for Tux VM machines
 Install this inside a Linux machine running in Tux VM, then restart the
 machine. Copy and paste, dragging files in and screen resizing then work.
X
dpkg-deb --root-owner-group -b "$work/pkg" "$work/disc/tuxvm-guest-tools.deb" >/dev/null
cat > "$work/disc/Read me.txt" <<'X'
Double-click tuxvm-guest-tools.deb, install it, then restart this machine.

Copy and paste between this machine and your computer will then work, and so
will dragging files into its window. You need to be online to install it.

Not Mint, Ubuntu or Debian? Install the package "spice-vdagent" instead.
X
xorriso -as mkisofs -quiet -R -J -V "Tux VM Tools" -o "$out" "$work/disc" 2>/dev/null
chmod 644 "$out"
