#!/bin/bash
# Builds dist/tuxvm_<version>_amd64.deb
set -euo pipefail
cd "$(dirname "$0")/.."
version=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' tuxvm/__init__.py)
root=$(mktemp -d); trap 'rm -rf "$root"' EXIT; chmod 755 "$root"
install -d "$root"/{DEBIAN,usr/bin,usr/lib/tuxvm/tuxvm,usr/share/applications,usr/share/icons/hicolor/scalable/apps,usr/share/doc/tuxvm}
install -m644 tuxvm/*.py tuxvm/tuxvm.png "$root/usr/lib/tuxvm/tuxvm/"
packaging/build-guest-tools.sh "$version" "$root/usr/lib/tuxvm/tuxvm/guest-tools.iso"
install -m644 tuxvm/tuxvm.svg "$root/usr/share/icons/hicolor/scalable/apps/tuxvm.svg"
install -m644 packaging/tuxvm.desktop "$root/usr/share/applications/"
install -m644 README.md "$root/usr/share/doc/tuxvm/"
install -m644 packaging/copyright "$root/usr/share/doc/tuxvm/copyright"
cat > "$root/usr/bin/tuxvm" <<'X'
#!/bin/sh
export PYTHONPATH=/usr/lib/tuxvm PYTHONDONTWRITEBYTECODE=1
exec /usr/bin/python3 -P -m tuxvm "$@"
X
chmod 755 "$root/usr/bin/tuxvm"
cat > "$root/DEBIAN/control" <<X
Package: tuxvm
Version: $version
Architecture: amd64
Maintainer: Shawn M. Clarady <tuxsync@outlook.com>
Section: otherosfs
Priority: optional
Installed-Size: $(du -sk "$root/usr" | cut -f1)
Depends: python3 (>= 3.11), python3-pyqt6, qemu-system-x86 (>= 1:8.0), qemu-system-modules-spice, qemu-utils, ovmf, swtpm, virt-viewer
Recommends: pkexec, ca-certificates, qemu-system-modules-opengl, spice-client-glib-usb-acl-helper
Description: simple virtual machines for Windows and Linux
 Create and run Windows and Linux virtual machines in a few clicks, using the
 virtualization built into Linux (KVM) and QEMU. Sets up UEFI, Secure Boot and
 a virtual TPM for Windows 11, with snapshots and USB devices.
X
mkdir -p dist
dpkg-deb --root-owner-group -b "$root" "dist/tuxvm_${version}_amd64.deb"
