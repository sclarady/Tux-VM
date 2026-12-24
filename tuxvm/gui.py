# SPDX-License-Identifier: GPL-3.0-or-later
"""Tux VM desktop app."""
import getpass
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PyQt6.QtCore import (QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, QUrl,
                          pyqtSignal)
from PyQt6.QtGui import QDesktopServices, QIcon, QImage, QPalette, QPixmap
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
    QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QListWidget, QListWidgetItem,
    QMainWindow, QMenu, QMessageBox, QPushButton, QSizePolicy, QSlider, QSpinBox, QSplitter,
    QStackedWidget, QTabWidget, QToolButton, QVBoxLayout, QWidget)

from . import __version__, core, updates

GUEST_TOOLS = ("https://fedorapeople.org/groups/virt/virtio-win/direct-downloads/"
               "stable-virtio/virtio-win.iso")
DOWNLOADS = [("Windows 11", "https://www.microsoft.com/software-download/windows11"),
             ("Windows 10", "https://www.microsoft.com/software-download/windows10ISO"),
             ("Linux Mint", "https://linuxmint.com/download.php"),
             ("Kubuntu", "https://kubuntu.org/getkubuntu/"),
             ("Ubuntu", "https://ubuntu.com/download/desktop")]
PREVIEW_EVERY = 5            # seconds between previews of a machine with no window open
TOOLS_TIP_AFTER = 120       # seconds a machine runs before we mention missing guest tools
STATE_TEXT = {"off": "Off", "running": "Running", "paused": "Paused"}


# ---------------------------------------------------------------- background work

class _Signals(QObject):
    done = pyqtSignal(object)
    failed = pyqtSignal(object)


class _Job(QRunnable):
    def __init__(self, fn):
        super().__init__()
        self.fn, self.signals = fn, _Signals()
        self.setAutoDelete(False)

    def run(self):
        try:
            result = self.fn()
        except Exception as e:                          # shown to the user by the caller
            self.signals.failed.emit(e)
        else:
            self.signals.done.emit(result)


_jobs = set()


def background(fn, done=None, failed=None):
    job = _Job(fn)
    _jobs.add(job)

    def finish(callback):
        def slot(value):
            _jobs.discard(job)
            if callback:
                callback(value)
        return slot
    job.signals.done.connect(finish(done))
    job.signals.failed.connect(finish(failed))
    QThreadPool.globalInstance().start(job)


def app_icon():
    here = Path(__file__).resolve().parent / "tuxvm.png"
    return QIcon(str(here))


def pick_iso(parent):
    start = Path.home() / "Downloads"
    path, _ = QFileDialog.getOpenFileName(
        parent, "Choose an install disc", str(start if start.exists() else Path.home()),
        "Disc images (*.iso *.ISO);;All files (*)")
    return path


def open_folder(path):
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def show_file(path):
    """Open the file's folder with the file selected (Dolphin, Nemo and others)."""
    url = QUrl.fromLocalFile(str(path)).toString()
    try:
        r = subprocess.run(["gdbus", "call", "--session", "--dest",
                            "org.freedesktop.FileManager1", "--object-path",
                            "/org/freedesktop/FileManager1", "--method",
                            "org.freedesktop.FileManager1.ShowItems", f"['{url}']", ""],
                           capture_output=True, timeout=5)
        if r.returncode == 0:
            return
    except (OSError, subprocess.TimeoutExpired):
        pass
    open_folder(Path(path).parent)


def location_row(text, button, action):
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    b = QPushButton(button)
    b.clicked.connect(action)
    row = QHBoxLayout()
    row.addWidget(label, 1)
    row.addWidget(b)
    return row


def hint(text):
    label = QLabel(text)
    label.setWordWrap(True)
    palette = label.palette()
    color = palette.color(QPalette.ColorRole.WindowText)
    color.setAlpha(175)
    palette.setColor(QPalette.ColorRole.WindowText, color)
    label.setPalette(palette)
    return label


# ---------------------------------------------------------------- shared form pieces

