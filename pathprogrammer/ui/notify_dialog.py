"""'Notifications...': the ntfy topic that 'Print and measure' reports to (notify.py).
Kept in this laptop's QSettings only: the topic works as a password."""
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QApplication, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel,
                               QLineEdit, QPushButton, QVBoxLayout)

import notify

KEY_SERVER, KEY_TOPIC = "ntfy/server", "ntfy/topic"


def ntfy_config(settings):
    """(server, topic) from QSettings, or None when no valid topic is set up."""
    try:
        return notify.check(settings.value(KEY_SERVER, notify.DEFAULT_SERVER),
                            settings.value(KEY_TOPIC, ""))
    except notify.NotifyError:
        return None


class Notifier(QObject):
    """Sends in the background; failed(message) arrives on the Qt thread."""
    failed = Signal(str)

    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.settings = settings

    def configured(self):
        return ntfy_config(self.settings) is not None

    def send(self, text, title, priority=3, tags=()):
        """False when no topic is set up (nothing sent)."""
        cfg = ntfy_config(self.settings)
        if cfg is None:
            return False
        notify.send_async(*cfg, text, title, priority, tags,
                          done=lambda err: err and self.failed.emit(err))
        return True


class NotifyDialog(QDialog):
    def __init__(self, settings, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Notifications (ntfy)")
        self.settings = settings
        self.server = QLineEdit(settings.value(KEY_SERVER, notify.DEFAULT_SERVER))
        self.topic = QLineEdit(settings.value(KEY_TOPIC, ""))
        self.topic.setPlaceholderText("press New topic")
        self.topic.setMinimumWidth(320)
        new = QPushButton("New topic")
        new.setToolTip("Make a long random topic name: anyone who knows it can read and send messages")
        new.clicked.connect(lambda: self.topic.setText(notify.new_topic()))
        copy = QPushButton("Copy")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.topic.text().strip()))
        row = QHBoxLayout()
        row.addWidget(self.topic, 1)
        row.addWidget(new)
        row.addWidget(copy)
        form = QFormLayout()
        form.addRow("Server", self.server)
        form.addRow("Topic", row)
        hint = QLabel("'Print and measure' sends a message to this topic when it is done or when it stops "
                      "with a problem. In the ntfy app on your phone: + (Subscribe to topic), type exactly "
                      "this topic, leave the server on ntfy.sh. Treat the topic as a password: it is "
                      "saved on this computer only. The laptop needs internet (Wi-Fi) to send.")
        hint.setWordWrap(True)
        hint.setStyleSheet("color: gray;")
        self.test_btn = QPushButton("Send test message")
        self.test_btn.clicked.connect(self.test)
        self.result_label = QLabel("")
        self.result_label.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(form)
        lay.addWidget(hint)
        lay.addWidget(self.test_btn)
        lay.addWidget(self.result_label)
        lay.addWidget(buttons)

    def _show(self, text, ok):
        self.result_label.setStyleSheet(f"color: {'#1b7a1b' if ok else '#c00000'};")
        self.result_label.setText(text)

    def test(self):
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            notify.send(self.server.text(), self.topic.text(), "Test from the touch path programmer: "
                        "notifications work.", title="Printer test", tags=("white_check_mark",))
            self._show("Sent. It should be on your phone within a few seconds.", True)
        except notify.NotifyError as e:
            self._show(str(e), False)
        finally:
            QApplication.restoreOverrideCursor()

    def save(self):
        topic = self.topic.text().strip()
        if topic:
            try:
                notify.check(self.server.text(), topic)
            except notify.NotifyError as e:
                self._show(str(e), False)
                return
        self.settings.setValue(KEY_SERVER, self.server.text().strip() or notify.DEFAULT_SERVER)
        self.settings.setValue(KEY_TOPIC, topic)
        self.accept()
