from PyQt6.QtWidgets import QComboBox, QFormLayout, QWidget


class PointingDevicePage(QWidget):
    def __init__(self, config):
        super().__init__()

        self.pointing_device = QComboBox()
        self.pointing_device.addItem("USB Tablet (absolute)", "usb-tablet")
        self.pointing_device.addItem("PS/2 Mouse (relative)", "ps2")

        current_device = config.get("pointing_device", "usb-tablet")
        index = self.pointing_device.findData(current_device)
        if index >= 0:
            self.pointing_device.setCurrentIndex(index)

        layout = QFormLayout()
        layout.addRow("Pointing Device:", self.pointing_device)
        self.setLayout(layout)

    def get_data(self):
        return {"pointing_device": self.pointing_device.currentData()}
