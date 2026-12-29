import unittest
from unittest.mock import MagicMock, patch

from support import AppTestCase, make_config

from PyQt6.QtWidgets import QApplication

from backend.vm_manager import VMManager
from backend.vm_state import VMState
from frontend.create_wizard.pages.page_cpu_memory import PageCpuMemory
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
        old = CpuPage(make_config("A", cpu={"model": "EPIC-Genoa", "cores": 1}))
        self.assertEqual(old.get_data()["cpu"]["model"], "EPYC-Genoa")


if __name__ == "__main__":
    unittest.main()
