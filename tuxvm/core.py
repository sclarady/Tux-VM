# SPDX-License-Identifier: GPL-3.0-or-later
"""Tux VM engine: stores machines and drives QEMU. Contains no GUI code."""
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import time
import urllib.parse
import uuid
from pathlib import Path

OVMF = Path("/usr/share/OVMF")
GB = 1024 ** 3

OS_TYPES = {
    "win11": "Windows 11",
    "win10": "Windows 10",
    "linux": "Linux",
    "other": "Other / older system",
}


class VMError(Exception):
    """A problem worth showing to the user, in plain words."""


def data_dir():
    base = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share"
    return Path(base) / "tuxvm"


# ---------------------------------------------------------------- this computer

def host_memory_mb():
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 1024 ** 2


def host_free_memory_mb():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) // 1024
    return host_memory_mb()


def default_share():
    return Path.home() / "Tux VM Shared"


def tools_disc():
    """The guest tools disc for Linux machines, installed with the app."""
    disc = Path(__file__).resolve().parent / "guest-tools.iso"
    if not disc.exists():
        raise VMError("The guest tools disc is missing. Reinstall Tux VM to fix this.")
    return disc


def slow_mode():
    """Software emulation, for testing on computers without KVM. Very slow."""
    return os.environ.get("TUXVM_SLOW") == "1"


def host_problem():
    """Return (code, message) if machines can't run here, or None if all is well."""
    if slow_mode():
        return None
    if not os.path.exists("/dev/kvm"):
        flags = Path("/proc/cpuinfo").read_text()
        if not re.search(r"\b(vmx|svm)\b", flags):
            return ("bios", "Virtualization is turned off, or this processor doesn't "
                    "support it.\n\nRestart the computer, open the BIOS/UEFI settings and "
                    "turn on “Intel VT-x”, “AMD-V” or “SVM Mode”, then try again.")
        return ("module", "The Linux virtualization module (KVM) isn't loaded. Restart the "
                "computer. If this message comes back, check that virtualization is turned "
                "on in the BIOS/UEFI settings.")
    if not os.access("/dev/kvm", os.R_OK | os.W_OK):
        return ("access", "Your user account isn't allowed to run virtual machines yet.")
    return None


def graphics_card(drm=Path("/sys/class/drm"), dev=Path("/dev/dri")):
    """(render device, "") for a card machines can share, or (None, why not)."""
    nvidia = blocked = False
    for node in sorted(drm.glob("renderD*")):
        driver = (node / "device" / "driver").resolve().name
        if driver == "nvidia":                          # its driver can't share this way
            nvidia = True
        elif not os.access(dev / node.name, os.R_OK | os.W_OK):
            blocked = True
        else:
            return str(dev / node.name), ""
    if blocked:
        return None, "Your account isn't allowed to use the graphics card."
    if nvidia:
        return None, "NVIDIA's own driver doesn't support this."
    return None, "No suitable graphics card was found."


# Video memory choices (MB) and the largest screen each is enough for.
VIDEO_SIZES = {"windows": [(64, "1920 × 1080 (Full HD)"), (128, "2560 × 1440"),
                           (256, "3840 × 2160 (4K)"), (512, "5120 × 2880 (5K)")],
               "other": [(16, "1280 × 1024"), (32, "1920 × 1080 (Full HD)"),
                         (64, "2560 × 1440"), (128, "3840 × 2160 (4K)")]}
VIDEO_DEFAULT = {"windows": 128, "other": 32}


def video_family(cfg):
    """'windows', 'other', or None when the machine sizes its own video memory."""
    if cfg["os"] == "linux":
        return None
    return "other" if cfg["os"] == "other" else "windows"


def video_mb(cfg):
    family = video_family(cfg)
    sizes = [mb for mb, _ in VIDEO_SIZES[family]] if family else []
    return cfg.get("video_mb") if cfg.get("video_mb") in sizes else VIDEO_DEFAULT.get(family, 0)


def readable(text):
    """Text that is safe and easy to read as a file or folder name."""
    return re.sub(r"[^\w .()-]+", "_", text).strip(" ._") or "Snapshot"


