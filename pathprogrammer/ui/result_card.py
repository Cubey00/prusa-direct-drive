"""The answer of one Focus-Field scan: what it says, how sure it is and what to do next."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout

from focusfield.result import card
from .collapsible import CollapsibleBox


class ResultCard(QFrame):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.StyledPanel)
        layout = QVBoxLayout(self)
        self.title, self.note, self.lines, self.next, self.reasons = (QLabel() for _ in range(5))
        self.title.setStyleSheet("font-size: 22px; font-weight: 600;")
        self.next.setStyleSheet("font-weight: 600;")
        for label in (self.title, self.note, self.lines, self.next, self.reasons):
            label.setWordWrap(True)
            label.setTextFormat(Qt.PlainText)
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.why = CollapsibleBox("Why provisional?", self.reasons)
        for widget in (self.title, self.note, self.lines, self.next, self.why):
            layout.addWidget(widget)
        self.clear()

    def clear(self):
        self._show(dict(title="No scans yet", note="", lines=[], next="", reasons=[]))

    def show_run(self, summary, manifest):
        """`summary`: the run's analysis.json, None when it is not analyzed."""
        self._show(card(summary, manifest))

    def _show(self, text):
        self.title.setText(text["title"])
        self.next.setText(f"Next: {text['next']}")
        for label, value in ((self.note, text["note"]), (self.lines, "\n".join(text["lines"]))):
            label.setText(value)
            label.setVisible(bool(value))
        self.next.setVisible(bool(text["next"]))
        self.reasons.setText("\n".join(f"• {r}" for r in text["reasons"]))
        self.why.setVisible(bool(text["reasons"]))
