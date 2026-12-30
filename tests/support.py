"""Shared test setup: no registry access, no real QEMU, and temporary folders."""

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import PyQt6.QtCore

SETTINGS = {}


class FakeSettings:
    def __init__(self, *args):
        pass

    def value(self, key, default=None):
        return SETTINGS.get(key, default)

    def setValue(self, key, value):
        SETTINGS[key] = value


# Must happen before the application modules import QSettings.
PyQt6.QtCore.QSettings = FakeSettings


def make_config(name, **changes):
    config = {
        "name": name, "version": 2, "machine": "q35", "firmware": "BIOS", "boot": "c",
        "cpu": {"model": "qemu64", "cores": 1}, "memory": 64,
        "storage": [], "media": [], "network": [{"type": "User (NAT)", "model": "e1000"}],
        "audio": "None", "video": {"model": "std", "connection": "QEMU"}, "qargs": [],
    }
    config.update(changes)
    return config


class AppTestCase(unittest.TestCase):
    """Runs in an empty folder that also holds a fake QEMU executable."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(directory.name)

        self.qemu_dir = os.path.join(os.getcwd(), "qemu")
        os.mkdir(self.qemu_dir)
        self.qemu = os.path.join(self.qemu_dir, "qemu-system-x86_64.exe")
        open(self.qemu, "w").close()

        SETTINGS.clear()
        SETTINGS.update({"qemu/path": self.qemu_dir, "theme/mode": "dark"})
