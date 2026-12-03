import pytest
from PySide6.QtCore import QSettings

from fake_prusalink import API_KEY, FakePrinter
from prusalink import PrusaLink, PrusaLinkError, fmt_duration, safe_name


@pytest.fixture
def printer():
    p = FakePrinter()
    yield p
    p.close()


@pytest.fixture
def gcode(tmp_path):
    f = tmp_path / "testset" / "plate_01.bgcode"
    f.parent.mkdir()
    f.write_bytes(b"GCDE" + bytes(range(256)) * 10)
    return f


def test_status_when_idle(printer):
    st = PrusaLink(printer.host, api_key=API_KEY).status()
    assert st.state == "IDLE" and st.can_start and not st.active and st.job_id is None


def test_upload_prints_and_status_follows(printer, gcode):
    link = PrusaLink(printer.host, api_key=API_KEY)
    remote = link.upload(gcode, "testset_plate_01.bgcode")
    assert remote == "/usb/testset_plate_01.bgcode"
    path, headers = printer.uploads[0]
    assert printer.files[path] == gcode.read_bytes()
    assert headers["Print-After-Upload"] == "?1" and headers["Overwrite"] == "?1"
    printer.job.update(progress=42.4, time_remaining=300, time_printing=200)
    st = link.status()
    assert (st.state, st.job_id, st.progress, st.file) == ("PRINTING", 7, 42.4, "testset_plate_01.bgcode")


def test_upload_refused_while_printing(printer, gcode):
    printer.state = "PRINTING"
    with pytest.raises(PrusaLinkError, match="PRINTING"):
        PrusaLink(printer.host, api_key=API_KEY).upload(gcode)
    assert printer.uploads == []


def test_pause_resume_stop(printer, gcode):
    link = PrusaLink(printer.host, api_key=API_KEY)
    link.upload(gcode)
    link.pause(7)
    assert printer.state == "PAUSED"
    link.resume(7)
    assert printer.state == "PRINTING"
    link.stop(7)
    assert printer.state == "STOPPED" and printer.job is None


def test_wrong_key_and_unreachable_give_clear_errors(printer):
    with pytest.raises(PrusaLinkError, match="refused the login"):
        PrusaLink(printer.host, api_key="wrong").status()
    with pytest.raises(PrusaLinkError, match="Cannot reach"):
        PrusaLink("127.0.0.1:1", api_key=API_KEY).status()
    with pytest.raises(PrusaLinkError, match="No printer address"):
        PrusaLink("  ")


def test_helpers():
    assert safe_name("my plate (1).bgcode") == "my_plate_1.bgcode"
    assert safe_name("testset_plate_01.bgcode") == "testset_plate_01.bgcode"
    assert fmt_duration(3725) == "1h02m" and fmt_duration(65) == "1m05s" and fmt_duration(None) == "--"


# ---------------- UI ----------------

@pytest.fixture
def box(qtbot, tmp_path, printer, gcode, monkeypatch):
    from pathprogrammer.ui import printer_box
    from pathprogrammer.ui.printer_box import PrinterBox
    monkeypatch.setattr(printer_box, "POLL_MS", 100)
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    settings.setValue("printer/host", printer.host)
    settings.setValue("printer/api_key", API_KEY)
    b = PrinterBox(lambda: (gcode, "testset plate 1"), settings)
    qtbot.addWidget(b)
    b.show()
    yield b
    b.shutdown()


