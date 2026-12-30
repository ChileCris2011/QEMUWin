from PyQt6.QtWidgets import (
    QWizardPage, QVBoxLayout,
    QPushButton, QListWidget, QLabel
)
from frontend.create_wizard.dialogs.add_media_dialog import AddMediaDialog

class PageInstall(QWizardPage):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTitle("Installation Media")

        layout = QVBoxLayout()

        self.media = []

        self.media_list = QListWidget()
        layout.addWidget(self.media_list)

        self.toomuchfloppys = QLabel("⚠️ You can add up to 2 Floppy Drives")
        layout.addWidget(self.toomuchfloppys)
        self.toomuchfloppys.hide()

        add_btn = QPushButton("Add Media")
        add_btn.clicked.connect(self.add_media)

        remove_btn = QPushButton("Remove Selected")
        remove_btn.clicked.connect(self.remove_media)

        layout.addWidget(add_btn)
        layout.addWidget(remove_btn)

        self.setLayout(layout)

    def add_media(self):
        dialog = AddMediaDialog(self._count_floppys() < 2, self)
        if dialog.exec():
            data = dialog.get_data()
            display = f"[{data['type']}] {data['path']} | {data['bus']}"
            self.media.append(data)
            self.media_list.addItem(display)
        self._update_floppy_warning()

    def remove_media(self):
        row = self.media_list.currentRow()
        if row >= 0:
            self.media_list.takeItem(row)
            self.media.pop(row)
            self._update_floppy_warning()

    def _count_floppys(self):
        return sum(media["type"] == "Floppy" for media in self.media)

    def _update_floppy_warning(self):
        self.toomuchfloppys.setVisible(self._count_floppys() >= 2)

    def get_data(self):
        return {"media": [dict(media) for media in self.media]}