def recommended(os_type):
    """(memory MB, processor cores, disk GB) that suit this computer and system."""
    host = host_memory_mb()
    cpus = os.cpu_count() or 2
    want, low, disk = {"win11": (8192, 4096, 80), "win10": (6144, 4096, 64),
                       "linux": (4096, 2048, 40), "other": (2048, 1024, 32)}[os_type]
    memory = max(low, min(want, host // 2)) // 512 * 512
    least = min(2, cpus) if os_type.startswith("win") else 1     # Windows 11 needs two
    return memory, max(least, min(4, cpus // 2)), disk


# ---------------------------------------------------------------- install discs

def inspect_iso(path):
    """Guess what an ISO installs. Returns {os, label, warning}."""
    path = Path(path)
    try:
        with open(path, "rb") as f:
            f.seek(16 * 2048)
            sector = f.read(2048)
    except OSError as e:
        raise VMError(f"Can't read that file: {e.strerror}") from e
    is_iso = sector[1:6] == b"CD001"
    label = sector[40:72].decode("ascii", "replace").strip(" \0") if is_iso else ""
    text = f"{path.name} {label}".lower()
    warning = ""
    if not is_iso:
        warning = ("This doesn't look like an install disc (ISO). The download may be "
                   "incomplete.")
    elif re.search(r"aarch64|arm64|_a64fre|a64fre", text):
        warning = ("This disc is for ARM computers and won't start here. Download the "
                   "64-bit (x64 / amd64) version instead.")
    if re.search(r"cccoma|windows|win[ _-]?1[01]|^sss_x64|x64fre", text):
        kind = "win10" if re.search(r"win(dows)?[ _-]?10", text) else "win11"
    elif re.search(r"windows|win[ _-]?(7|8|xp)|freedos|reactos", text):
        kind = "other"
    else:
        kind = "linux"
    if re.search(r"win(dows)?[ _-]?(7|8|xp|vista)", text):
        kind = "other"
    return {"os": kind, "label": label, "warning": warning}


# ---------------------------------------------------------------- talking to QEMU

def qmp(sock_path, *commands, timeout=3):
    """Send commands to a running machine and return the last reply."""
    result = None
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(timeout)
        s.connect(str(sock_path))
        f = s.makefile("rw", encoding="utf-8")
        f.readline()                                    # greeting
        for name, args in (("qmp_capabilities", {}),) + commands:
            f.write(json.dumps({"execute": name, "arguments": args}) + "\n")
            f.flush()
            while True:
                line = f.readline()
                if not line:
                    raise OSError("machine closed the connection")
                reply = json.loads(line)
                if "error" in reply:
                    raise VMError(reply["error"].get("desc", "The machine refused that."))
                if "return" in reply:
                    result = reply["return"]
                    break
    return result


def run_tool(args):
    try:
        r = subprocess.run(args, capture_output=True, text=True)
    except FileNotFoundError as e:
        raise VMError(f"“{args[0]}” is missing. Reinstall Tux VM to fix this.") from e
    if r.returncode:
        raise VMError(r.stderr.strip() or f"{args[0]} failed")
    return r.stdout


def explain(log):
    """Turn a QEMU start-up failure into something a person can act on."""
    low = log.lower()
    if "kvm" in low and "busy" in low:
        return ("Another virtual machine program (usually VirtualBox) is using the "
                "processor's virtualization. Shut down its machines, then try again.")
    if "kvm" in low and ("permission denied" in low or "could not access" in low):
        problem = host_problem()
        return problem[1] if problem else "Linux's virtualization (KVM) isn't available."
    if "cannot allocate memory" in low or "cannot set up guest memory" in low:
        return ("There isn't enough free memory. Close some programs, or lower this "
                "machine's memory in Settings.")
    if 'get "write" lock' in low or 'get shared "write" lock' in low:
        return "This machine's disk is already in use by another running machine."
    tail = "\n".join(log.strip().splitlines()[-4:])
    return f"The machine didn't start.\n\n{tail}" if tail else "The machine didn't start."


def comma(text):
    return str(text).replace(",", ",,")                 # QEMU's way to escape commas


# ---------------------------------------------------------------- machines

def linux_guest(cfg):
    return cfg["os"] == "linux"


class Machine:
    DEFAULTS = {"name": "", "os": "linux", "memory_mb": 4096, "cpus": 2, "disk": "",
                "cdrom": "", "boot_disc": False, "network": True, "shared_folder": "",
                "video_mb": 0, "graphics_card": False, "graphics_on": False, "tools_seen": False, "hide_tools_tip": False, "snapshots": []}

    def __init__(self, folder):
        self.dir = Path(folder)
        self.cfg = dict(self.DEFAULTS)
        self.cfg.update(json.loads((self.dir / "machine.json").read_text()))
        self.qmp_sock = self.dir / "qmp.sock"
        self.spice_sock = self.dir / "screen.sock"
        self.tpm_sock = self.dir / "tpm.sock"
        self.log = self.dir / "machine.log"
        self.graphics_problem = ""
        self.proc = None

    id = property(lambda self: self.dir.name)
    uuid = property(lambda self: str(uuid.uuid5(uuid.NAMESPACE_OID, "tuxvm-" + self.id)))
    name = property(lambda self: self.cfg["name"])
    disk = property(lambda self: Path(self.cfg["disk"]))
    uefi = property(lambda self: self.cfg["os"] != "other")
    windows = property(lambda self: self.cfg["os"] in ("win10", "win11"))

    @classmethod
    def create(cls, name, os_type, memory_mb, cpus, disk_gb, iso="", disk_folder=None,
               shared_folder=""):
        name = name.strip()
        if not name:
            raise VMError("Give the machine a name.")
        if any(m.name.lower() == name.lower() for m in all_machines()):
            raise VMError(f"You already have a machine called “{name}”.")
        mid = uuid.uuid4().hex[:8]
        folder = data_dir() / "machines" / mid
        folder.mkdir(parents=True, mode=0o700)
        if disk_folder:
            safe = re.sub(r"[^\w .-]+", "_", name).strip(" .") or "machine"
            disk = Path(disk_folder) / f"{safe}-{mid}.qcow2"
        else:
            disk = folder / "disk.qcow2"
        try:
            run_tool(["qemu-img", "create", "-q", "-f", "qcow2", str(disk), f"{disk_gb}G"])
            cfg = dict(cls.DEFAULTS, name=name, os=os_type, memory_mb=memory_mb, cpus=cpus,
                       disk=str(disk), cdrom=str(iso or ""),
                       shared_folder=str(shared_folder or ""))
            (folder / "machine.json").write_text(json.dumps(cfg, indent=2))
            vm = cls(folder)
            if vm.uefi:
                vm._fresh_firmware()
            return vm
        except (VMError, OSError) as e:
            disk.unlink(missing_ok=True)
            shutil.rmtree(folder, ignore_errors=True)
            raise VMError(f"Couldn't create the machine: {e}") from e

    def save(self):
        tmp = self.dir / "machine.json.new"
        tmp.write_text(json.dumps(self.cfg, indent=2))
        os.replace(tmp, self.dir / "machine.json")

    def delete(self):
        if self.running():
            raise VMError("Turn the machine off first.")
        if self.disk.parent != self.dir:
            self.disk.unlink(missing_ok=True)
        shutil.rmtree(self.dir)

    # ---- state

    def running(self):
        if self.proc and self.proc.poll() is not None:
            self.proc = None
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(1)
                s.connect(str(self.qmp_sock))
            return True
        except (BlockingIOError, socket.timeout):
            return True                                 # busy, but there
        except OSError:
            return False

    def state(self):
        """'off', 'running' or 'paused'."""
        try:
            status = qmp(self.qmp_sock, ("query-status", {}), timeout=2)["status"]
            return "paused" if status == "paused" else "running"
        except (OSError, ValueError):
            return "running" if self.running() else "off"

    def tools_connected(self):
        """True when the guest tools inside the running machine are talking to us."""
        try:
            ports = qmp(self.qmp_sock, ("query-chardev", {}), timeout=2)
        except (OSError, ValueError, VMError):
            return False
        return any(p["label"] == "agent" and p["frontend-open"] for p in ports)

    def disk_used(self):
        try:
            return self.disk.stat().st_blocks * 512
        except OSError:
            return 0

    def disk_size_gb(self):
        info = json.loads(run_tool(["qemu-img", "info", "-U", "--output=json", str(self.disk)]))
        return info["virtual-size"] // GB

    def looks_empty(self):
        return self.disk_used() < 50 * 1024 ** 2

    # ---- firmware

    def _fresh_firmware(self):
        ms = ".ms" if self.cfg["os"] == "win11" else ""
        source = OVMF / f"OVMF_VARS_4M{ms}.fd"
        if not source.exists():
            raise VMError("The “ovmf” package is missing. Reinstall Tux VM to fix this.")
        shutil.copyfile(source, self.dir / "firmware.fd")

    # ---- starting

    def command(self, card=None):
        """The QEMU command line. card is a render device to share, if any."""
        c = self.cfg
        win11, windows, linux = c["os"] == "win11", self.windows, c["os"] == "linux"
        slow = slow_mode()
        # dump-guest-core=off keeps the machine's memory out of crash reports.
        machine = "q35,vmport=off,dump-guest-core=off" + (",smm=on" if win11 else "")
        cpu = "max" if slow else "host"
        if windows and not slow:
            cpu += (",hv-relaxed,hv-vapic,hv-spinlocks=0x1fff,hv-vpindex,hv-runtime,"
                    "hv-synic,hv-stimer,hv-time,hv-frequencies")
        cmd = ["qemu-system-x86_64", "-name", comma(self.name), "-uuid", self.uuid,
               "-nodefaults",
               "-machine", machine, "-accel", "tcg" if slow else "kvm", "-cpu", cpu,
               "-smp", f"{c['cpus']},sockets=1,cores={c['cpus']},threads=1",
               "-m", str(c["memory_mb"]),
               "-rtc", "base=" + ("localtime" if windows or c["os"] == "other" else "utc")
               + ",driftfix=slew",
               "-global", "ICH9-LPC.disable_s3=1",
               "-qmp", f"unix:{comma(self.qmp_sock)},server=on,wait=off",
               "-display", "none"]
        if self.uefi:
            code = OVMF / f"OVMF_CODE_4M{'.ms' if win11 else ''}.fd"
            cmd += ["-drive", f"if=pflash,unit=0,format=raw,readonly=on,file={code}",
                    "-drive", "if=pflash,unit=1,format=raw,file="
                    + comma(self.dir / "firmware.fd")]
        if win11:
            cmd += ["-global", "driver=cfi.pflash01,property=secure,value=on",
                    "-chardev", f"socket,id=tpmsock,path={comma(self.tpm_sock)}",
                    "-tpmdev", "emulator,id=tpm0,chardev=tpmsock",
                    "-device", "tpm-crb,tpmdev=tpm0"]

        # Disk first, so a finished install starts by itself; an empty disk falls
        # through to the install disc.
        disk_order, disc_order = (2, 1) if c["boot_disc"] else (1, 2)
        cmd += ["-blockdev", json.dumps({
                    "driver": "qcow2", "node-name": "disk0", "discard": "unmap",
                    "file": {"driver": "file", "filename": str(self.disk)}})]
        if linux:
            cmd += ["-device", f"virtio-blk-pci,drive=disk0,bootindex={disk_order}"]
        else:
            cmd += ["-device", f"ide-hd,drive=disk0,bus=ide.0,rotation_rate=1,"
                               f"bootindex={disk_order}"]
        cd = "if=none,id=cd0,media=cdrom,readonly=on"
        if c["cdrom"] and os.path.exists(c["cdrom"]):
            cd += ",format=raw,file=" + comma(c["cdrom"])
        cmd += ["-drive", cd, "-device", f"ide-cd,id=disc,drive=cd0,bus=ide.1,"
                                         f"bootindex={disc_order}"]

        if c["network"]:
            nic = "virtio-net-pci" if linux else "e1000e" if windows else "e1000"
            cmd += ["-netdev", "user,id=net0", "-device", f"{nic},netdev=net0"]

        mb = video_mb(c)
        if c["os"] == "linux":
            video = "virtio-vga"
        elif c["os"] == "other":
            video = f"VGA,vgamem_mb={mb}"
        else:
            video = (f"qxl-vga,vgamem_mb={min(mb // 2, 64) if mb < 256 else mb // 4},"
                     f"ram_size_mb={mb},vram_size_mb={mb}")
        if card:
            video = "virtio-vga-gl"
        cmd += ["-device", video,
                "-spice", f"unix=on,addr={comma(self.spice_sock)},disable-ticketing=on,"
                "agent-mouse=off" + (f",gl=on,rendernode={card}" if card else ""),
                "-device", "virtio-serial-pci",
                "-chardev", "spicevmc,id=agent,name=vdagent",
                "-device", "virtserialport,chardev=agent,name=com.redhat.spice.0",
                "-chardev", "spiceport,id=folder,name=org.spice-space.webdav.0",
                "-device", "virtserialport,chardev=folder,name=org.spice-space.webdav.0",
                "-audiodev", "spice,id=snd", "-device", "ich9-intel-hda",
                "-device", "hda-duplex,audiodev=snd",
                "-device", "qemu-xhci,id=usb,p2=8,p3=8", "-device", "usb-tablet,bus=usb.0"]
        for n in range(3):                              # USB devices passed by the viewer
            cmd += ["-chardev", f"spicevmc,id=usbredir{n},name=usbredir",
                    "-device", f"usb-redir,chardev=usbredir{n},bus=usb.0"]
        if linux:
            cmd += ["-object", "rng-random,id=rng0,filename=/dev/urandom",
                    "-device", "virtio-rng-pci,rng=rng0"]
        if c["shared_folder"]:
            # Appears in the machine like a plugged-in phone. Windows and Linux both
            # understand that without extra software.
            label = Path(c["shared_folder"]).name or "Shared folder"
            cmd += ["-device", f"usb-mtp,bus=usb.0,rootdir={comma(c['shared_folder'])},"
                               f"desc={comma(label)},readonly=off"]
        return cmd

    def start(self):
        if self.running():
            return
        problem = host_problem()
        if problem:
            raise VMError(problem[1])
        if not self.disk.exists():
            raise VMError(f"This machine's disk is missing:\n{self.disk}\n\nIf it's on "
                          "another drive, connect that drive and try again.")
        if self.cfg["cdrom"] and not os.path.exists(self.cfg["cdrom"]) and self.looks_empty():
            raise VMError("The install disc file was moved or deleted:\n"
                          f"{self.cfg['cdrom']}\n\nChoose it again in Settings.")
        if self.cfg["shared_folder"] == str(default_share()):
            default_share().mkdir(exist_ok=True)
        if self.cfg["shared_folder"] and not os.path.isdir(self.cfg["shared_folder"]):
            raise VMError("The shared folder no longer exists:\n"
                          f"{self.cfg['shared_folder']}\n\nChange it in Settings.")
        longest = max(len(os.fsencode(p)) for p in (self.qmp_sock, self.spice_sock))
        if longest > 107:
            raise VMError("Your home folder's path is too long for Tux VM to work.")
        for s in (self.qmp_sock, self.spice_sock, self.tpm_sock):
            s.unlink(missing_ok=True)
        if self.uefi and not (self.dir / "firmware.fd").exists():
            self._fresh_firmware()

        tpm = self._start_tpm() if self.cfg["os"] == "win11" else None
        # If sharing the graphics card fails, start without it rather than not at all.
        self.graphics_problem, card = "", None
        if self.cfg["graphics_card"] and linux_guest(self.cfg):
            card, self.graphics_problem = graphics_card()
        error = self._launch(card)
        if error and card:
            shutil.copyfile(self.log, self.dir / "graphics.log")
            self.graphics_problem = "It couldn't be shared with this machine."
            card, error = None, self._launch(None)
        if error:
            if tpm:
                tpm.kill()
            raise VMError(error)
        self.cfg["graphics_on"] = bool(card)
        self.save()
        if self.cfg["boot_disc"]:                       # applies to one start only
            self.cfg["boot_disc"] = False
            self.save()
            self._disc_once = True
        else:
            self._disc_once = False

    def _launch(self, card):
        """Start QEMU. Returns '' once it is running, or what went wrong."""
        for s in (self.qmp_sock, self.spice_sock):
            s.unlink(missing_ok=True)
        try:
            with open(self.log, "w") as log:
                self.proc = subprocess.Popen(self.command(card), stdin=subprocess.DEVNULL,
                                             stdout=log, stderr=log, start_new_session=True)
        except FileNotFoundError:
            return "QEMU is missing. Reinstall Tux VM to fix this."
        deadline = time.time() + 20
        while time.time() < deadline and self.proc.poll() is None:
            try:
                qmp(self.qmp_sock, ("query-status", {}))
                return ""
            except (OSError, ValueError):
                time.sleep(0.1)
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait()
        self.proc = None
        return explain(self.log.read_text(errors="replace"))

    def _start_tpm(self):
        state = self.dir / "tpm"
        state.mkdir(exist_ok=True, mode=0o700)
        try:
            with open(self.dir / "tpm.log", "w") as log:
                p = subprocess.Popen(
                    ["swtpm", "socket", "--tpm2", "--tpmstate", f"dir={state}", "--ctrl",
                     f"type=unixio,path={self.tpm_sock}", "--terminate"],
                    stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        except FileNotFoundError as e:
            raise VMError("“swtpm” is missing. Windows 11 needs it. Reinstall Tux VM to "
                          "fix this.") from e
        for _ in range(50):
            if self.tpm_sock.exists():
                return p
            if p.poll() is not None:
                break
            time.sleep(0.1)
        p.kill()
        raise VMError("The security chip (TPM) for this machine didn't start.\n\n"
                      + (self.dir / "tpm.log").read_text(errors="replace")[-400:])

    def wants_key_press(self):
        """Windows discs wait for “press any key to boot from CD”; we press it."""
        return (self.windows and bool(self.cfg["cdrom"])
                and (self.looks_empty() or getattr(self, "_disc_once", False)))

    def press_space(self):
        qmp(self.qmp_sock, ("send-key", {"keys": [{"type": "qcode", "data": "spc"}]}))

    # ---- while running

    def viewer_command(self):
        uri = "spice+unix://" + urllib.parse.quote(str(self.spice_sock))
        cmd = ["remote-viewer", "--title", self.name, "--auto-resize=always"]
        return cmd + [uri]

    def shut_down(self):
        qmp(self.qmp_sock, ("system_powerdown", {}))

    def _process_id(self):
        """The process behind this machine, even if an earlier Tux VM started it."""
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.settimeout(1)
                s.connect(str(self.qmp_sock))
                creds = s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            return struct.unpack("3i", creds)[0]
        except OSError:
            return None

    def force_off(self):
        pid = self._process_id()
        try:
            qmp(self.qmp_sock, ("quit", {}))
        except (OSError, ValueError, VMError):
            pass
        if self._wait_off(6):
            return
        if pid:                                         # QEMU can freeze while closing
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if not self._wait_off(5):
            raise VMError("The machine didn't turn off. Restart the computer to clear it.")

    def _wait_off(self, seconds):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if not self.running():
                return True
            time.sleep(0.1)
        return not self.running()

    def restart(self):
        qmp(self.qmp_sock, ("system_reset", {}))

    def pause(self, paused):
        qmp(self.qmp_sock, ("stop" if paused else "cont", {}))

    def window_open(self):
        """True when a viewer window is connected to the running machine."""
        try:
            return bool(qmp(self.qmp_sock, ("query-spice", {}), timeout=2).get("channels"))
        except (OSError, ValueError, VMError):
            return True                                 # unsure, so leave it in peace

    def screenshot(self):
        target = self.dir / "screen.png"
        qmp(self.qmp_sock, ("screendump", {"filename": str(target), "format": "png"}))
        return target

    def set_disc(self, iso):
        """Put a disc in the drive, or take it out with ''. Works while running."""
        if self.running():
            if iso:
                qmp(self.qmp_sock, ("blockdev-change-medium",
                                    {"id": "disc", "filename": str(iso), "format": "raw",
                                     "force": True}))
            else:
                qmp(self.qmp_sock, ("eject", {"id": "disc", "force": True}))
        self.cfg["cdrom"] = str(iso or "")
        self.save()

    # ---- snapshots and disk

    def _need_off(self):
        if self.running():
            raise VMError("Shut the machine down first.")

    def _snapshot_folder_name(self, name, when):
        base = f"{readable(name)} - {time.strftime('%Y-%m-%d %H.%M', time.localtime(when))}"
        folder, n = base, 2
        while (self.dir / "snapshots" / folder).exists():
            folder, n = f"{base} ({n})", n + 1
        return folder

    def snapshot_folder(self, tag):
        for s in self.cfg["snapshots"]:
            if s["tag"] == tag:
                return self.dir / "snapshots" / s.get("folder", tag)
        return self.dir / "snapshots" / tag

    def name_snapshot_folders(self):
        """Give folders from older versions (named like tux-1a2b3c4d) readable names."""
        changed = False
        for s in self.cfg["snapshots"]:
            if "folder" in s:
                continue
            old = self.dir / "snapshots" / s["tag"]
            folder = self._snapshot_folder_name(s["name"], s["time"])
            if old.exists():
                try:
                    old.rename(self.dir / "snapshots" / folder)
                except OSError:
                    continue
            s["folder"] = folder
            changed = True
        if changed:
            self.save()

    def snapshots_size(self):
        """Bytes the disk file takes, snapshots included."""
        return self.disk_used()

    def take_snapshot(self, name):
        self._need_off()
        tag = "tux-" + uuid.uuid4().hex[:8]
        name = name.strip() or "Snapshot"
        when = int(time.time())
        folder = self._snapshot_folder_name(name, when)
        keep = self.dir / "snapshots" / folder
        keep.mkdir(parents=True)
        try:
            if (self.dir / "firmware.fd").exists():
                shutil.copy2(self.dir / "firmware.fd", keep)
            if (self.dir / "tpm").exists():
                shutil.copytree(self.dir / "tpm", keep / "tpm")
            run_tool(["qemu-img", "snapshot", "-c", tag, str(self.disk)])
        except (VMError, OSError) as e:
            shutil.rmtree(keep, ignore_errors=True)
            raise VMError(f"Couldn't take the snapshot: {e}") from e
        self.cfg["snapshots"].append({"tag": tag, "name": name, "time": when,
                                      "folder": folder})
        self.save()

    def restore_snapshot(self, tag):
        self._need_off()
        keep = self.snapshot_folder(tag)
        run_tool(["qemu-img", "snapshot", "-a", tag, str(self.disk)])
        if (keep / "firmware.fd").exists():
            shutil.copy2(keep / "firmware.fd", self.dir / "firmware.fd")
        if (keep / "tpm").exists():
            shutil.rmtree(self.dir / "tpm", ignore_errors=True)
            shutil.copytree(keep / "tpm", self.dir / "tpm")

    def delete_snapshot(self, tag):
        self._need_off()
        run_tool(["qemu-img", "snapshot", "-d", tag, str(self.disk)])
        shutil.rmtree(self.snapshot_folder(tag), ignore_errors=True)
        self.cfg["snapshots"] = [s for s in self.cfg["snapshots"] if s["tag"] != tag]
        self.save()

    def grow_disk(self, size_gb):
        self._need_off()
        run_tool(["qemu-img", "resize", "-q", str(self.disk), f"{size_gb}G"])


def all_machines():
    found = []
    root = data_dir() / "machines"
    for folder in root.iterdir() if root.exists() else []:
        try:
            found.append(Machine(folder))
        except (OSError, ValueError):
            continue
    return sorted(found, key=lambda m: m.name.lower())
