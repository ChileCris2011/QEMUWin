import logging
import os
import shutil
import subprocess
import threading
import time
import traceback

from PyQt6.QtCore import QSettings

from backend.qmp_client import QMPClient
from backend.vm_meta import VMMetadata
from backend.vm_state import VMState
from gui.error_dialog import ErrorDialog


class VMProcess:
    AUDIO_BACKEND_ID = "qemuwin_audio"
    AUDIO_DEVICE_ARGS = {
        "ac97": ["-device", "AC97,audiodev={backend_id}"],
        "adlib": ["-device", "adlib,audiodev={backend_id}"],
        "cs4231a": ["-device", "cs4231a,audiodev={backend_id}"],
        "es1370": ["-device", "ES1370,audiodev={backend_id}"],
        "gus": ["-device", "gus,audiodev={backend_id}"],
        "hda": ["-device", "intel-hda", "-device", "hda-duplex,audiodev={backend_id}"],
        "sb16": ["-device", "sb16,audiodev={backend_id}"],
        "virtio": ["-device", "virtio-sound-pci,audiodev={backend_id}"],
    }

    NIC_MODELS = {
        "e1000", "igb", "ne2k_pci", "pcnet", "rtl8139",
        "tulip", "usb-net", "virtio-net-pci", "vmxnet3",
    }
    DEFAULT_NIC_MODEL = "e1000"

    # Images whose format is known from their extension. QEMU detects the rest.
    IMAGE_FORMATS = {".qcow2": "qcow2", ".raw": "raw", ".iso": "raw"}

    # Seconds to wait for the QMP greeting
    START_TIMEOUT = 60
    RESTORE_TIMEOUT = 5

    def __init__(self, name, config, qmp_port):
        self.name = name
        self.config = config
        self.qmp_port = qmp_port

        self.process = None
        self.state = VMState.STOPPED
        self.qmp = None

        self.metadata = VMMetadata("meta")

        self.killed = False

        self.on_state_changed = None
        self.on_stopped = None

    def _set_state(self, state):
        self.state = state

        if self.on_state_changed:
            self.on_state_changed(self.name, state)

    def start(self):
        if self.state != VMState.STOPPED:
            return

        self._set_state(VMState.STARTING)

        try:
            cmd = self._build_command()

            self.process = subprocess.Popen(
                cmd,
                creationflags=subprocess.CREATE_NO_WINDOW,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True
            )

            self.qmp = QMPClient("127.0.0.1", self.qmp_port)

            # Wait for QMP while also checking whether QEMU exited.
            deadline = time.time() + 15

            while time.time() < deadline:
                if self.process.poll() is not None:
                    stdout, stderr = self.process.communicate()

                    logging.error(f"QEMU exited with code {self.process.returncode} before QMP became available.\n{stderr}")

                    message = stderr.replace(f"{cmd[0]}: ", "")
                    raise RuntimeError(message[:1].upper() + message[1:])

                try:
                    if self.qmp._wait_for_qmp(port=self.qmp_port):
                        break
                except (ConnectionRefusedError, ConnectionResetError, OSError):
                    pass

                time.sleep(0.25)
            else:
                raise TimeoutError("Timed out waiting for VM QMP")

            self.qmp.connect(timeout=self.START_TIMEOUT)

            logging.info("VM Running")
            self._set_state(VMState.RUNNING)

            self.qmp.add_event_listener(self._handle_qmp_event)
            self._prefer_absolute_mouse()

            self.metadata.save(
                {
                    "name": self.name,
                    "qmp_port": self.qmp_port,
                    "pid": self.process.pid,
                    "started_by_manager": True,
                    "last_state": "RUNNING"
                },
                self.name
            )

            # Start monitoring only after startup succeeds.
            threading.Thread(
                target=self._monitor,
                daemon=True
            ).start()

        except ConnectionRefusedError as error:
            logging.error("Error connecting to VM's QMP")
            self._set_state(VMState.ERROR)
            self._terminate_failed_start()

            dialog = ErrorDialog(
                "Error Connecting to VM's QMP",
                "".join(traceback.format_exception(error))
            )
            dialog.exec()

            raise

        except Exception:
            self._set_state(VMState.ERROR)
            self._terminate_failed_start()
            raise

    def _build_command(self):
        settings = QSettings("QEMUWin", "QEMUWin")
        qemu_path = settings.value("qemu/path")

        if qemu_path:
            executable = os.path.join(
                str(qemu_path),
                "qemu-system-x86_64.exe"
            )
        else:
            executable = shutil.which("qemu-system-x86_64.exe")
            logging.debug("Using QEMU from environment PATH")

        if not executable or not os.path.exists(executable):
            raise FileNotFoundError("QEMU executable does not exist or can't be accessed")

        cmd = [executable]

        # VMs created by older versions don't have one
        system_uuid = self.config.get("uuid")
        if system_uuid:
            cmd += ["-uuid", str(system_uuid)]

        machine = self.config.get("machine")
        if machine == "pc-i440fx":
            machine = "pc"

        cmd += [
            "-m",
            str(self.config.get("memory")),
            "-machine",
            str(machine),
            "-qmp",
            f"tcp:127.0.0.1:{self.qmp_port},server,nowait"
        ]

        cpu_type = self.config.get("cpu") or {}
        # Older versions saved some EPYC models with a typo
        cpu_model = str(cpu_type.get("model", "qemu64")).replace("EPIC-", "EPYC-")
        cpu_cores = cpu_type.get("cores", 1)

        # Host CPU requires hardware acceleration.
        use_whpx = (
            cpu_model == "host"
            or bool(self.config.get("enable_whpx"))
        )

        if use_whpx:
            cmd += ["-accel", "whpx"]

        cmd += [
            "-cpu",
            str(cpu_model),
            "-smp",
            str(cpu_cores)
        ]

        controllers = set()

        for disk in self.config.get("storage") or []:
            disk_path = os.path.normpath(str(disk.get("path", "")))

            if not disk_path or not os.path.exists(disk_path):
                raise FileNotFoundError(
                    f"Storage path does not exist: {disk_path}"
                )

            disk_bus = disk.get("bus")
            disk_id = disk.get("id")

            if disk_bus == "virtio":
                if "virtio-scsi" not in controllers:
                    cmd += [
                        "-device",
                        "virtio-scsi-pci,id=virtio_scsi"
                    ]
                    controllers.add("virtio-scsi")

                cmd += [
                    "-drive",
                    f"{self._drive_file(disk_path)},if=none,id=disk{disk_id}",
                    "-device",
                    (
                        f"scsi-hd,drive=disk{disk_id},"
                        f"bus=virtio_scsi.0"
                    )
                ]

            elif disk_bus == "scsi":
                if "lsi-scsi" not in controllers:
                    cmd += [
                        "-device",
                        "lsi53c895a,id=lsi_scsi"
                    ]
                    controllers.add("lsi-scsi")

                cmd += [
                    "-drive",
                    f"{self._drive_file(disk_path)},if=none,id=disk{disk_id}",
                    "-device",
                    (
                        f"scsi-hd,drive=disk{disk_id},"
                        f"bus=lsi_scsi.0"
                    )
                ]

            elif disk_bus == "ide":
                cmd += [
                    "-drive",
                    f"{self._drive_file(disk_path)},if=ide"
                ]

            elif disk_bus == "sata":
                if "ahci" not in controllers:
                    cmd += [
                        "-device",
                        "ich9-ahci,id=ahci"
                    ]
                    controllers.add("ahci")

                cmd += [
                    "-drive",
                    f"{self._drive_file(disk_path)},if=none,id=disk{disk_id}",
                    "-device",
                    (
                        f"ide-hd,drive=disk{disk_id},"
                        f"bus=ahci.{disk_id}"
                    )
                ]

            else:
                raise ValueError(
                    f"Unsupported storage bus: {disk_bus}"
                )

        empty_values = {"Empty", "", " ", "empty", None}

        for media in self.config.get("media") or []:
            media_type = media.get("type")
            media_path = media.get("path")
            media_id = media.get("id")

            if media_type == "CD-ROM":
                if media_path not in empty_values:
                    media_path = os.path.normpath(str(media_path))

                    if not os.path.exists(media_path):
                        raise FileNotFoundError(
                            f"CD-ROM path does not exist: {media_path}"
                        )

                    cmd += [
                        "-drive",
                        (
                            f"media=cdrom,{self._drive_file(media_path)},"
                            f"if=ide,id=cdrom{media_id}"
                        )
                    ]
                else:
                    cmd += [
                        "-drive",
                        f"media=cdrom,if=ide,id=cdrom{media_id}"
                    ]

            elif media_type == "Floppy":
                if media_path not in empty_values:
                    media_path = os.path.normpath(str(media_path))

                    if not os.path.exists(media_path):
                        raise FileNotFoundError(
                            f"Floppy path does not exist: {media_path}"
                        )

                    cmd += [
                        "-drive",
                        (
                            f"{self._drive_file(media_path, 'raw')},"
                            f"if=floppy,id=floppy{media_id}"
                        )
                    ]
                else:
                    cmd += [
                        "-drive",
                        f"if=floppy,id=floppy{media_id}"
                    ]

        video = self.config.get("video") or {}
        video_model = video.get("model", "std")

        cmd += ["-vga", str(video_model)]

        self._add_audio_args(cmd)

        #if audio and audio != "None":
        #    cmd += [
        #        "-audio",
        #        f"driver=dsound,model={audio}"
        #    ]

        pointing_device = self.config.get("pointing_device", "usb-tablet")
        if pointing_device == "usb-tablet":
            cmd += [
                "-usb",
                "-device",
                "usb-tablet"
            ]
        elif pointing_device != "ps2":
            raise ValueError(f"Unsupported pointing device: {pointing_device}")

        self._add_network_args(cmd)

        boot_order = self.config.get("boot")
        if boot_order:
            cmd += ["-boot", str(boot_order)]

        extra_args = self.config.get("qargs")
        if extra_args:
            if isinstance(extra_args, list):
                cmd += [str(arg) for arg in extra_args]
            else:
                logging.warning(
                    "Ignoring qargs because it is not a list"
                )

        logging.debug(
            "Command generated: %s",
            subprocess.list2cmdline(cmd)
        )

        return cmd

    @classmethod
    def _drive_file(cls, path, default_format=None):
        """Return the -drive options that open an image file."""
        extension = os.path.splitext(path)[1].lower()
        image_format = cls.IMAGE_FORMATS.get(extension, default_format)

        # QEMU reads ",," as a comma that is part of the value
        option = f"file={path.replace(',', ',,')}"
        if image_format:
            option += f",format={image_format}"
        return option

    def _add_network_args(self, cmd):
        networks = self.config.get("network")
        if networks is None:
            return

        extra_args = self.config.get("qargs")
        if isinstance(extra_args, list) and any(
            str(arg).lstrip("-") in ("nic", "net", "netdev") and str(arg).startswith("-")
            for arg in extra_args
        ):
            logging.info("Network is configured by the additional QEMU args")
            return

        networks = [net for net in networks if net.get("type") != "None"]
        if not networks:
            # Without this, QEMU adds a default card with access to the network.
            cmd += ["-nic", "none"]
            return

        for index, net in enumerate(networks):
            net_type = net.get("type")
            if net_type != "User (NAT)":
                logging.warning("Network type %s is not supported yet. Using User (NAT)", net_type)

            model = net.get("model")
            if model not in self.NIC_MODELS:
                logging.warning("%s can't be used as a network card. Using %s", model, self.DEFAULT_NIC_MODEL)
                model = self.DEFAULT_NIC_MODEL

            if model == "usb-net" and "-usb" not in cmd:
                cmd += ["-usb"]

            cmd += [
                "-netdev", f"user,id=net{index}",
                "-device", f"{model},netdev=net{index}"
            ]

    def _add_audio_args(self, cmd):
        audio_model = self.config.get("audio")
        if not audio_model or audio_model == "None":
            return

        audio_model = audio_model.lower()
        device_args = self.AUDIO_DEVICE_ARGS.get(audio_model)

        if not device_args:
            raise ValueError(f"Unsupported audio device: {audio_model}")

        cmd += ["-audiodev", f"dsound,id={self.AUDIO_BACKEND_ID}"]
        cmd += [
            arg.format(backend_id=self.AUDIO_BACKEND_ID)
            for arg in device_args
        ]

    def _handle_qmp_event(self, event):
        event_name = event.get("event")
        logging.debug("Received QMP event: %s", event_name)

        if event_name == "SHUTDOWN" and not self.killed:
            if self.process:
                # QEMU may still be writing to the disks. _monitor finishes
                # the stop once the process exits.
                self._set_state(VMState.STOPPING)
            else:
                # Restored VMs have no process to wait for.
                self._finish(VMState.STOPPED)

        elif event_name == "STOP":
            if self.state != VMState.STOPPING:
                self._set_state(VMState.PAUSED)

        elif event_name == "RESUME":
            self._set_state(VMState.RUNNING)

    def restore_vm(self):
        data = self.metadata.load(self.name)

        if not data:
            self._set_state(VMState.STOPPED)
            return None

        qmp = None

        try:
            qmp_port = data["qmp_port"]
            logging.debug("Connecting to QMP:%s", qmp_port)

            qmp = QMPClient("127.0.0.1", qmp_port)
            qmp.connect(timeout=self.RESTORE_TIMEOUT)

            status = qmp.execute("query-status")
            run_state = status["return"]["status"]

            self.qmp = qmp
            self.qmp_port = qmp_port

            if run_state == "running":
                self._set_state(VMState.RUNNING)
                active_state = "running"

            elif run_state == "paused":
                self._set_state(VMState.PAUSED)
                active_state = "paused"

            else:
                logging.info(
                    "Restoring VM %s with QMP status %s as paused",
                    self.name,
                    run_state
                )
                self._set_state(VMState.PAUSED)
                active_state = "paused"

            self.qmp.add_event_listener(self._handle_qmp_event)
            self._prefer_absolute_mouse()

            return {
                "name": data["name"],
                "state": active_state
            }

        except TimeoutError:
            # Something is listening, so the VM may still be running. Keep the
            # metadata to be able to restore it later.
            logging.error("VM %s did not answer on QMP:%s", self.name, qmp_port)
            qmp.close()
            self._set_state(VMState.STOPPED)
            return None

        except Exception:
            logging.exception(
                "Failed to restore VM %s",
                self.name
            )
            if qmp:
                qmp.close()

        self.metadata.delete(self.name)
        self._set_state(VMState.STOPPED)

        return None

    def _prefer_absolute_mouse(self):
        if not self.qmp:
            return

        try:
            response = self.qmp.query_mice()
            mice = response.get("return", [])
            logging.debug("QEMU mouse devices: %s", mice)

            absolute_mouse = next(
                (mouse for mouse in mice if mouse.get("absolute")),
                None
            )

            if not absolute_mouse:
                logging.warning(
                    "QEMU did not report an absolute mouse device. "
                    "The guest will use relative PS/2 mouse input."
                )
                return

            if absolute_mouse.get("current"):
                logging.debug(
                    "QEMU is already using absolute mouse input: %s",
                    absolute_mouse.get("name")
                )
                return

            self.qmp.set_mouse(absolute_mouse["index"])
            logging.debug(
                "Selected absolute QEMU mouse input: %s",
                absolute_mouse.get("name")
            )

        except Exception:
            logging.error("Failed to query or select QEMU mouse device")

    def _monitor(self):
        if not self.process:
            return

        stdout, stderr = self.process.communicate()
        code = self.process.returncode

        # Handle the last events first, so none can change the final state.
        if self.qmp:
            self.qmp.wait_closed(timeout=2)

        if self.state == VMState.STOPPING:
            final_state = VMState.STOPPED
        elif code != 0:
            final_state = VMState.ERROR
        elif self.killed:
            final_state = VMState.KILLED
        else:
            final_state = VMState.STOPPED

        self._finish(final_state)

        if stdout:
            logging.debug("QEMU stdout:\n%s", stdout)

        if code != 0:
            logging.error(
                "QEMU exited with code %s\n%s",
                code,
                stderr
            )
        elif stderr:
            logging.warning("QEMU stderr:\n%s", stderr)

    def _finish(self, final_state):
        # Clean up before reporting the state: once the VM is seen as stopped
        # it can be started again under the same name.
        try:
            self.metadata.delete(self.name)
        except OSError:
            logging.exception("Failed to delete metadata of VM %s", self.name)

        if self.on_stopped:
            self.on_stopped(self)

        self._set_state(final_state)

    def _terminate_failed_start(self):
        if self.qmp:
            try:
                self.qmp.close()
            except Exception:
                logging.exception(
                    "Failed to close QMP connection"
                )

            self.qmp = None

        if self.process and self.process.poll() is None:
            try:
                self.process.terminate()
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
            except Exception:
                logging.exception(
                    "Failed to terminate QEMU process"
                )

    def pause(self):
        if self.qmp:
            try:
                self.qmp.pause()
            except Exception as error:
                raise RuntimeError(
                    "Failed to pause VM"
                ) from error

    def resume(self):
        if self.qmp:
            try:
                self.qmp.resume()
            except Exception as error:
                raise RuntimeError(
                    "Failed to resume VM"
                ) from error

    def change_media(self, media):
        if not self.qmp:
            return

        try:
            media_type = media.get("type")
            media_id = media.get("id")
            path = media.get("path")

            if media_type == "CD-ROM":
                device = f"cdrom{media_id}"

            elif media_type == "Floppy":
                device = f"floppy{media_id}"

            else:
                raise ValueError(
                    f"Unsupported removable media type: {media_type}"
                )

            response = self.qmp.change_medium(device, path)

            if "error" in response:
                description = response["error"].get(
                    "desc",
                    "Unknown QMP error"
                )
                raise RuntimeError(description)

        except Exception as error:
            raise RuntimeError(
                "Failed to change VM media"
            ) from error

        from backend.config_manager import ConfigManager

        config_manager = ConfigManager()
        new_media = []

        for existing_media in self.config["media"]:
            if (
                existing_media["type"] == media_type
                and int(existing_media["id"]) == int(media_id)
            ):
                existing_media["path"] = path

            new_media.append(existing_media)

        self.config["media"] = new_media
        config_manager.save_vm(self.name, self.config)

    def stop(self):
        if self.qmp:
            try:
                self.qmp.shutdown()
            except Exception as error:
                raise RuntimeError(
                    "Failed to send shutdown signal to VM"
                ) from error

    def quit(self):
        if self.qmp:
            try:
                self.killed = True
                self.qmp.quit()
            except Exception as error:
                raise RuntimeError(
                    "Failed to end VM process"
                ) from error