def test_box_prints_plate_and_tracks_progress(box, qtbot, printer, monkeypatch):
    from pathprogrammer.ui import printer_box
    qtbot.waitUntil(lambda: box.status is not None and box.status.state == "IDLE", timeout=5000)
    assert box.print_btn.isEnabled() and not box.stop_btn.isEnabled()
    asked = []
    monkeypatch.setattr(printer_box.QMessageBox, "question",
                        lambda *a: asked.append(a[2]) or printer_box.QMessageBox.Yes)
    box.print_btn.click()
    assert "testset plate 1" in asked[0]
    qtbot.waitUntil(lambda: bool(printer.uploads), timeout=5000)
    assert printer.uploads[0][0] == "/usb/testset_plate_01.bgcode"
    printer.job.update(progress=55.0, time_remaining=125, time_printing=150)
    qtbot.waitUntil(lambda: box.status is not None and box.status.state == "PRINTING"
                    and box.progress.value() == 55, timeout=5000)
    assert "PRINTING" in box.state_label.text() and "2m05s left" in box.detail_label.text()
    assert not box.print_btn.isEnabled() and box.stop_btn.isEnabled() and box.pause_btn.text() == "Pause"

    printer.state = "FINISHED"
    qtbot.waitUntil(lambda: "Print finished" in box.state_label.text(), timeout=5000)
    qtbot.wait(300)                                   # later polls keep the note
    assert "Print finished" in box.state_label.text() and box.print_btn.isEnabled()


def test_box_stop_asks_first(box, qtbot, printer, gcode, monkeypatch):
    from pathprogrammer.ui import printer_box
    PrusaLink(printer.host, api_key=API_KEY).upload(gcode)
    qtbot.waitUntil(lambda: box.status is not None and box.status.state == "PRINTING", timeout=5000)
    monkeypatch.setattr(printer_box.QMessageBox, "question", lambda *a: printer_box.QMessageBox.No)
    box.stop_btn.click()
    qtbot.wait(300)
    assert printer.state == "PRINTING"
    monkeypatch.setattr(printer_box.QMessageBox, "question", lambda *a: printer_box.QMessageBox.Yes)
    box.stop_btn.click()
    qtbot.waitUntil(lambda: printer.state == "STOPPED", timeout=5000)


def test_print_question_resolves_an_unknown_sensor_state(box, qtbot, printer, monkeypatch):
    """dock.py fails closed: a missing state is unknown. The print question asks the user to make sure
    the sensor is in its holder, so a yes records that; a state that cannot be saved stops the print."""
    import dock
    from pathprogrammer.ui import printer_box
    qtbot.waitUntil(lambda: box.status is not None and box.status.state == "IDLE", timeout=5000)
    dock.state_path().unlink()
    asked, errors = [], []
    monkeypatch.setattr(printer_box.QMessageBox, "question",
                        lambda *a: asked.append(a[2]) or printer_box.QMessageBox.Yes)
    monkeypatch.setattr(printer_box.QMessageBox, "critical", staticmethod(lambda *a: errors.append(a[2])))
    real_set_state = dock.set_state
    monkeypatch.setattr(dock, "set_state",
                        lambda *a: (_ for _ in ()).throw(dock.DockStateError("Could not save: read-only")))
    assert box.print_plate() is False
    assert "does not know where it is" in asked[0] and "read-only" in errors[0] and not printer.uploads
    monkeypatch.setattr(dock, "set_state", real_set_state)
    assert box.print_plate() is True
    assert dock.state() == dock.IN_HOLDER
    qtbot.waitUntil(lambda: bool(printer.uploads), timeout=5000)


@pytest.fixture
def bed_commands(box, qtbot, monkeypatch):
    import gantry_controls
    from pathprogrammer.ui import printer_box

    sent = []

    def send(command, check, *, cancel):
        check()
        sent.append(command)

    monkeypatch.setattr(gantry_controls, "send_gcode_with_temporary_connection", send)
    monkeypatch.setattr(printer_box.QMessageBox, "question", lambda *a: printer_box.QMessageBox.Yes)
    qtbot.waitUntil(box.print_btn.isEnabled, timeout=5000)
    return sent


def test_bed_hold_restores_the_last_print_target_once(box, qtbot, printer, bed_commands):
    assert not box.keep_bed.isChecked()
    box.keep_bed.setChecked(True)
    box.print_btn.click()
    printer.target_bed = 85.0
    qtbot.waitUntil(lambda: box.status is not None and box.status.state == "PRINTING"
                   and box.status.target_bed == 85.0, timeout=5000)
    printer.target_bed = 75.0
    qtbot.waitUntil(lambda: box.status.target_bed == 75.0, timeout=5000)
    printer.target_bed = 0.0
    qtbot.waitUntil(lambda: box.status.target_bed == 0.0, timeout=5000)
    assert bed_commands == []
    printer.state = "FINISHED"
    qtbot.waitUntil(lambda: "Bed target restored" in box.detail_label.text(), timeout=5000)
    assert box.status.job_id is None
    qtbot.wait(300)  # repeats FINISHED with target zero, as if the firmware had cut the heat again
    assert bed_commands == ["M140 S75"]


