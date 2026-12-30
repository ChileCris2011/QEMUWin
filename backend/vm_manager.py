from backend.config_manager import ConfigManager
from backend.vm_process import VMProcess
from backend.vm_state import VMState
from backend.port_manager import PortManager

import subprocess, os, logging


class VMManager:
    def __init__(self, app):
        self.config = ConfigManager()
        self.processes = {}
        self.port_manager = PortManager()

        self.app = app

        self.on_vm_state_changed = None
        self.vm_stopped = None

    def list_vms(self):
        return self.config.list_vms()

    def vm_exists(self, name):
        return name in self.config.list_vms()

    def create_vm(self, name, data):
        if self.vm_exists(name):
            raise ValueError("VM already exists")
        
        data = self._prepare_storage(data)

        self.config.save_vm(name, data)

    def edit_vm(self, name, data):
        if not self.vm_exists(name):
            raise ValueError("VM does not exist")

        if name in self.processes:
            raise RuntimeError("Cannot edit running VM")
        
        new_name = data.get("name")
        if not new_name or not new_name.strip():
            raise ValueError("You must specify a VM name")

        if new_name != name:
            if self.vm_exists(new_name):
                raise ValueError(f"A VM named '{new_name}' already exists")
            self.config.rename_vm(name, data)
        else:
            self.config.save_vm(name, data)

    def delete_vm(self, name):
        if name in self.processes:
            raise RuntimeError("Cannot delete running VM")

        self.config.delete_vm(name)

    def restore_vms(self):
        restored = {}
        vms = self.list_vms()
        for name in vms:
            logging.debug(f"Trying to restore VM {name}")
            config = self.config.load_vm(name)
            vm = VMProcess(name, config, None)
            logging.debug("...")
            result = vm.restore_vm()
            if result:
                vm.on_state_changed = self._vm_state_changed
                vm.on_stopped = self._vm_stopped
                self.processes[name] = vm
                restored[name] = {
                    "config": config,
                    "process": vm
                }
                logging.info(f"Restored VM {name}")

                vm.on_state_changed(result.get("name"), VMState(result.get("state")))
        return restored

    def get_process_info(self, name):
        if name not in self.processes:
            return None

        vm = self.processes[name]
        return {
            "config": vm.config,
            "process": vm
        }

    def start_vm(self, name):
        if name in self.processes:
            return self.get_process_info(name)

        config = self.config.load_vm(name)
        if config.get("qmp_port"):
            qmp_port = config.get("qmp_port")
        else:
            qmp_port = self.port_manager.get_free_port(4444)


        vm = VMProcess(name, config, qmp_port)
        vm.on_state_changed = self._vm_state_changed
        vm.on_stopped = self._vm_stopped

        self.processes[name] = vm

        print(self.processes)

        try:
            vm.start()
        except Exception:
            self._remove_process(vm)
            raise

        return {
            "config": config,
            "process": vm
        }
    
    def pause_vm(self, name):
        if name in self.processes:
            self.processes[name].pause()
    
    def resume_vm(self, name):
        if name in self.processes:
            self.processes[name].resume()

    def change_media(self, name, media):
        if name in self.processes:
            self.processes[name].change_media(media)

    def stop_vm(self, name):
        if name in self.processes:
            self.processes[name].stop()

    def kill_vm(self, name):
        if name in self.processes:
            self.processes[name].quit()

    def _vm_state_changed(self, name, state):
        if self.on_vm_state_changed:
            self.on_vm_state_changed(name, state)

    def _vm_stopped(self, vm):
        if self._remove_process(vm) and self.vm_stopped:
            self.vm_stopped(vm.name)

    def _remove_process(self, vm):
        # The name may already belong to a newer process of the same VM.
        if self.processes.get(vm.name) is not vm:
            return False

        self.port_manager.release_port(vm.qmp_port)
        del self.processes[vm.name]
        return True

    def get_state(self, name):
        if name in self.processes:
            return self.processes[name].state
        return VMState.STOPPED
    
    def _prepare_storage(self, config):

        final_storage = []

        # Check every new disk before creating any of them.
        new_paths = set()
        for disk in config.get("storage", []):
            if disk.get("mode") == "create":
                path = self._new_disk_path(disk)
                key = os.path.normcase(os.path.abspath(path))
                if key in new_paths or os.path.exists(path):
                    raise FileExistsError(f"Disk image already exists: {path}")
                new_paths.add(key)

        dsk = 0
        for disk in config.get("storage", []):

            mode = disk.get("mode")

            if mode == "create":
                self._create_disk_file(disk)
                disk["path"] = self._new_disk_path(disk)
                disk.pop("size", None)
                disk.pop("fmat", None)
                disk.pop("name")

            disk["id"] = dsk
            dsk += 1
            # Delete creation tag
            disk.pop("mode", None)

            final_storage.append(disk)
        
        final_media = []
        cd = 0
        floppy = 0
        for media in config.get("media", []):
            if media["type"] == "CD-ROM":
                media["id"] = cd
                cd += 1
            elif media["type"] == "Floppy":
                media["id"] = floppy
                floppy += 1
                
            final_media.append(media)

        config["storage"] = final_storage
        config["media"] = final_media
        return config


    @staticmethod
    def _new_disk_path(disk):
        return os.path.normpath(os.path.join(disk["path"], f"{disk["name"]}.{disk["fmat"]}"))

    def _create_disk_file(self, disk):

        path = self._new_disk_path(disk)

        # qemu-img would silently overwrite it
        if os.path.exists(path):
            raise FileExistsError(f"Disk image already exists: {path}")

        size = disk["size"]
        fmt = disk["fmat"]

        # Make folder if it doesn't exist
        os.makedirs(os.path.dirname(path), exist_ok=True)

        from PyQt6.QtCore import QSettings

        setts = QSettings("QEMUWin", "QEMUWin")

        # qemu-img create

        cmd = []

        if setts.value("qemu/path", False):
            cmd += [
                os.path.join(setts.value("qemu/path"), "qemu-img.exe")
            ]
        else:
            cmd = [
                "qemu-img.exe"
            ]

        cmd += [
            "create",
            "-f", fmt,
            path,
            f"{size}G"
        ]

        try:
            command = subprocess.run(cmd, capture_output=True, text=True, creationflags=subprocess.CREATE_NO_WINDOW)
        except FileNotFoundError as e:
            logging.error("\'qemu-img\' is not accessible or doesn't exists")
            raise RuntimeError("\'qemu-img\' is not accessible or doesn't exist") from e

        if command.returncode != 0:
            logging.error(command.stderr)
            logging.error(command.stdout)
            raise RuntimeError(command.stderr or "Failed to create disk image")
        else:
            logging.debug(command.stdout)

        return path
