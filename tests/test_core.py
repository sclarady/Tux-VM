"""Tests that don't need to boot anything."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tuxvm import core  # noqa: E402


def iso(folder, name, label):
    p = Path(folder) / name
    sector = bytearray(2048)
    sector[0:7] = b"\x01CD001\x01"
    sector[40:72] = label.encode().ljust(32)
    p.write_bytes(bytes(16 * 2048) + sector)
    return p


class CoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        os.environ["XDG_DATA_HOME"] = self.tmp.name

    def make(self, name="One", kind="linux", **kw):
        return core.Machine.create(name, kind, 1024, 1, kw.pop("disk", 8), **kw)

    def test_disc_detection(self):
        cases = [("Win11_25H2_English_x64.iso", "CCCOMA_X64FRE_EN-US_DV9", "win11", ""),
                 ("Win10_22H2_English_x64v1.iso", "CCCOMA_X64FRE_EN-US_DV9", "win10", ""),
                 ("linuxmint-22.3-cinnamon-64bit.iso", "Linux Mint 22.3", "linux", ""),
                 ("kubuntu-24.04-desktop-amd64.iso", "Kubuntu 24.04", "linux", ""),
                 ("Win11_Arm64.iso", "CCCOMA_A64FRE_EN-US_DV9", "win11", "ARM"),
                 ("en_windows_7_x64.iso", "GRMCPRXFRER_EN_DVD", "other", "")]
        for name, label, kind, warn in cases:
            got = core.inspect_iso(iso(self.tmp.name, name, label))
            self.assertEqual(got["os"], kind, name)
            self.assertEqual(bool(got["warning"]), bool(warn), name)
        bad = Path(self.tmp.name) / "x.iso"
        bad.write_text("<html>")
        self.assertIn("incomplete", core.inspect_iso(bad)["warning"])

    def test_create_list_delete(self):
        vm = self.make()
        self.assertEqual([m.name for m in core.all_machines()], ["One"])
        with self.assertRaises(core.VMError):
            self.make("one")
        self.assertEqual(vm.state(), "off")
        vm.delete()
        self.assertEqual(core.all_machines(), [])

    def test_settings_from_older_versions_still_load(self):
        vm = self.make()
        for key in ("tools_seen", "hide_tools_tip", "shared_folder"):
            del vm.cfg[key]
        vm.save()
        self.assertFalse(core.Machine(vm.dir).cfg["tools_seen"])
        self.assertFalse(vm.tools_connected())

    def test_graphics_card_choice(self):
        root = Path(self.tmp.name)
        drm, dev = root / "drm", root / "dri"
        dev.mkdir()

        def card(number, driver):
            (root / "drivers" / driver).mkdir(parents=True, exist_ok=True)
            (drm / f"renderD{number}" / "device").mkdir(parents=True)
            (drm / f"renderD{number}/device/driver").symlink_to(root / "drivers" / driver)
            (dev / f"renderD{number}").write_text("")
        self.assertIn("No suitable", core.graphics_card(drm, dev)[1])
        card(128, "nvidia")
        self.assertIn("NVIDIA", core.graphics_card(drm, dev)[1])
        card(129, "amdgpu")
        self.assertEqual(core.graphics_card(drm, dev), (str(dev / "renderD129"), ""))

    def test_graphics_card_only_when_asked(self):
        plain = " ".join(self.make().command())
        self.assertNotIn("gl=on", plain)
        shared = " ".join(self.make("Two").command("/dev/dri/renderD128"))
        self.assertIn("virtio-vga-gl", shared)
        self.assertIn("gl=on,rendernode=/dev/dri/renderD128", shared)

    def test_video_memory(self):
        win = self.make("W", "win11")
        self.assertIn("ram_size_mb=128,vram_size_mb=128", " ".join(win.command()))
        win.cfg["video_mb"] = 512
        self.assertIn("vgamem_mb=128,ram_size_mb=512", " ".join(win.command()))
        win.cfg["video_mb"] = 999                       # not a choice: use the default
        self.assertEqual(core.video_mb(win.cfg), 128)
        old = self.make("O", "other")
        old.cfg["video_mb"] = 64
        self.assertIn("VGA,vgamem_mb=64", " ".join(old.command()))
        self.assertIsNone(core.video_family(self.make().cfg))
        self.assertIn("dump-guest-core=off", " ".join(win.command()))

    def test_snapshot_folders_have_readable_names(self):
        vm = self.make()
        vm.take_snapshot("Before update / test")
        folder = vm.cfg["snapshots"][0]["folder"]
        self.assertTrue(folder.startswith("Before update _ test - "))
        self.assertTrue((vm.dir / "snapshots" / folder / "firmware.fd").exists())
        vm.take_snapshot("Before update / test")        # same minute: still separate
        self.assertEqual(len(list((vm.dir / "snapshots").iterdir())), 2)
        # A snapshot from an older version, in a folder named by its code
        old = vm.cfg["snapshots"][1]
        (vm.dir / "snapshots" / old["folder"]).rename(vm.dir / "snapshots" / old["tag"])
        del old["folder"]
        vm.save()
        vm = core.Machine(vm.dir)
        vm.name_snapshot_folders()
        self.assertNotIn(old["tag"], [p.name for p in (vm.dir / "snapshots").iterdir()])
        vm.restore_snapshot(old["tag"])
        for s in list(vm.cfg["snapshots"]):
            vm.delete_snapshot(s["tag"])
        self.assertEqual(list((vm.dir / "snapshots").iterdir()), [])

    def test_failed_create_leaves_nothing(self):
        with self.assertRaises(core.VMError):
            self.make(disk_folder="/nonexistent/place")
        self.assertEqual(list((core.data_dir() / "machines").iterdir()), [])

    def test_disk_elsewhere_is_removed_with_machine(self):
        other = Path(self.tmp.name) / "big, drive"
        other.mkdir()
        vm = self.make("A/B, C", disk_folder=other)
        self.assertEqual(len(list(other.iterdir())), 1)
        vm.delete()
        self.assertEqual(list(other.iterdir()), [])

    def test_snapshots_and_grow(self):
        vm = self.make()
        firmware = vm.dir / "firmware.fd"
        before = firmware.read_bytes()
        def disk_io(command):
            return core.run_tool(["qemu-io", "-f", "qcow2", "-c", command, str(vm.disk)])
        disk_io("write -P 0x11 0 64k")
        vm.take_snapshot("clean")
        tag = vm.cfg["snapshots"][0]["tag"]
        firmware.write_bytes(b"changed")
        disk_io("write -P 0x22 0 64k")
        vm.grow_disk(12)
        self.assertEqual(vm.disk_size_gb(), 12)
        vm.restore_snapshot(tag)
        self.assertEqual(firmware.read_bytes(), before)
        self.assertNotIn("verification failed", disk_io("read -P 0x11 0 64k"))
        vm.delete_snapshot(tag)
        self.assertEqual(core.Machine(vm.dir).cfg["snapshots"], [])


if __name__ == "__main__":
    unittest.main()
