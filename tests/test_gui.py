import os
import unittest
from unittest.mock import MagicMock, patch

from support import AppTestCase, make_config

from PyQt6.QtWidgets import QApplication

from backend.single_instance import acquire_instance_lock
from backend.vm_manager import VMManager
from backend.vm_state import VMState
from frontend.create_wizard.pages.page_cpu_memory import PageCpuMemory
from frontend.create_wizard.pages.page_install import PageInstall
from frontend.edit_window.dialogs.pages.new_disk import NewDiskPage
from frontend.edit_window.pages.cpu_page import CpuPage
from gui.main_window import MainWindow

app = QApplication.instance() or QApplication([])


class GuiTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.manager = VMManager(app)
        self.manager.config.save_vm("A", make_config("A"))
        for target in ("gui.main_window.QMessageBox.warning",
                       "frontend.edit_window.edit_vm_window.QMessageBox.warning",
                       "frontend.edit_window.edit_vm_window.QMessageBox.information"):
            patcher = patch(target)
            patcher.start()
            self.addCleanup(patcher.stop)

    def window(self):
        window = MainWindow(self.manager, app)
        window.vm_list.setCurrentRow(0)
        return window

    def set_state(self, state):
        self.manager.processes["A"] = MagicMock(state=state)

    def test_running_vm_cannot_be_edited(self):
        window = self.window()
        self.set_state(VMState.RUNNING)
        window._edit_vm()
        self.assertFalse(hasattr(window, "edit_window"))

    def test_vm_started_while_editor_is_open_is_not_changed(self):
        window = self.window()
        window._edit_vm()
        editor = window.edit_window
        self.set_state(VMState.RUNNING)
        editor.pages[0].name.setText("B")
        editor.apply_changes()
        self.assertEqual(self.manager.list_vms(), ["A"])
        self.assertTrue(editor.isVisible())

        self.manager.processes.clear()
        editor.apply_changes()
        self.assertEqual(self.manager.list_vms(), ["B"])
        self.assertFalse(editor.isVisible())

    def test_editor_keeps_settings_without_a_page(self):
        extra = {"uuid": "some-uuid", "enable_whpx": True, "qmp_port": 5000}
        self.manager.config.save_vm("A", make_config("A", **extra))
        window = self.window()
        window._edit_vm()
        window.edit_window.pages[0].name.setText("B")
        window.edit_window.apply_changes()
        saved = self.manager.config.load_vm("B")
        self.assertEqual({key: saved.get(key) for key in extra}, extra)

    def test_stopping_vm_can_only_be_killed(self):
        window = self.window()
        self.set_state(VMState.STOPPING)
        window._update_buttons()
        self.assertTrue(window.btn_kill.isEnabled())
        for button in (window.btn_start, window.btn_pause, window.btn_edit, window.btn_delete):
            self.assertFalse(button.isEnabled())

    def test_app_starts_with_an_unreadable_config(self):
        with open("vms/bad.json", "w") as f:
            f.write("{")
        with patch("gui.main_window.ErrorDialog") as dialog, self.assertLogs(level="ERROR"):
            window = MainWindow(self.manager, app)
        self.assertEqual(window.vm_list.count(), 1)
        self.assertIn("bad.json", dialog.call_args.args[1])

    def test_cpu_models(self):
        page = PageCpuMemory()
        models = [page.cpu_model.itemText(i) for i in range(page.cpu_model.count())]
        self.assertFalse([model for model in models if model.startswith("EPIC")])
        self.assertEqual(page.get_data()["cpu"]["model"], "qemu64")
        old = CpuPage(make_config("A", cpu={"model": "EPIC-Genoa", "cores": 1}))
        self.assertEqual(old.get_data()["cpu"]["model"], "EPYC-Genoa")

    def test_only_one_instance_gets_the_lock(self):
        first = acquire_instance_lock()
        self.assertIsNotNone(first)
        self.assertIsNone(acquire_instance_lock())
        first.unlock()
        second = acquire_instance_lock()
        self.assertIsNotNone(second)
        second.unlock()

    def test_removed_install_media_is_not_attached(self):
        page = PageInstall()
        media = [
            {"type": "Floppy", "path": "a.img", "bus": "fdc"},
            {"type": "Floppy", "path": "b.img", "bus": "fdc"},
            {"type": "CD-ROM", "path": "C:/iso/a,b.iso", "bus": "ide"},
        ]
        with patch("frontend.create_wizard.pages.page_install.AddMediaDialog") as dialog:
            for item in media:
                dialog.return_value.get_data.return_value = item
                page.add_media()
            self.assertFalse(dialog.call_args.args[0])
            self.assertFalse(page.toomuchfloppys.isHidden())
        page.media_list.setCurrentRow(0)
        page.remove_media()
        self.assertEqual(page.get_data(), {"media": media[1:]})
        self.assertTrue(page.toomuchfloppys.isHidden())

    def test_new_disk_in_editor(self):
        data = {"mode": "create", "name": "new", "fmat": "raw", "path": os.getcwd(), "size": 1, "bus": "sata"}
        page = NewDiskPage(app)
        with (patch("frontend.create_wizard.dialogs.create_disk_dialog.CreateDiskDialog") as dialog,
              patch("backend.vm_manager.subprocess.run") as run,
              patch("frontend.edit_window.dialogs.pages.new_disk.QMessageBox.warning") as warning):
            run.return_value.returncode = 0
            dialog.return_value.get_data.return_value = data

            dialog.return_value.exec.return_value = 0
            page.new_disk()
            run.assert_not_called()
            self.assertEqual(page.get_data()["path"], "")

            dialog.return_value.exec.return_value = 1
            page.new_disk()
            path = os.path.join(os.getcwd(), "new.raw")
            self.assertEqual(page.get_data(), {"path": path, "bus": "sata"})
            warning.assert_not_called()

            open(path, "w").close()
            page.new_disk()
            warning.assert_called_once()
            self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
