import os
import socket
import threading
import unittest
from unittest.mock import MagicMock, patch

from support import SETTINGS, AppTestCase, make_config

from backend.qmp_client import QMPClient
from backend.vm_manager import VMManager
from backend.vm_process import VMProcess
from backend.vm_state import VMState


class FakeProcess:
    """A QEMU process that runs until exit() is called."""

    def __init__(self):
        self.returncode = None
        self._exited = threading.Event()

    def exit(self, code=0):
        self.returncode = code
        self._exited.set()

    def communicate(self):
        self._exited.wait(10)
        return "", ""


class CommandTests(AppTestCase):
    def command(self, **changes):
        return VMProcess("A", make_config("A", **changes), 4444)._build_command()

    def network_args(self, **changes):
        command = self.command(**changes)
        start = command.index("-vga") + 2
        if "usb-tablet" in command:
            start = command.index("usb-tablet") + 1
        return command[start:command.index("-boot")]

    def test_no_network_disables_default_card(self):
        for network in ([], [{"type": "None", "model": "e1000"}]):
            with self.subTest(network=network):
                self.assertEqual(self.network_args(network=network), ["-nic", "none"])

    def test_selected_cards_are_used(self):
        network = [
            {"type": "User (NAT)", "model": "rtl8139"},
            {"type": "None", "model": "e1000"},
            {"type": "User (NAT)", "model": "usb-net"},
        ]
        self.assertEqual(self.network_args(network=network), [
            "-netdev", "user,id=net0", "-device", "rtl8139,netdev=net0",
            "-netdev", "user,id=net1", "-device", "usb-net,netdev=net1",
        ])

    def test_usb_card_gets_a_usb_bus_without_the_tablet(self):
        network = [{"type": "User (NAT)", "model": "usb-net"}] * 2
        self.assertEqual(self.network_args(network=network, pointing_device="ps2"), [
            "-usb",
            "-netdev", "user,id=net0", "-device", "usb-net,netdev=net0",
            "-netdev", "user,id=net1", "-device", "usb-net,netdev=net1",
        ])

    def test_uuid_is_optional(self):
        self.assertNotIn("-uuid", self.command())
        self.assertNotIn("-uuid", self.command(uuid=None))
        command = self.command(uuid="some-uuid")
        self.assertEqual(command[command.index("-uuid") + 1], "some-uuid")

    def test_unsupported_choices_fall_back_with_a_warning(self):
        for net in ({"type": "Bridged", "model": "e1000"}, {"type": "User (NAT)", "model": "rocker"}):
            with self.subTest(net=net), self.assertLogs(level="WARNING"):
                self.assertEqual(self.network_args(network=[net]),
                                 ["-netdev", "user,id=net0", "-device", "e1000,netdev=net0"])

    def test_network_in_extra_args_wins(self):
        for args in (["-nic", "user"], ["--netdev", "user,id=x"], ["-net", "none"]):
            with self.subTest(args=args):
                self.assertEqual(self.network_args(qargs=args), [])
        self.assertNotEqual(self.network_args(qargs=["-name", "nic"]), [])

    def test_qemu_is_found_in_path(self):
        SETTINGS["qemu/path"] = ""
        with patch.dict(os.environ, {"PATH": self.qemu_dir}):
            self.assertEqual(os.path.normcase(self.command()[0]), os.path.normcase(self.qemu))
        with patch.dict(os.environ, {"PATH": ""}), self.assertRaises(FileNotFoundError):
            self.command()

    def drives(self, **changes):
        command = self.command(**changes)
        return [command[i + 1] for i, arg in enumerate(command) if arg == "-drive"]

    def test_disk_format_comes_from_the_extension(self):
        cases = {"a.qcow2": ",format=qcow2", "a.RAW": ",format=raw", "a.img": "", "a,b.raw": ",format=raw"}
        for bus in ("virtio", "scsi", "ide", "sata"):
            for name, expected in cases.items():
                open(name, "w").close()
                with self.subTest(bus=bus, name=name):
                    drive, = self.drives(storage=[{"path": name, "bus": bus, "id": 0}])
                    self.assertTrue(drive.startswith(f"file={name.replace(',', ',,')}{expected},if="), drive)

    def test_media_format(self):
        for name in ("a,b.iso", "a.img"):
            open(name, "w").close()
        self.assertEqual(self.drives(media=[
            {"type": "CD-ROM", "path": "a,b.iso", "id": 0},
            {"type": "CD-ROM", "path": "a.img", "id": 1},
            {"type": "Floppy", "path": "a.img", "id": 0},
            {"type": "CD-ROM", "path": "Empty", "id": 2},
        ]), [
            "media=cdrom,file=a,,b.iso,format=raw,if=ide,id=cdrom0",
            "media=cdrom,file=a.img,if=ide,id=cdrom1",
            "file=a.img,format=raw,if=floppy,id=floppy0",
            "media=cdrom,if=ide,id=cdrom2",
        ])

    def test_old_epyc_typo_is_corrected(self):
        self.assertIn("EPYC-Genoa", self.command(cpu={"model": "EPIC-Genoa", "cores": 1}))