class HardwareForm:
    """Memory and processor controls used by the New and Settings windows."""

    def __init__(self, form, memory_mb, cpus):
        host = core.host_memory_mb()
        self.memory = QSlider(Qt.Orientation.Horizontal)
        self.memory.setRange(1, max(2, (host - 1024) // 512))   # half-GB steps
        self.memory_text = QLabel()
        self.memory_text.setMinimumWidth(130)
        row = QHBoxLayout()
        row.addWidget(self.memory, 1)
        row.addWidget(self.memory_text)
        form.addRow("Memory", row)
        self.host = host
        self.memory.valueChanged.connect(self._show)
        self.cpus = QSpinBox()
        self.cpus.setRange(1, os.cpu_count() or 1)
        self.cpus.setSuffix(f" of {os.cpu_count() or 1}")
        form.addRow("Processor cores", self.cpus)
        self.set(memory_mb, cpus)

    def set(self, memory_mb, cpus):
        self.memory.setValue(memory_mb // 512)
        self.cpus.setValue(cpus)
        self._show()

    def _show(self):
        text = f"{self.memory.value() / 2:g} GB of {self.host / 1024:.0f} GB"
        if self.memory.value() * 512 > self.host * 0.75:
            text += "  ⚠ high"
        self.memory_text.setText(text)

    def memory_mb(self):
        return self.memory.value() * 512


# ---------------------------------------------------------------- new machine

class NewMachineDialog(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("New virtual machine")
        self.setMinimumWidth(560)
        self.machine = None
        self.typed_name = False
        outer = QVBoxLayout(self)

        outer.addWidget(QLabel("<b>1. Choose the install disc</b>"))
        outer.addWidget(hint("This is the ISO file you download for Windows or Linux."))
        row = QHBoxLayout()
        self.iso = QLineEdit()
        self.iso.setReadOnly(True)
        self.iso.setPlaceholderText("No disc chosen")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self.browse)
        get = QPushButton("Download one")
        menu = QMenu(get)
        for name, url in DOWNLOADS:
            menu.addAction(name, lambda u=url: QDesktopServices.openUrl(QUrl(u)))
        get.setMenu(menu)
        row.addWidget(self.iso, 1)
        row.addWidget(browse)
        row.addWidget(get)
        outer.addLayout(row)
        self.warning = QLabel()
        self.warning.setWordWrap(True)
        self.warning.hide()
        outer.addWidget(self.warning)

        outer.addSpacing(10)
        outer.addWidget(QLabel("<b>2. Check the details</b>"))
        outer.addWidget(hint("These are filled in to suit your computer. You can leave "
                             "them as they are."))
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self.name = QLineEdit()
        self.name.textEdited.connect(lambda: setattr(self, "typed_name", True))
        form.addRow("Name", self.name)
        self.os = QComboBox()
        for key, text in core.OS_TYPES.items():
            self.os.addItem(text, key)
        self.os.setCurrentIndex(self.os.findData("linux"))
        form.addRow("System", self.os)
        memory, cpus, disk = core.recommended("linux")
        self.hardware = HardwareForm(form, memory, cpus)
        self.disk = QSpinBox()
        self.disk.setRange(8, 4000)
        self.disk.setSuffix(" GB")
        self.disk.setValue(disk)
        form.addRow("Largest disk size", self.disk)
        self.space = hint("")
        self.space.setMinimumHeight(self.space.fontMetrics().lineSpacing() * 2 + 4)
        self.space.setAlignment(Qt.AlignmentFlag.AlignTop)
        form.addRow("", self.space)
        self.folder = None
        row = QHBoxLayout()
        self.folder_text = QLabel("Home folder (recommended)")
        change = QPushButton("Change…")
        change.clicked.connect(self.change_folder)
        row.addWidget(self.folder_text, 1)
        row.addWidget(change)
        form.addRow("Keep the disk in", row)
        outer.addLayout(form)
        outer.addSpacing(6)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.create_button = self.buttons.addButton(
            "Create", QDialogButtonBox.ButtonRole.AcceptRole)
        self.create_button.setDefault(True)
        self.create_button.setEnabled(False)
        self.buttons.accepted.connect(self.create)
        self.buttons.rejected.connect(self.reject)
        outer.addWidget(self.buttons)
        self.os.currentIndexChanged.connect(self.system_changed)
        self.disk.valueChanged.connect(self.show_space)
        self.system_changed()

    def browse(self):
        path = pick_iso(self)
        if path:
            self.use_iso(path)

    def use_iso(self, path):
        try:
            info = core.inspect_iso(path)
        except core.VMError as e:
            QMessageBox.warning(self, "Tux VM", str(e))
            return
        self.iso.setText(path)
        self.warning.setVisible(bool(info["warning"]))
        self.warning.setText("⚠ " + info["warning"])
        self.os.setCurrentIndex(self.os.findData(info["os"]))
        if not self.typed_name:
            base = (core.OS_TYPES[info["os"]] if info["os"].startswith("win")
                    else Path(path).stem.replace("-", " ").replace("_", " ")[:40])
            taken = {m.name.lower() for m in core.all_machines()}
            name, n = base, 2
            while name.lower() in taken:
                name, n = f"{base} ({n})", n + 1
            self.name.setText(name)
        self.create_button.setEnabled(True)

    def system_changed(self):
        memory, cpus, disk = core.recommended(self.os.currentData())
        self.hardware.set(memory, cpus)
        self.disk.setMinimum(64 if self.os.currentData() == "win11" else 8)
        self.disk.setValue(disk)
        self.show_space()

    def change_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Where should the disk be kept?",
                                                str(self.folder or Path.home()))
        if path:
            self.folder = path
            self.folder_text.setText(path)
            self.show_space()

    def show_space(self):
        free = shutil.disk_usage(self.folder or Path.home()).free // core.GB
        text = f"Only takes up space as it fills. {free} GB free on this drive."
        if free < self.disk.value():
            text += " ⚠ It could run out of room as the machine fills up."
        self.space.setText(text)

    def create(self):
        try:
            self.machine = core.Machine.create(
                self.name.text(), self.os.currentData(), self.hardware.memory_mb(),
                self.hardware.cpus.value(), self.disk.value(), self.iso.text(), self.folder,
                core.default_share())
        except core.VMError as e:
            QMessageBox.warning(self, "Tux VM", str(e))
            return
        self.accept()


# ---------------------------------------------------------------- settings

class SettingsDialog(QDialog):
    def __init__(self, parent, vm):
        super().__init__(parent)
        self.vm = vm
        self.setWindowTitle(f"Settings for {vm.name}")
        self.setMinimumWidth(600)
        outer = QVBoxLayout(self)
        tabs = QTabWidget()
        outer.addWidget(tabs)

        def tab(title):
            page = QWidget()
            form = QFormLayout(page)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            tabs.addTab(page, title)
            return form

        # General
        form = tab("General")
        self.name = QLineEdit(vm.name)
        form.addRow("Name", self.name)
        self.network = QCheckBox("Connect to the internet")
        self.network.setChecked(vm.cfg["network"])
        form.addRow("Network", self.network)
        self.boot_disc = QCheckBox("Start from the install disc next time")
        self.boot_disc.setChecked(vm.cfg["boot_disc"])
        self.boot_disc.setEnabled(bool(vm.cfg["cdrom"]))
        form.addRow("Disc", self.boot_disc)
        self.shared = QLineEdit(vm.cfg["shared_folder"])
        self.shared.setPlaceholderText("Not shared")
        self.shared.setClearButtonEnabled(True)
        choose = QPushButton("Choose…")
        choose.clicked.connect(self.choose_shared)
        row = QHBoxLayout()
        row.addWidget(self.shared, 1)
        row.addWidget(choose)
        form.addRow("Shared folder", row)
        form.addRow("", hint("It shows up in the machine's file manager as “QEMU "
                             "filesharing”, like a plugged-in phone."))

        # System
        form = tab("System")
        self.hardware = HardwareForm(form, vm.cfg["memory_mb"], vm.cfg["cpus"])
        try:
            self.old_disk = vm.disk_size_gb()
        except core.VMError:
            self.old_disk = 0
        self.disk = QSpinBox()
        self.disk.setRange(self.old_disk, max(4000, self.old_disk))
        self.disk.setSuffix(" GB")
        self.disk.setEnabled(bool(self.old_disk))
        form.addRow("Largest disk size", self.disk)
        form.addRow("", hint("A disk can grow but not shrink. Afterwards, extend the "
                             "partition inside the machine to use the new space."))

        # Display
        form = tab("Display")
        self.video = None
        family = core.video_family(vm.cfg)
        if family:
            self.video = QComboBox()
            for mb, screen in core.VIDEO_SIZES[family]:
                self.video.addItem(f"{mb} MB  ·  up to {screen}", mb)
            self.video.setCurrentIndex(self.video.findData(core.video_mb(vm.cfg)))
            form.addRow("Video memory", self.video)
            form.addRow("", hint("Video memory decides the largest screen size the machine "
                                 "can show. More doesn't make it faster. Pick one that "
                                 "covers your monitor; the default suits most screens."))
        else:
            form.addRow("Video memory", QLabel("Set automatically"))
            form.addRow("", hint("Linux machines take the video memory they need for your "
                                 "screen, so there's nothing to set."))
        self.graphics = QCheckBox("3D acceleration (uses this PC's graphics card)")
        card, why = core.graphics_card()
        if core.linux_guest(vm.cfg):
            self.graphics.setChecked(vm.cfg["graphics_card"])
            self.graphics.setEnabled(bool(card) or vm.cfg["graphics_card"])
            note = ("Makes the desktop, windows and video much smoother. Experimental: if "
                    "the machine's window stays black, use More → Force off and untick "
                    "this." if card else why)
        else:
            self.graphics.setEnabled(False)
            note = ("Not available for Windows machines yet. Windows draws its screen "
                    "without the graphics card, so 3D games and heavy graphics are slow.")
        form.addRow("Acceleration", self.graphics)
        form.addRow("", hint(note))
        form.addRow("Screens", QLabel("One"))
        form.addRow("", hint("The window resizes the machine's screen to fit once the guest "
                             "tools are installed. Full screen works on any monitor."))

        # Storage
        form = tab("Storage")
        form.addRow("Machine folder", location_row(str(vm.dir), "Open",
                                                   lambda: open_folder(vm.dir)))
        form.addRow("", hint("Holds this machine's settings, security chip (TPM) and "
                             "firmware. Folder names are short codes; use these buttons "
                             "instead of looking for it by name."))
        form.addRow("Disk file", location_row(str(vm.disk), "Show",
                                              lambda: show_file(vm.disk)))
        form.addRow("", hint(f"Everything inside the machine, plus its snapshots. Uses "
                             f"{vm.disk_used() / core.GB:.1f} GB now."))
        form.addRow("Snapshots", QLabel("Stored inside the disk file"))
        form.addRow("", hint("Use the Snapshots button to take, restore or delete them. "
                             "Deleting the disk file deletes its snapshots too, so they "
                             "aren't a backup."))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save
                                   | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)

    def choose_shared(self):
        path = QFileDialog.getExistingDirectory(self, "Choose a folder to share",
                                                self.shared.text() or str(Path.home()))
        if path:
            self.shared.setText(path)

    def save(self):
        name = self.name.text().strip()
        if not name:
            QMessageBox.warning(self, "Tux VM", "Give the machine a name.")
            return
        if any(m.id != self.vm.id and m.name.lower() == name.lower()
               for m in core.all_machines()):
            QMessageBox.warning(self, "Tux VM", f"You already have a machine called “{name}”.")
            return
        try:
            if self.disk.value() > self.old_disk:
                self.vm.grow_disk(self.disk.value())
            self.vm.cfg.update(name=name, memory_mb=self.hardware.memory_mb(),
                               cpus=self.hardware.cpus.value(),
                               network=self.network.isChecked(),
                               boot_disc=self.boot_disc.isChecked())
            self.vm.cfg["shared_folder"] = self.shared.text().strip()
            if core.linux_guest(self.vm.cfg):
                self.vm.cfg["graphics_card"] = self.graphics.isChecked()
            if self.video is not None:
                self.vm.cfg["video_mb"] = self.video.currentData()
            self.vm.save()
        except (core.VMError, OSError) as e:
            QMessageBox.warning(self, "Tux VM", str(e))
            return
        self.accept()


# ---------------------------------------------------------------- snapshots

class SnapshotsDialog(QDialog):
    def __init__(self, parent, vm):
        super().__init__(parent)
        self.vm = vm
        self.setWindowTitle(f"Snapshots of {vm.name}")
        self.resize(500, 340)
        outer = QVBoxLayout(self)
        vm.name_snapshot_folders()
        outer.addWidget(hint("A snapshot saves the machine as it is now, so you can go back "
                             "to it if something breaks."))
        self.space = hint("")
        outer.addWidget(self.space)
        self.list = QListWidget()
        self.list.itemSelectionChanged.connect(self.update_buttons)
        outer.addWidget(self.list, 1)
        row = QHBoxLayout()
        self.take = QPushButton("Take snapshot…")
        self.restore = QPushButton("Go back to this")
        self.remove = QPushButton("Delete")
        close = QPushButton("Close")
        self.take.clicked.connect(self.do_take)
        self.restore.clicked.connect(self.do_restore)
        self.remove.clicked.connect(self.do_remove)
        close.clicked.connect(self.accept)
        where = QPushButton("Show disk file")
        where.setToolTip("Snapshots are stored inside the machine's disk file")
        where.clicked.connect(lambda: show_file(self.vm.disk))
        for b in (self.take, self.restore, self.remove):
            row.addWidget(b)
        row.addStretch()
        row.addWidget(where)
        row.addWidget(close)
        outer.addLayout(row)
        self.fill()

    def fill(self):
        self.space.setText(f"Snapshots are stored inside the machine's disk file, which "
                           f"uses {self.vm.snapshots_size() / core.GB:.1f} GB with them. "
                           "Delete ones you no longer need to get space back.")
        self.list.clear()
        for s in reversed(self.vm.cfg["snapshots"]):
            when = time.strftime("%b %-d, %Y at %-I:%M %p", time.localtime(s["time"]))
            item = QListWidgetItem(f"{s['name']}\n{when}")
            item.setData(Qt.ItemDataRole.UserRole, s)
            self.list.addItem(item)
        self.update_buttons()

    def update_buttons(self):
        chosen = bool(self.list.selectedItems())
        self.restore.setEnabled(chosen)
        self.remove.setEnabled(chosen)

    def work(self, fn):
        self.setEnabled(False)

        def done(_=None):
            self.setEnabled(True)
            self.fill()

        def failed(e):
            done()
            QMessageBox.warning(self, "Tux VM", str(e))
        background(fn, done, failed)

    def do_take(self):
        name, ok = QInputDialog.getText(self, "Take snapshot", "Name for this snapshot:",
                                        text=f"Snapshot {len(self.vm.cfg['snapshots']) + 1}")
        if ok:
            self.work(lambda: self.vm.take_snapshot(name))

    def do_restore(self):
        s = self.list.currentItem().data(Qt.ItemDataRole.UserRole)
        if QMessageBox.question(
                self, "Go back to snapshot",
                f"Go back to “{s['name']}”?\n\nEverything changed in the machine since then "
                "will be lost, unless you take a snapshot first.") \
                == QMessageBox.StandardButton.Yes:
            self.work(lambda: self.vm.restore_snapshot(s["tag"]))

    def do_remove(self):
        s = self.list.currentItem().data(Qt.ItemDataRole.UserRole)
        if QMessageBox.question(
                self, "Delete snapshot", f"Delete the snapshot “{s['name']}”?\n\nThe machine "
                "itself stays as it is now.") == QMessageBox.StandardButton.Yes:
            self.work(lambda: self.vm.delete_snapshot(s["tag"]))


# ---------------------------------------------------------------- main window

class Screen(QLabel):
    """Live preview of the machine's screen. Click to open it."""
    clicked = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setMinimumSize(360, 220)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet("background:#14171c; color:#9aa4b2; border-radius:6px;")
        self.picture = None

    def show_picture(self, pixmap):
        self.picture = pixmap
        self._fit()

    def show_text(self, text):
        self.picture = None
        self.setPixmap(QPixmap())
        self.setText(text)

    def _fit(self):
        if self.picture:
            self.setPixmap(self.picture.scaled(
                self.size() - QSize(8, 8), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event):
        self._fit()
        super().resizeEvent(event)

    def mouseReleaseEvent(self, event):
        self.clicked.emit()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Tux VM")
        self.setWindowIcon(app_icon())
        self.resize(900, 580)
        self.machines = {}
        self.states = {}
        self.viewers = {}
        self.busy = {}
        self.tools = {}             # machine id -> guest tools connected
        self.running_since = {}
        self.last_preview = 0
        self.polling = False

        self.list = QListWidget()
        self.list.setIconSize(QSize(28, 28))
        self.list.setSpacing(2)
        self.list.currentItemChanged.connect(lambda *_: self.show_details())
        self.list.itemDoubleClicked.connect(lambda *_: self.primary_action())
        new = QPushButton(QIcon.fromTheme("list-add"), "New machine")
        new.clicked.connect(self.new_machine)
        left = QWidget()
        box = QVBoxLayout(left)
        box.addWidget(new)
        box.addWidget(self.list, 1)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._welcome_page())
        self.pages.addWidget(self._details_page())
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(self.pages)
        split.setSizes([250, 650])
        split.setStretchFactor(1, 1)
        split.setChildrenCollapsible(False)
        body = QWidget()
        box = QVBoxLayout(body)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(0)
        box.addWidget(self._update_bar())
        box.addWidget(split, 1)
        self.setCentralWidget(body)

        menu = self.menuBar().addMenu("&Machine")
        menu.addAction("New…", "Ctrl+N", self.new_machine)
        menu.addSeparator()
        menu.addAction("Quit", "Ctrl+Q", self.close)
        menu = self.menuBar().addMenu("&Help")
        menu.addAction("Getting started", self.show_help)
        menu.addSeparator()
        menu.addAction("Check for a new version", lambda: self.look_for_update(True))
        self.act_updates = menu.addAction("Tell me about new versions")
        self.act_updates.setCheckable(True)
        self.act_updates.setChecked(updates.load()["check"])
        self.act_updates.toggled.connect(self.set_update_checks)
        menu.addSeparator()
        menu.addAction("About Tux VM", self.show_about)

        self.reload()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(2000)
        self.poll()
        QTimer.singleShot(200, self.check_host)
        self.update_timer = QTimer(self)                # notices when a day has passed
        self.update_timer.timeout.connect(self.look_for_update)
        self.update_timer.start(60 * 60 * 1000)
        QTimer.singleShot(5000, self.look_for_update)

    # ---- new versions

    def _update_bar(self):
        self.update_bar = QFrame()
        self.update_bar.setFrameShape(QFrame.Shape.StyledPanel)
        row = QHBoxLayout(self.update_bar)
        self.update_text = QLabel()
        self.update_text.setTextFormat(Qt.TextFormat.PlainText)
        self.update_text.setWordWrap(True)
        get = QPushButton("Download")
        get.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(updates.PAGE)))
        skip = QPushButton("Skip this version")
        skip.setFlat(True)
        skip.clicked.connect(self.skip_update)
        row.addWidget(self.update_text, 1)
        row.addWidget(get)
        row.addWidget(skip)
        self.update_bar.hide()
        self.update_version = ""
        return self.update_bar

    def look_for_update(self, asked=False):
        """Check once a day, or right now when the user asks."""
        if not asked and not updates.due(updates.load()):
            return

        def found(new):
            choices = updates.load()
            choices["last"] = int(time.time())
            updates.save(choices)
            if new and (asked or new != choices["skip"]):
                self.update_version = new
                self.update_text.setText(f"Tux VM {new} is available. You have {__version__}.")
                self.update_bar.show()
            elif asked:
                QMessageBox.information(self, "Tux VM",
                                        f"You have the newest version, {__version__}.")

        def failed(_):                                  # stay quiet unless the user asked
            if asked:
                QMessageBox.information(self, "Tux VM", "Couldn't check for a new version. "
                                        "Check your internet connection and try again.")
        background(updates.look, found, failed)

    def skip_update(self):
        choices = updates.load()
        choices["skip"] = self.update_version
        updates.save(choices)
        self.update_bar.hide()

    def set_update_checks(self, on):
        choices = updates.load()
        choices["check"] = on
        updates.save(choices)
        if not on:
            self.update_bar.hide()

    # ---- layout

    def _welcome_page(self):
        page = QWidget()
        box = QVBoxLayout(page)
        box.addStretch()
        icon = QLabel()
        icon.setPixmap(app_icon().pixmap(96, 96))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(icon)
        title = QLabel("<h2>Run Windows or Linux in a window</h2>")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(title)
        text = QLabel("You need an install disc (ISO file) for the system you want.\n"
                      "Tux VM sets up everything else.")
        text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(text)
        box.addSpacing(10)
        button = QPushButton("Create your first machine")
        button.clicked.connect(self.new_machine)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(button)
        row.addStretch()
        box.addLayout(row)
        box.addStretch()
        return page

    def _details_page(self):
        page = QWidget()
        box = QVBoxLayout(page)
        self.title = QLabel()
        font = self.title.font()
        font.setPointSizeF(font.pointSizeF() * 1.6)
        font.setBold(True)
        self.title.setFont(font)
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.info = QLabel()
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        box.addWidget(self.title)
        box.addWidget(self.info)
        self.tip = QFrame()
        self.tip.setFrameShape(QFrame.Shape.StyledPanel)
        tip_row = QHBoxLayout(self.tip)
        text = QLabel("Copy and paste isn't set up in this machine yet. Once its system is "
                      "installed, add the guest tools.")
        text.setWordWrap(True)
        install = QPushButton("Install guest tools…")
        install.clicked.connect(self.guest_tools)
        dismiss = QPushButton("Don't show again")
        dismiss.setFlat(True)
        dismiss.clicked.connect(self.hide_tools_tip)
        tip_row.addWidget(text, 1)
        tip_row.addWidget(install)
        tip_row.addWidget(dismiss)
        self.tip.hide()
        box.addWidget(self.tip)
        self.screen = Screen()
        self.screen.clicked.connect(self.primary_action)
        box.addWidget(self.screen, 1)

        row = QHBoxLayout()
        self.start_button = QPushButton()
        self.start_button.setMinimumHeight(38)
        self.start_button.setMinimumWidth(150)
        self.start_button.clicked.connect(self.primary_action)
        self.stop_button = QPushButton(QIcon.fromTheme("system-shutdown"), "Shut down")
        self.stop_button.setMinimumHeight(38)
        self.stop_button.clicked.connect(self.shut_down)
        row.addWidget(self.start_button)
        row.addWidget(self.stop_button)
        row.addStretch()
        self.settings_button = QPushButton(QIcon.fromTheme("configure"), "Settings")
        self.settings_button.clicked.connect(self.open_settings)
        self.snap_button = QPushButton(QIcon.fromTheme("camera-photo"), "Snapshots")
        self.snap_button.clicked.connect(self.open_snapshots)
        self.more = QToolButton()
        self.more.setText("More")
        self.more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(self.more)
        self.act_pause = menu.addAction("Pause", self.toggle_pause)
        self.act_restart = menu.addAction("Restart", self.restart)
        self.act_force = menu.addAction("Force off", self.force_off)
        menu.addSeparator()
        menu.addAction("Insert a disc…", self.insert_disc)
        self.act_eject = menu.addAction("Remove the disc", lambda: self.change_disc(""))
        self.act_tools = menu.addAction("Install guest tools…", self.guest_tools)
        self.act_shared = menu.addAction("Open shared folder", self.open_shared)
        menu.addAction("Open machine's folder", lambda: open_folder(self.current().dir))
        menu.addAction("Show disk file", lambda: show_file(self.current().disk))
        menu.addSeparator()
        self.act_delete = menu.addAction("Delete machine…", self.delete_machine)
        self.more.setMenu(menu)
        for w in (self.settings_button, self.snap_button, self.more):
            w.setMinimumHeight(38)
            row.addWidget(w)
        box.addLayout(row)
        return page

    # ---- data

    def current(self):
        item = self.list.currentItem()
        return self.machines.get(item.data(Qt.ItemDataRole.UserRole)) if item else None

    def reload(self, select=None):
        vm = self.current()
        select = select or (vm.id if vm else None)
        fresh = core.all_machines()
        self.machines = {m.id: self.machines.get(m.id, m) for m in fresh}
        self.list.blockSignals(True)
        self.list.clear()
        for m in sorted(self.machines.values(), key=lambda m: m.name.lower()):
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, m.id)
            self.list.addItem(item)
            if m.id == select:
                self.list.setCurrentItem(item)
        if self.list.count() and not self.list.currentItem():
            self.list.setCurrentRow(0)
        self.list.blockSignals(False)
        self.show_details()

    def poll(self):
        if self.polling:
            return
        self.polling = True
        machines, current = list(self.machines.values()), self.current()
        visible = self.isVisible() and not self.isMinimized()
        due = time.monotonic() - self.last_preview >= PREVIEW_EVERY

        def work():
            states, tools, picture = {}, {}, None
            for m in machines:
                states[m.id] = m.state()
                tools[m.id] = states[m.id] != "off" and m.tools_connected()
            # Taking a picture makes the machine stutter, so never do it while someone is
            # using the machine in its own window.
            if current and visible and states.get(current.id, "off") != "off":
                try:
                    if current.window_open():
                        picture = (current.id, "Open in its own window")
                    elif current.cfg["graphics_on"]:    # can't be pictured from outside
                        picture = (current.id, "Running. Click Open window to see it.")
                    elif due:
                        self.last_preview = time.monotonic()
                        picture = (current.id, QImage(str(current.screenshot())))
                except (OSError, ValueError, core.VMError):
                    pass
            return states, tools, picture

        def done(result):
            self.polling = False
            states, self.tools, picture = result
            self.note_tools(states)
            for mid, state in states.items():
                if mid not in self.busy:
                    self.states[mid] = state
            self.show_details()
            vm = self.current()
            if picture and vm and picture[0] == vm.id and self.states.get(vm.id) != "off":
                if isinstance(picture[1], str):
                    self.screen.show_text(picture[1])
                elif not picture[1].isNull():
                    self.screen.show_picture(QPixmap.fromImage(picture[1]))
        background(work, done, lambda e: setattr(self, "polling", False))

    def note_tools(self, states):
        now = time.monotonic()
        for mid, state in states.items():
            if state == "off":
                self.running_since.pop(mid, None)
            else:
                self.running_since.setdefault(mid, now)
            vm = self.machines.get(mid)
            if vm and self.tools.get(mid) and not vm.cfg["tools_seen"]:
                vm.cfg["tools_seen"] = True
                vm.save()

    def needs_tools(self, vm):
        since = self.running_since.get(vm.id)
        return (since is not None and time.monotonic() - since > TOOLS_TIP_AFTER
                and vm.cfg["os"] != "other" and not self.tools.get(vm.id)
                and not vm.cfg["tools_seen"] and not vm.cfg["hide_tools_tip"]
                and not vm.looks_empty())

    def hide_tools_tip(self):
        vm = self.current()
        vm.cfg["hide_tools_tip"] = True
        vm.save()
        self.show_details()

    def show_details(self):
        for row in range(self.list.count()):
            item = self.list.item(row)
            m = self.machines.get(item.data(Qt.ItemDataRole.UserRole))
            if m:
                state = self.busy.get(m.id) or STATE_TEXT[self.states.get(m.id, "off")]
                item.setText(f"{m.name}\n{core.OS_TYPES[m.cfg['os']]} · {state}")
        vm = self.current()
        self.pages.setCurrentIndex(1 if vm else 0)
        if not vm:
            return
        state, busy = self.states.get(vm.id, "off"), self.busy.get(vm.id)
        on = state != "off"
        self.title.setText(vm.name)
        self.info.setText(
            f"{core.OS_TYPES[vm.cfg['os']]}  ·  {vm.cfg['memory_mb'] / 1024:g} GB memory  ·  "
            f"{vm.cfg['cpus']} core{'s' if vm.cfg['cpus'] != 1 else ''}  ·  "
            f"{vm.disk_used() / core.GB:.1f} GB used on disk"
            + (f"\nDisc: {Path(vm.cfg['cdrom']).name}" if vm.cfg["cdrom"] else "")
            + (f"\nShared folder: {Path(vm.cfg['shared_folder']).name}  (look for “QEMU "
               "filesharing” in the machine)" if vm.cfg["shared_folder"] else "")
            + ("\nGraphics card: in use" if on and vm.cfg["graphics_on"] else "")
            + ("\nGuest tools: connected" if on and self.tools.get(vm.id) else ""))
        self.tip.setVisible(on and self.needs_tools(vm))
        if busy:
            self.start_button.setText(busy)
        elif state == "paused":
            self.start_button.setText("Resume")
        else:
            self.start_button.setText("Open window" if on else "Start")
        self.start_button.setIcon(QIcon.fromTheme("view-fullscreen" if state == "running"
                                                  else "media-playback-start"))
        self.start_button.setEnabled(not busy)
        self.stop_button.setEnabled(state == "running" and not busy)
        for w in (self.settings_button, self.snap_button, self.act_delete):
            w.setEnabled(not on and not busy)
        tip = "Shut the machine down first" if on else ""
        self.settings_button.setToolTip(tip)
        self.snap_button.setToolTip(tip)
        for a in (self.act_pause, self.act_restart, self.act_force):
            a.setEnabled(on)
        self.act_pause.setText("Resume" if state == "paused" else "Pause")
        self.act_eject.setEnabled(bool(vm.cfg["cdrom"]))
        self.act_tools.setVisible(vm.cfg["os"] != "other")
        self.act_shared.setEnabled(bool(vm.cfg["shared_folder"]))
        if not on:
            first = vm.looks_empty() and vm.cfg["cdrom"]
            self.screen.show_text("Click Start to begin installing" if first
                                  else "This machine is off")

    # ---- actions

    def error(self, e):
        QMessageBox.warning(self, "Tux VM", str(e) or type(e).__name__)

    def run_busy(self, vm, label, fn, then=None):
        self.busy[vm.id] = label
        self.show_details()

        def done(_):
            self.busy.pop(vm.id, None)
            if then:
                then()
            self.poll()
            self.show_details()

        def failed(e):
            self.busy.pop(vm.id, None)
            self.show_details()
            self.error(e)
        background(fn, done, failed)

    def primary_action(self):
        vm = self.current()
        if not vm or vm.id in self.busy:
            return
        state = self.states.get(vm.id, "off")
        if state == "paused":
            self.toggle_pause()
        elif state == "running":
            self.open_viewer(vm)
        else:
            self.start(vm)

    def start(self, vm):
        problem = core.host_problem()
        if problem:
            self.explain_host(problem)
            return
        free = core.host_free_memory_mb()
        if vm.cfg["memory_mb"] > free and QMessageBox.question(
                self, "Not much memory free",
                f"{vm.name} is set to use {vm.cfg['memory_mb'] / 1024:g} GB, but only "
                f"{free / 1024:.1f} GB is free. Your computer may become slow.\n\n"
                "Start it anyway?") != QMessageBox.StandardButton.Yes:
            return

        def started():
            self.states[vm.id] = "running"
            self.open_viewer(vm)
            if vm.wants_key_press():
                self.press_keys(vm, 20)
            if vm.graphics_problem:
                QMessageBox.information(self, "Graphics card not used", (
                    f"{vm.name} started, but without the graphics card.\n\n"
                    f"{vm.graphics_problem}"))
        self.run_busy(vm, "Starting…", vm.start, started)

    def press_keys(self, vm, left):
        """Answer the Windows disc's “press any key” prompt for the user."""
        if left and self.states.get(vm.id) == "running":
            background(vm.press_space)
            QTimer.singleShot(700, lambda: self.press_keys(vm, left - 1))

    def open_viewer(self, vm):
        old = self.viewers.get(vm.id)
        if old and old.poll() is None:
            self.statusBar().showMessage("Its window is already open.", 4000)
            return
        try:
            self.viewers[vm.id] = subprocess.Popen(
                vm.viewer_command(), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
        except FileNotFoundError:
            self.error("The “virt-viewer” package is missing. Reinstall Tux VM to fix this.")

    def shut_down(self):
        vm = self.current()
        background(vm.shut_down, lambda _: self.statusBar().showMessage(
            f"Asked {vm.name} to shut down. If nothing happens, use More → Force off.", 12000),
            self.error)

    def force_off(self):
        vm = self.current()
        if QMessageBox.question(
                self, "Force off", f"Turn off {vm.name} immediately?\n\nThis is like pulling "
                "the plug: anything not saved inside it is lost.") \
                == QMessageBox.StandardButton.Yes:
            self.run_busy(vm, "Turning off…", vm.force_off)

    def restart(self):
        vm = self.current()
        if QMessageBox.question(
                self, "Restart", f"Restart {vm.name} immediately?\n\nAnything not saved inside "
                "it is lost.") == QMessageBox.StandardButton.Yes:
            background(vm.restart, None, self.error)

    def toggle_pause(self):
        vm = self.current()
        pause = self.states.get(vm.id) != "paused"
        background(lambda: vm.pause(pause), lambda _: self.poll(), self.error)

    def change_disc(self, iso):
        vm = self.current()
        background(lambda: vm.set_disc(iso), lambda _: self.show_details(), self.error)

    def insert_disc(self):
        path = pick_iso(self)
        if path:
            self.change_disc(path)

    def guest_tools(self):
        if not self.current().windows:
            self.linux_tools()
            return
        box = QMessageBox(self)
        box.setWindowTitle("Windows guest tools")
        box.setText("Guest tools add copy and paste, drag-and-drop of files into the machine, "
                    "and a screen that resizes with the window.")
        box.setInformativeText(
            "1. Download the tools (a disc file, free from the Fedora project).\n"
            "2. Come back here and insert that disc.\n"
            "3. In Windows, open the disc and run “virtio-win-guest-tools”.")
        get = box.addButton("Download", QMessageBox.ButtonRole.ActionRole)
        insert = box.addButton("Insert the disc…", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Close)
        box.exec()
        if box.clickedButton() is get:
            QDesktopServices.openUrl(QUrl(GUEST_TOOLS))
        elif box.clickedButton() is insert:
            self.insert_disc()

    def linux_tools(self):
        vm = self.current()
        if self.states.get(vm.id) != "running":
            QMessageBox.information(self, "Guest tools", f"Start {vm.name} first, then choose "
                                    "this again.")
            return

        def inserted(_):
            self.show_details()
            QMessageBox.information(self, "Guest tools", (
                "<p>The <b>Tux VM Tools</b> disc is now in the machine. Inside the machine:</p>"
                "<p><b>1.</b> Open the <b>Tux VM Tools</b> disc from the desktop or the file "
                "manager.</p>"
                "<p><b>2.</b> Double-click <b>tuxvm-guest-tools.deb</b> and install it. The "
                "machine needs to be online.</p>"
                "<p><b>3.</b> Restart the machine.</p>"
                "<p>Copy and paste, and dragging files into the machine, then work. This is "
                "for Mint, Ubuntu, Debian and similar. On other systems, install the package "
                "<b>spice-vdagent</b> instead.</p>"))
        background(lambda: vm.set_disc(core.tools_disc()), inserted, self.error)

    def open_shared(self):
        folder = self.current().cfg["shared_folder"]
        if folder == str(core.default_share()):
            core.default_share().mkdir(exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(folder))

    def new_machine(self):
        dialog = NewMachineDialog(self)
        if dialog.exec() and dialog.machine:
            self.reload(dialog.machine.id)

    def open_settings(self):
        vm = self.current()
        if SettingsDialog(self, vm).exec():
            self.reload(vm.id)

    def open_snapshots(self):
        SnapshotsDialog(self, self.current()).exec()
        self.show_details()

    def delete_machine(self):
        vm = self.current()
        box = QMessageBox(QMessageBox.Icon.Warning, "Delete machine",
                          f"Delete {vm.name} and everything on its disk?", parent=self)
        box.setInformativeText("This frees "
                               f"{vm.disk_used() / core.GB:.1f} GB and can't be undone. The "
                               "install disc file is kept.")
        yes = box.addButton("Delete", QMessageBox.ButtonRole.DestructiveRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.exec()
        if box.clickedButton() is yes:
            try:
                vm.delete()
            except (core.VMError, OSError) as e:
                self.error(e)
            self.reload()

    # ---- computer checks, help

    def check_host(self):
        problem = core.host_problem()
        if problem:
            self.explain_host(problem)

    def explain_host(self, problem):
        code, text = problem
        if code != "access":
            QMessageBox.warning(self, "Virtualization isn't ready", text)
            return
        box = QMessageBox(QMessageBox.Icon.Warning, "One thing to fix", text, parent=self)
        box.setInformativeText("Tux VM can fix this. You'll be asked for your password, and "
                               "then need to restart the computer.")
        fix = box.addButton("Fix it", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Not now", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is fix:
            background(lambda: core.run_tool(
                ["pkexec", "usermod", "-aG", "kvm", getpass.getuser()]),
                lambda _: QMessageBox.information(
                    self, "Tux VM", "Done. Restart the computer to finish."), self.error)

    def show_help(self):
        QMessageBox.information(self, "Getting started", (
            "<p><b>1.</b> Click <b>New machine</b> and choose an ISO file. “Download one” "
            "opens the official pages for Windows and Linux.</p>"
            "<p><b>2.</b> Click <b>Start</b>. The machine opens in its own window. Install the "
            "system as you would on a real computer.</p>"
            "<p><b>3.</b> Then use <b>More → Install guest tools</b> to get copy and "
            "paste.</p>"
            "<p>Files you put in <b>Tux VM Shared</b> in your home folder appear in the "
            "machine's file manager. You can choose another folder in Settings.</p>"
            "<p>Closing the machine's window doesn't turn it off. Use <b>Open window</b> to "
            "get back to it, and <b>Shut down</b> when you're finished.</p>"
            "<p>To use a USB stick or device in the machine, choose <b>USB device "
            "selection</b> in the machine's window.</p>"
            "<p>Windows needs its own license from Microsoft.</p>"))

    def show_about(self):
        QMessageBox.about(self, "About Tux VM", (
            f"<h3>Tux VM {__version__}</h3><p>Simple virtual machines for Linux.</p>"
            "<p>Developed by Shawn M. Clarady</p>"
            "<p>Built on KVM, QEMU, SPICE and EDK II.<br>Free software under the GNU GPL, "
            "version 3 or later.</p>"))

    def closeEvent(self, event):
        running = [m.name for m in self.machines.values()
                   if self.states.get(m.id, "off") != "off"]
        if running and QMessageBox.question(
                self, "Machines still running",
                ", ".join(running) + (" is" if len(running) == 1 else " are")
                + " still running and will keep running after Tux VM closes.\n\n"
                "Close Tux VM?") != QMessageBox.StandardButton.Yes:
            event.ignore()
            return
        event.accept()




def main():
    app = QApplication(sys.argv)
    app.setApplicationName("tuxvm")
    app.setApplicationDisplayName("Tux VM")
    app.setDesktopFileName("tuxvm")
    key = f"tuxvm-{os.getuid()}"
    probe = QLocalSocket()                              # only one copy at a time
    probe.connectToServer(key)
    if probe.waitForConnected(300):
        return 0
    QLocalServer.removeServer(key)
    server = QLocalServer()
    server.listen(key)
    window = MainWindow()

    def raise_window():
        server.nextPendingConnection()
        window.showNormal()
        window.raise_()
        window.activateWindow()
    server.newConnection.connect(raise_window)
    window.show()
    return app.exec()
