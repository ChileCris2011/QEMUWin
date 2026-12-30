import os
import unittest
from unittest.mock import patch

from support import AppTestCase, make_config

from backend.vm_manager import VMManager
from backend.vm_meta import VMMetadata


class ConfigTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.manager = VMManager(None)
        self.config = self.manager.config

    def test_rename_keeps_other_vm(self):
        self.config.save_vm("A", make_config("A", memory=1))
        self.config.save_vm("B", make_config("B", memory=2))
        with self.assertRaises(ValueError):
            self.manager.edit_vm("A", make_config("B", memory=1))
        self.assertEqual(self.config.load_vm("A")["memory"], 1)
        self.assertEqual(self.config.load_vm("B")["memory"], 2)

    def test_rename_moves_config(self):
        self.config.save_vm("A", make_config("A"))
        self.manager.edit_vm("A", make_config("C", memory=3))
        self.assertEqual(self.manager.list_vms(), ["C"])
        self.assertEqual(self.config.load_vm("C")["memory"], 3)
        self.assertTrue(os.path.exists("vms/C.json"))

    def test_empty_name_is_rejected(self):
        self.config.save_vm("A", make_config("A"))
        for name in ("", "  ", None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.manager.edit_vm("A", make_config(name))
        self.assertEqual(self.manager.list_vms(), ["A"])

    def test_failed_save_keeps_old_config(self):
        self.config.save_vm("A", make_config("A", memory=1))
        for name in ("A", "B"):
            with self.subTest(name=name), patch("backend.config_manager.os.replace", side_effect=OSError):
                with self.assertRaises(OSError):
                    self.manager.edit_vm("A", make_config(name, memory=2))
            self.assertEqual(self.config.load_vm("A")["memory"], 1)
            self.assertFalse(os.path.exists("vms/A.json.tmp"))

    def test_unreadable_configs_are_skipped_and_kept(self):
        self.config.save_vm("Good", make_config("Good"))
        contents = {"cut": b'{"name": "cut", ', "list": b"[]", "binary": b"\xff\xfe\x00", "number": b'{"name": 5}'}
        for name, content in contents.items():
            with open(f"vms/{name}.json", "wb") as f:
                f.write(content)
        self.assertEqual(self.manager.list_vms(), ["Good"])
        self.assertEqual(len(self.config.list_unreadable_files()), len(contents))

        self.manager.create_vm("cut", make_config("cut"))
        with open("vms/cut.json", "rb") as f:
            self.assertEqual(f.read(), contents["cut"])

    def test_unreadable_metadata_does_not_stop_restore(self):
        self.config.save_vm("A", make_config("A"))
        os.makedirs("meta", exist_ok=True)
        with open("meta/A.json", "w") as f:
            f.write("{")
        with self.assertLogs(level="ERROR"):
            self.assertEqual(self.manager.restore_vms(), {})
        VMMetadata("meta").save({"name": "A", "qmp_port": 1}, "A")
        self.assertEqual(VMMetadata("meta").load("A")["qmp_port"], 1)


class DiskTests(AppTestCase):
    def disk(self, name):
        return {"mode": "create", "name": name, "fmat": "raw", "path": os.getcwd(), "size": 1, "bus": "virtio"}

    def test_existing_image_is_never_overwritten(self):
        with open("old.raw", "w") as f:
            f.write("precious")
        manager = VMManager(None)
        with patch("backend.vm_manager.subprocess.run") as run:
            with self.assertRaises(FileExistsError):
                manager._create_disk_file(self.disk("old"))
            # The first disk must not be created if the second one can't be.
            with self.assertRaises(FileExistsError):
                manager.create_vm("A", make_config("A", storage=[self.disk("new"), self.disk("old")]))
            with self.assertRaises(FileExistsError):
                manager.create_vm("A", make_config("A", storage=[self.disk("same"), self.disk("SAME")]))
            run.assert_not_called()
        with open("old.raw") as f:
            self.assertEqual(f.read(), "precious")
        self.assertEqual(manager.list_vms(), [])

    def test_new_disk_path_is_saved(self):
        manager = VMManager(None)
        with patch("backend.vm_manager.subprocess.run") as run:
            run.return_value.returncode = 0
            manager.create_vm("A", make_config("A", storage=[self.disk("new")]))
        saved = manager.config.load_vm("A")["storage"]
        self.assertEqual(saved, [{"path": os.path.join(os.getcwd(), "new.raw"), "bus": "virtio", "id": 0}])


if __name__ == "__main__":
    unittest.main()