class BusyQmpTests(AppTestCase):
    """The port accepts connections but never answers, as when QEMU has another client."""

    def setUp(self):
        super().setUp()
        server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(server.close)
        self.port = server.getsockname()[1]

    def test_connect_times_out(self):
        client = QMPClient("127.0.0.1", self.port)
        self.addCleanup(client.close)
        with self.assertRaises(TimeoutError):
            client.connect(timeout=0.2)

    def test_restore_gives_up_but_keeps_metadata(self):
        manager = VMManager(None)
        manager.config.save_vm("A", make_config("A"))
        VMProcess("A", {}, None).metadata.save({"name": "A", "qmp_port": self.port}, "A")
        with patch.object(VMProcess, "RESTORE_TIMEOUT", 0.2), self.assertLogs(level="ERROR"):
            self.assertEqual(manager.restore_vms(), {})
        self.assertEqual(os.listdir("meta"), ["A.json"])


class LifecycleTests(AppTestCase):
    def setUp(self):
        super().setUp()
        self.manager = VMManager(None)
        self.states = []
        self.manager.on_vm_state_changed = lambda name, state: self.states.append(state)

    def running_vm(self):
        vm = VMProcess("A", make_config("A"), 4444)
        vm.on_state_changed = self.manager._vm_state_changed
        vm.on_stopped = self.manager._vm_stopped
        vm.process = FakeProcess()
        vm.state = VMState.RUNNING
        vm.metadata.save({"name": "A", "qmp_port": 4444}, "A")
        self.manager.processes["A"] = vm
        return vm

    def test_vm_is_tracked_until_process_exits(self):
        vm = self.running_vm()
        vm._handle_qmp_event({"event": "SHUTDOWN"})
        vm._handle_qmp_event({"event": "STOP"})
        self.assertEqual(self.manager.get_state("A"), VMState.STOPPING)
        self.assertIs(self.manager.start_vm("A")["process"], vm)

        vm.process.exit()
        vm._monitor()
        self.assertEqual(self.manager.processes, {})
        self.assertEqual(self.states[-1], VMState.STOPPED)
        self.assertEqual(os.listdir("meta"), [])

    def test_exit_states(self):
        for code, killed, expected in ((0, False, VMState.STOPPED), (0, True, VMState.KILLED), (1, False, VMState.ERROR)):
            with self.subTest(expected=expected):
                vm = self.running_vm()
                vm.killed = killed
                vm.process.exit(code)
                vm._monitor()
                self.assertEqual(self.states[-1], expected)
                self.assertEqual(self.manager.get_state("A"), VMState.STOPPED)

    def test_last_events_are_handled_before_the_final_state(self):
        vm = self.running_vm()
        vm.qmp = MagicMock()
        vm.qmp.wait_closed.side_effect = lambda timeout: vm._handle_qmp_event({"event": "SHUTDOWN"})
        vm.process.exit()
        vm._monitor()
        self.assertEqual(self.states, [VMState.STOPPING, VMState.STOPPED])

    def test_old_process_cannot_remove_a_newer_one(self):
        old = self.running_vm()
        new = self.running_vm()
        self.manager._vm_stopped(old)
        self.assertIs(self.manager.processes["A"], new)

    def test_restored_vm_stops_on_shutdown_event(self):
        vm = self.running_vm()
        vm.process = None
        vm._handle_qmp_event({"event": "SHUTDOWN"})
        self.assertEqual(self.manager.processes, {})
        self.assertEqual(self.states, [VMState.STOPPED])

    def test_mouse_selection_logs_no_error(self):
        vm = self.running_vm()
        for current in (True, False):
            vm.qmp = MagicMock()
            vm.qmp.query_mice.return_value = {"return": [{"absolute": True, "current": current, "index": 3}]}
            with self.subTest(current=current), self.assertNoLogs(level="WARNING"):
                vm._prefer_absolute_mouse()


if __name__ == "__main__":
    unittest.main()
