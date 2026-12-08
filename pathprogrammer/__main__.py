import os
import sys
import tempfile
from pathlib import Path

from PySide6.QtGui import QColor, QIcon, QPalette
from PySide6.QtWidgets import QApplication, QLabel, QMessageBox

from sleep_inhibitor import GUIDANCE, SleepInhibitor, SleepInhibitionError

from .ui.main_window import MainWindow
from .ui.style import APP_STYLESHEET


def light_palette():
    p = QPalette()
    for role, color in ((QPalette.Window, "#f5f5f5"), (QPalette.WindowText, "#1a1a1a"),
                        (QPalette.Base, "#ffffff"), (QPalette.AlternateBase, "#f0f0f0"),
                        (QPalette.Text, "#1a1a1a"), (QPalette.Button, "#ffffff"),
                        (QPalette.ButtonText, "#1a1a1a"), (QPalette.Highlight, "#cfe3ff"),
                        (QPalette.HighlightedText, "#1a1a1a"), (QPalette.ToolTipBase, "#ffffff"),
                        (QPalette.ToolTipText, "#1a1a1a"), (QPalette.PlaceholderText, "#888888"),
                        (QPalette.Light, "#ffffff"), (QPalette.Midlight, "#d8d8d8"),
                        (QPalette.Mid, "#a8a8a8"), (QPalette.Dark, "#7a7a7a"), (QPalette.Shadow, "#505050")):
        p.setColor(role, QColor(color))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, QColor("#a0a0a0"))
    return p


ICON = Path(__file__).resolve().parent.parent / "assets" / "icon.png"
CONSOLE_LOG = Path(tempfile.gettempdir()) / "touch-path-programmer.log"


def give_output_a_place():
    """Started without a console (the shortcut runs pythonw) sys.stdout/stderr are None, and any
    library that prints crashes: the MNIST 3D import died on the download progress bar
    ('NoneType' object has no attribute 'write'). Send that output to CONSOLE_LOG instead."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        if CONSOLE_LOG.exists() and CONSOLE_LOG.stat().st_size > 5_000_000:
            CONSOLE_LOG.unlink()
        log = open(CONSOLE_LOG, "a", encoding="utf-8", errors="replace", buffering=1)
    except OSError:
        log = open(os.devnull, "w", encoding="utf-8")
    sys.stdout = sys.stdout or log
    sys.stderr = sys.stderr or log


def main():
    give_output_a_place()
    if sys.platform == "win32":          # own taskbar button with our icon, not python's
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("TUDelft.TouchPathProgrammer")
        except Exception:
            pass
    app = QApplication(sys.argv)
    app.setApplicationDisplayName("Touch path programmer")
    if ICON.exists():
        app.setWindowIcon(QIcon(str(ICON)))
    app.setStyle("Fusion")             # follows the palette, unlike the native style in Windows dark mode
    app.setPalette(light_palette())
    app.setStyleSheet(APP_STYLESHEET)
    inhibitor = SleepInhibitor()
    try:
        inhibitor.acquire()
    except SleepInhibitionError as exc:
        QMessageBox.critical(None, "Sleep prevention unavailable", f"{exc}\n\n"
                             "The application will not start. Check your OS power management "
                             f"and installed requirements.\n\n{GUIDANCE}")
        return 1
    try:
        win = MainWindow()
        status = QLabel("Sleep prevention requested")
        status.setToolTip(f"{inhibitor.backend}. {GUIDANCE}")
        win.statusBar().addPermanentWidget(status)
        if len(sys.argv) > 1 and sys.argv[1].lower().endswith(".3mf"):
            win.open_model(sys.argv[1])
        win.show()
        return app.exec()
    finally:
        inhibitor.release()


if __name__ == "__main__":
    sys.exit(main())