def test_bed_hold_does_not_heat_after_stopping_a_print(box, qtbot, printer, bed_commands):
    box.keep_bed.setChecked(True)
    box.print_btn.click()
    printer.target_bed = 75.0
    qtbot.waitUntil(box.stop_btn.isEnabled, timeout=5000)
    box.stop_btn.click()
    qtbot.waitUntil(lambda: box.status.state == "STOPPED", timeout=5000)
    printer.target_bed = 0.0
    printer.state = "FINISHED"
    qtbot.waitUntil(lambda: box.status.state == "FINISHED", timeout=5000)
    assert bed_commands == []


def test_bed_hold_does_not_heat_for_a_print_started_elsewhere(box, qtbot, printer, gcode, bed_commands):
    box.keep_bed.setChecked(True)
    PrusaLink(printer.host, api_key=API_KEY).upload(gcode)
    printer.target_bed = 75.0
    qtbot.waitUntil(box.stop_btn.isEnabled, timeout=5000)
    printer.target_bed = 0.0
    printer.state = "FINISHED"
    qtbot.waitUntil(lambda: box.status.state == "FINISHED", timeout=5000)
    assert bed_commands == []


def test_bed_hold_preserves_a_target_already_set_after_printing(box, qtbot, printer, bed_commands):
    box.keep_bed.setChecked(True)
    box.print_btn.click()
    printer.target_bed = 75.0
    qtbot.waitUntil(box.stop_btn.isEnabled, timeout=5000)
    printer.target_bed = 60.0
    printer.state = "FINISHED"
    qtbot.waitUntil(lambda: "Bed hold skipped" in box.detail_label.text(), timeout=5000)
    assert bed_commands == []


def test_bed_hold_skips_a_finish_detected_after_computer_sleep(box, qtbot, printer, bed_commands, monkeypatch):
    from pathprogrammer.ui import printer_box

    clock = [100.0]
    monkeypatch.setattr(printer_box, "time", lambda: clock[0])
    box.keep_bed.setChecked(True)
    box.print_btn.click()
    printer.target_bed = 75.0
    qtbot.waitUntil(box.stop_btn.isEnabled, timeout=5000)
    clock[0] += 3600.0
    printer.target_bed = 0.0
    printer.state = "FINISHED"
    qtbot.waitUntil(lambda: "Bed hold skipped" in box.detail_label.text(), timeout=5000)
    assert bed_commands == []


def test_box_shows_unreachable_printer(qtbot, tmp_path):
    from pathprogrammer.ui.printer_box import PrinterBox
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    settings.setValue("printer/host", "127.0.0.1:1")
    settings.setValue("printer/api_key", API_KEY)
    b = PrinterBox(lambda: (None, ""), settings)
    qtbot.addWidget(b)
    qtbot.waitUntil(lambda: "not reachable" in b.state_label.text(), timeout=5000)
    assert not b.print_btn.isEnabled()
    b.shutdown()


def test_box_uses_settings_file_address_and_only_asks_for_the_password(qtbot, tmp_path):
    from machine_settings import SETTINGS
    from pathprogrammer.ui.printer_box import PrinterBox, PrinterDialog, link_from_settings
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    b = PrinterBox(lambda: (None, ""), settings)
    qtbot.addWidget(b)
    text = b.state_label.text()
    assert SETTINGS.prusalink.host in text and "password" in text
    assert not b.timer.isActive() and not b.print_btn.isEnabled()
    d = PrinterDialog(settings)
    qtbot.addWidget(d)
    assert d.host.text() == SETTINGS.prusalink.host and d.user.text() == SETTINGS.prusalink.user
    assert d.password.text() == ""
    link = link_from_settings(settings)
    assert link.base == f"http://{SETTINGS.prusalink.host}"
    settings.setValue("printer/password", "secret")
    assert b.configured()
