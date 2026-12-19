# Tux VM

Run Windows and Linux in a window on your Linux PC. Pick an install disc, click Start, and Tux VM sets up the rest. It uses KVM, the virtualization built into Linux, with QEMU.

**This is a preview.** It has been used on Kubuntu to run Linux Mint 27 and Windows 11. Keep backups of anything important inside a machine.

![Windows 11 running in Tux VM](docs/assets/windows.png)

## Install

1. Download [tuxvm_0.4.0_amd64.deb](docs/downloads/tuxvm_0.4.0_amd64.deb).
2. Double-click it and choose Install, or run this in the folder that holds it:

   ```sh
   sudo apt install ./tuxvm_0.4.0_amd64.deb
   ```

It needs a 64-bit Intel or AMD PC with Ubuntu or Kubuntu 24.04 or newer, or Linux Mint 22 or newer. Virtualization must be turned on in the BIOS/UEFI settings.

## Use

1. Click **New machine** and choose an ISO file. **Download one** opens the official Windows and Linux pages.
2. Click **Start** and install the system as you would on a real PC.
3. Choose **More → Install guest tools** to add copy and paste.

## Good to know

- Closing a machine's window doesn't turn it off. Use **Shut down**.
- Logging out of your PC turns running machines off, so shut them down first.
- The folder `Tux VM Shared` in your home folder appears in new machines as **QEMU filesharing**.
- Don't run VirtualBox machines at the same time as Tux VM machines.
- For a smoother Linux machine, tick **Use this PC's graphics card (experimental)** in its Settings. It is meant for AMD and Intel graphics, and has been tested with an AMD Radeon RX 580. It isn't available with NVIDIA's own driver.
- Windows machines can't use your graphics card yet, so it isn't suited to 3D games.
- Machines are kept in `~/.local/share/tuxvm`. Uninstalling Tux VM leaves them there.
- Windows needs its own license from Microsoft.

## Build from source

Run `packaging/build-deb.sh` to make the .deb in `dist/` (needs `xorriso`). Run the tests with `python3 -m unittest discover tests` (needs `qemu-utils` and `ovmf`).

## Contact

Report problems in [Issues](https://github.com/sclarady/Tux-VM/issues) or email tuxsync@outlook.com.

## License

Copyright (C) 2026 Shawn M. Clarady. GPL-3.0 or later; see [LICENSE](LICENSE). No warranty.
