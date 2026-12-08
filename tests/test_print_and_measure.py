"""'Print and measure': print -> wait for FINISHED -> sensor pickup (no homing) -> automatic
calibration on all three cones -> whole measuring procedure -> phone notification (ntfy). Plus
notify.py itself."""
import json
import time
from types import SimpleNamespace

import pytest

import notify
from pathprogrammer.ui import main_window
from tests.test_calibration_wizard import FakeServer, msg, plate, win   # noqa: F401 (fixtures)
from tests.test_procedure import do_steps, reach_and_touch, run, save_photo, wait   # noqa: F401
from tests.test_measure import calibrate  # noqa: F401


@pytest.fixture
def seq(run, plate, monkeypatch):
    """The procedure window, with a selected sliced plate, a fake upload and a recording notifier."""
    w = run
    gcode = plate.with_suffix(".bgcode")
    gcode.write_bytes(b"gcode")
    w._selected_plate = lambda: (gcode, "out plate 1")
    w.printer.plate_source = w._selected_plate
    w.SEQ_SETTLE_MS = w.SEQ_RETRY_MS = 0
    s = w.server
    s.pickups = []
    s.dock_pickup = lambda: s.pickups.append(True) or True
    w._prints = []
    w._cals = []                                   # Calibrate (auto_calibration.py has its own tests)
    monkeypatch.setattr(w, "start_auto_calibration", lambda all_three=True: w._cals.append(all_three))
    w.autocal.settings = None

    def print_plate():
        w._prints.append(gcode)
        w.printer.printUploaded.emit(True, "Uploaded")
        return True
    monkeypatch.setattr(w.printer, "print_plate", print_plate)
    w._sent = []
    monkeypatch.setattr(w.notifier, "configured", lambda: True)
    monkeypatch.setattr(w.notifier, "send", lambda text, title, priority=3, tags=(): w._sent.append((title, text)) or True)

    def no_question(*a, **k):
        raise AssertionError(f"no question expected: {a[1:3]}")
    monkeypatch.setattr(main_window.QMessageBox, "question", no_question)
    return w


def rehome(w, qtbot):
    """After the pickup X/Y are homed again (safely), then it goes on."""
    wait(qtbot, lambda: w.server.rehomes)
    assert w.server.rehomes[-1] is True                     # position known: head right of the holder first
    msg(w, "goto_done", label="home x/y", ok=True, message="X and Y homed again.")


def printer_says(w, state, finished=False, progress=None, message=None, raw=None):
    if finished:
        w.printer.finished_at = time.time() + 1
    w._seq_status(SimpleNamespace(state=state, progress=progress, message=message, raw=raw))


def test_prints_picks_up_measures_everything_and_notifies(seq, qtbot):
    w = seq
    w.measure.n_steps.setValue(1)
    w.print_and_measure()
    assert w._prints and w._seq["stage"] == "printing"
    assert w.printer.sequence_active and w.printer.print_measure_btn.text() == "Cancel print and measure"
    printer_says(w, "PRINTING", progress=40)
    assert "printing (40 %)" in w.measure.status.text() and not w.server.pickups
    printer_says(w, "FINISHED", finished=True)
    wait(qtbot, lambda: w.server.pickups)                       # the sensor pickup, without questions
    assert not w.server.home_only
    msg(w, "goto_done", label="sensor pickup", ok=True, message="Sensor picked up.")
    rehome(w, qtbot)
    wait(qtbot, lambda: w._cals)                                # then Calibrate on all three cones
    assert w._cals == [True] and w._seq["stage"] == "calibrate" and not w.server.home_only
    w._auto_finished(True)
    wait(qtbot, lambda: w.server.home_only)                     # the procedure starts by itself
    msg(w, "goto_done", label="home", ok=True, message="X and Y homed (sensor on: kept).")
    reach_and_touch(w, qtbot, "point 1", n_gotos=1, n_creeps=1)
    first = save_photo(w, qtbot, 1)
    do_steps(w, qtbot, 1, first_photo=1)
    reach_and_touch(w, qtbot, "point 2", n_gotos=2, n_creeps=2, z0=92.7, force=6.0)
    save_photo(w, qtbot, 3)
    do_steps(w, qtbot, 1, first_photo=3, z0=92.7, steps_before=1)
    wait(qtbot, lambda: len(w.server.gotos) == 3)
    msg(w, "goto_done", label="point 2", ok=True, message="")
    wait(qtbot, lambda: w._seq is None)
    assert [t for t, _ in w._sent] == ["Print and measure done"]
    assert "out plate 1" in w._sent[0][1] and "4 photos" in w._sent[0][1]
    assert json.loads((first.parent / "procedure.json").read_text())["points"][1]["photos"] == 2
    assert not w.printer.sequence_active and w.printer.print_measure_btn.text() == "Print and measure"


def test_the_rehome_after_the_pickup_can_be_switched_off(seq, qtbot, monkeypatch):
    """Printer box check box: no G28 X Y after the pickup, straight on to the calibration."""
    w = seq
    w.server.rehomes = []
    w.printer.rehome_after_pickup.setChecked(False)
    try:
        assert w.printer.settings.value("printer/rehome_after_pickup", type=bool) is False
        _home_seq(w, monkeypatch, known=False)
        w.home_and_measure()
        msg(w, "goto_done", label="home all", ok=True, message="All axes homed.")
        wait(qtbot, lambda: w.server.pickups)
        msg(w, "goto_done", label="sensor pickup", ok=True, message="Sensor picked up.")
        wait(qtbot, lambda: w._cals)                            # calibration without the rehome
        assert not w.server.rehomes and w._seq["stage"] == "calibrate"
        assert "calibrating" in w.measure.status.text()
    finally:
        w.printer.rehome_after_pickup.setChecked(True)      # remembered in QSettings: later tests


def test_an_old_finished_state_does_not_start_the_pickup(seq, qtbot):
    w = seq
    w.printer.finished_at = time.time() - 600                   # the previous print
    w.print_and_measure()
    printer_says(w, "FINISHED")                                 # still shown just after the upload
    qtbot.wait(50)
    assert w._seq["stage"] == "printing" and not w.server.pickups


def test_attention_during_the_print_does_not_end_it(seq, qtbot, monkeypatch, tmp_path):
    """2026-12-08: a short ATTENTION right after the start ended Print and measure, the print went on
    and nothing was measured. ATTENTION waits for someone at the printer: keep waiting, and say (and
    keep) what the printer said."""
    import machine_settings
    w = seq
    monkeypatch.setattr(machine_settings, "project_path", lambda p: tmp_path / p)
    w.print_and_measure()
    printer_says(w, "PRINTING", progress=1)
    raw = {"printer": {"state": "ATTENTION", "status_printer": {"ok": False, "message": "Filament runout"}}}
    printer_says(w, "ATTENTION", message="Filament runout", raw=raw)
    printer_says(w, "ATTENTION", message="Filament runout", raw=raw)
    assert w._seq is not None and w._seq["stage"] == "printing"
    assert [t for t, _ in w._sent] == ["Printer needs attention"]          # once per episode
    assert "Filament runout" in w._sent[0][1] and "Filament runout" in w.measure.status.text()
    logs = list((tmp_path / "logs").glob("printer_attention_*.json"))
    assert len(logs) == 1 and json.loads(logs[0].read_text())["printer"]["status_printer"]["message"] == "Filament runout"
    printer_says(w, "PRINTING", progress=50)
    printer_says(w, "FINISHED", finished=True)
    wait(qtbot, lambda: w.server.pickups)                                   # and on it goes


def test_a_stopped_print_ends_it_with_a_notification(seq, qtbot):
    w = seq
    w.print_and_measure()
    printer_says(w, "PRINTING", progress=10)
    printer_says(w, "STOPPED")
    assert w._seq is None and not w.server.pickups
    assert w._sent and w._sent[0][0] == "Print and measure stopped" and "STOPPED" in w._sent[0][1]


def answer_sensor_question(w, qtbot, on_head):
    """The question after a failed pickup: 'the sensor is on the head: go on' or 'Stop'."""
    wait(qtbot, lambda: w._seq is not None and w._seq.get("confirm_box") is not None)
    box = w._seq["confirm_box"]
    assert box.isVisible()
    want = "on the head" if on_head else "Stop"
    next(b for b in box.buttons() if want in b.text()).click()


def test_a_failed_pickup_asks_and_stop_ends_it(seq, qtbot):
    """Refused before moving again and again: no stop, a question (and a notification); Stop ends it."""
    w = seq
    w.print_and_measure()
    printer_says(w, "FINISHED", finished=True)
    wait(qtbot, lambda: w.server.pickups)
    for n in range(1, w.SEQ_PICKUP_RETRIES + 2):        # refused before moving: tried again, then ask
        wait(qtbot, lambda: len(w.server.pickups) == n)
        msg(w, "goto_done", label="sensor pickup", ok=False, message="Could not read the head position.")
    wait(qtbot, lambda: w._seq is not None and w._seq["stage"] == "confirm_sensor")
    assert len(w.server.pickups) == w.SEQ_PICKUP_RETRIES + 1
    assert [t for t, _ in w._sent] == ["Sensor pickup failed"] and "head position" in w._sent[0][1]
    answer_sensor_question(w, qtbot, on_head=False)
    wait(qtbot, lambda: w._seq is None)
    assert w._sent[-1][0] == "Print and measure stopped"
    assert not w.server.home_only


def test_a_pickup_refused_before_moving_is_tried_again(seq, qtbot):
    """2026-12-08: the pickup was refused (no load cell data yet) and the run stopped; the user had
    to press Home and measure. Refused before moving = still in the holder: try again by itself."""
    w = seq
    w.measure.n_steps.setValue(1)
    w.print_and_measure()
    printer_says(w, "FINISHED", finished=True)
    wait(qtbot, lambda: w.server.pickups)
    msg(w, "goto_done", label="sensor pickup", ok=False, message="No load cell data received.")
    wait(qtbot, lambda: len(w.server.pickups) == 2)        # again, by itself
    assert w._seq is not None and not w._sent
    msg(w, "goto_done", label="sensor pickup", ok=True, message="Sensor picked up.")
    rehome(w, qtbot)
    wait(qtbot, lambda: w._cals)


def test_a_pickup_that_moved_and_failed_waits_until_the_user_confirms_the_sensor(seq, qtbot):
    """Moved but not detected: not tried again (the sensor may be on the head); the user is asked,
    puts it on by hand, confirms, and the run goes on (X/Y homed again, then the calibration)."""
    import dock
    w = seq
    w.print_and_measure()
    printer_says(w, "FINISHED", finished=True)
    wait(qtbot, lambda: w.server.pickups)
    dock.set_state(dock.UNKNOWN, "test: the pickup moved but the load cell saw no change")
    msg(w, "goto_done", label="sensor pickup", ok=False, message="the sensor was NOT picked up")
    wait(qtbot, lambda: w._seq is not None and w._seq["stage"] == "confirm_sensor")
    qtbot.wait(50)
    assert len(w.server.pickups) == 1 and [t for t, _ in w._sent] == ["Sensor pickup failed"]
    assert "confirm in the app" in w.measure.status.text()
    answer_sensor_question(w, qtbot, on_head=True)
    assert dock.state() == dock.ON_HEAD
    rehome(w, qtbot)
    wait(qtbot, lambda: w._cals)
    assert w._seq["stage"] == "calibrate" and "confirm_box" not in w._seq


def test_a_failed_calibration_ends_it_without_measuring(seq, qtbot):
    w = seq
    w.print_and_measure()
    printer_says(w, "FINISHED", finished=True)
    wait(qtbot, lambda: w.server.pickups)
    msg(w, "goto_done", label="sensor pickup", ok=True, message="Sensor picked up.")
    rehome(w, qtbot)
    wait(qtbot, lambda: w._cals)
    w.left.auto_status.setText("Automatic calibration stopped: no cone under the sensor.")
    w._auto_finished(False)
    wait(qtbot, lambda: w._seq is None)
    assert w._sent[0][0] == "Print and measure stopped" and "no cone under the sensor" in w._sent[0][1]
    assert not w.server.home_only and w._proc is None


def test_nothing_is_printed_when_it_could_not_measure(seq, monkeypatch):
    w = seq
    w.photo.feed.connected = False
    warned = []
    monkeypatch.setattr(main_window.QMessageBox, "warning", staticmethod(lambda *a: warned.append(a[2])))
    w.print_and_measure()
    assert "camera" in warned[0] and not w._prints and w._seq is None


def test_notify_publishes_json_and_reports_problems():
    sent = []

    class Reply:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def opener(req, timeout):
        sent.append((req.full_url, json.loads(req.data), timeout))
        return Reply()
    notify.send("https://ntfy.sh/", "bep-printer-abcdefgh", "Klaar: 4 foto's", title="Done",
                priority=4, tags=("white_check_mark",), opener=opener)
    url, body, _ = sent[0]
    assert url == "https://ntfy.sh"
    assert body == {"topic": "bep-printer-abcdefgh", "message": "Klaar: 4 foto's", "title": "Done",
                    "priority": 4, "tags": ["white_check_mark"]}
    with pytest.raises(notify.NotifyError, match="topic"):
        notify.send("https://ntfy.sh", "short", "x", opener=opener)
    with pytest.raises(notify.NotifyError, match="web address"):
        notify.check("ntfy.sh", "bep-printer-abcdefgh")

    def offline(req, timeout):
        raise OSError("no route")
    errors = []
    notify.send_async(None, "bep-printer-abcdefgh", "x", opener=offline, done=errors.append).join(5)
    assert errors and "internet" in errors[0]
    assert notify.TOPIC_RE.fullmatch(notify.new_topic())


def test_a_benchmark_plate_without_three_saved_cones_explains_what_to_do(seq, monkeypatch):
    """Before the print the bed is empty: what is missing is a SAVED cone position, and the message
    must say so instead of asking to calibrate cones that are not printed yet."""
    from pathprogrammer import measure
    import machine_settings
    w = seq
    w._benchmark_plate = True
    machine_settings.save_values("calibration", {"cone_F3": []})     # as on the printer: F1, F2 saved only

    def refuse(*a):
        raise measure.MeasureError("Calibrate all three cones to establish the benchmark bed plane.")
    monkeypatch.setattr(w, "_plan_benchmark", refuse)
    warned = []
    monkeypatch.setattr(main_window.QMessageBox, "warning", staticmethod(lambda *a: warned.append(a[2])))
    w.print_and_measure()
    assert not w._prints and w._seq is None
    assert "Nothing was printed" in warned[0] and "only once" in warned[0] and "press Calibrate" in warned[0]


def test_pickup_button_asks_when_the_app_thinks_the_sensor_is_on(seq, monkeypatch):
    """The button passed clicked(False) as ask=False: no question, and the calibrator refused with
    'already on the head' although the sensor was in its holder."""
    import dock
    w = seq
    dock.set_sensor_on_head(True, "test")
    asked = []
    monkeypatch.setattr(main_window.QMessageBox, "question",
                        lambda *a, **k: asked.append(a[2]) or main_window.QMessageBox.Yes)
    w.printer.finished_at = time.time()
    w.measure.pickup_btn.click()
    assert asked and "back in its" in asked[0]
    assert not dock.sensor_on_head() and w.server.pickups == [True]


# ---------------- 'Home and measure': the same without the print ----------------

def _home_seq(w, monkeypatch, known):
    s = w.server
    s.homes, s.parks = [], []
    s.dock_home = lambda: s.homes.append(True) or True
    s.dock_park = lambda: s.parks.append(True) or True
    w._needs_home = not known
    asked = []

    def yes(*a, **k):
        asked.append(a[2])
        return main_window.QMessageBox.Yes
    monkeypatch.setattr(main_window.QMessageBox, "question", yes)
    return asked


def test_home_and_measure_homes_picks_up_calibrates_and_measures(seq, qtbot, monkeypatch):
    import dock
    w = seq
    dock.set_sensor_on_head(True, "test")                       # the user says it hangs in the holder
    asked = _home_seq(w, monkeypatch, known=False)
    w.home_and_measure()
    assert not w._prints                                         # no print
    assert "NOT on the head" in asked[0] and "RIGHT of the sensor holder" in asked[0]
    assert not dock.sensor_on_head() and not w.server.parks       # position unknown: no park
    assert w.server.homes and w.printer.home_measure_btn.text() == "Cancel home and measure"
    assert not w.printer.print_measure_btn.isEnabled()
    msg(w, "goto_done", label="home all", ok=True, message="All axes homed.")
    wait(qtbot, lambda: w.server.pickups)                       # then the pickup, without questions
    msg(w, "goto_done", label="sensor pickup", ok=True, message="Sensor picked up.")
    rehome(w, qtbot)
    wait(qtbot, lambda: w._cals)
    assert w._seq["stage"] == "calibrate"
    w._auto_finished(True)
    wait(qtbot, lambda: w.server.home_only)                     # the procedure starts by itself
    assert w._seq["stage"] == "measure"


def test_home_and_measure_parks_first_when_the_head_position_is_known(seq, qtbot, monkeypatch):
    w = seq
    asked = _home_seq(w, monkeypatch, known=True)
    w.home_and_measure()
    assert "drives right of the holder" in asked[0]
    assert w.server.parks and not w.server.homes                # park first ...
    msg(w, "goto_done", label="park head", ok=True, message="Head parked.")
    wait(qtbot, lambda: w.server.homes)                         # ... then home


def test_a_failed_homing_ends_home_and_measure(seq, qtbot, monkeypatch):
    w = seq
    _home_seq(w, monkeypatch, known=False)
    w.home_and_measure()
    msg(w, "goto_done", label="home all", ok=False, message="Homing failed: printer error")
    wait(qtbot, lambda: w._seq is None)
    assert w._sent[0][0] == "Home and measure stopped" and not w.server.pickups
    assert w.printer.home_measure_btn.text() == "Home and measure"


def test_home_and_measure_is_not_started_when_declined(seq, monkeypatch):
    import dock
    w = seq
    dock.set_sensor_on_head(True, "test")
    _home_seq(w, monkeypatch, known=False)
    monkeypatch.setattr(main_window.QMessageBox, "question", lambda *a, **k: main_window.QMessageBox.No)
    w.home_and_measure()
    assert w._seq is None and not w.server.homes and dock.sensor_on_head()


def test_home_xy_button_asks_and_parks_first_when_the_position_is_known(seq, monkeypatch):
    import dock
    w = seq
    dock.set_sensor_on_head(True, "test")
    w._needs_home = False
    asked = []
    monkeypatch.setattr(main_window.QMessageBox, "question",
                        lambda *a, **k: asked.append(a[2]) or main_window.QMessageBox.Yes)
    w.left.home_xy_btn.click()
    assert "right of the sensor holder" in asked[0] and "sensor is on the head" in asked[0]
    assert w.server.rehomes == [True] and not w.left.home_xy_btn.isEnabled()
    msg(w, "goto_done", label="home x/y", ok=True, message="X and Y homed again.")
    assert w.left.home_xy_btn.isEnabled() and "homed again" in w.measure.status.text()
    dock.set_sensor_on_head(False)


def test_home_xy_button_without_a_known_position_does_not_park(seq, monkeypatch):
    w = seq
    w._needs_home = True
    asked = []
    monkeypatch.setattr(main_window.QMessageBox, "question",
                        lambda *a, **k: asked.append(a[2]) or main_window.QMessageBox.Yes)
    w.left.home_xy_btn.click()
    assert "does not know where the head is" in asked[0] and w.server.rehomes == [False]


# ---------------- the dock state fails closed (dock.py: missing / damaged = unknown) ----------------

def test_an_unknown_sensor_state_stops_print_and_measure_before_the_pickup(seq, qtbot):
    import dock
    w = seq
    w.print_and_measure()
    dock.state_path().unlink()                                 # e.g. deleted while printing
    printer_says(w, "FINISHED", finished=True)
    wait(qtbot, lambda: w._seq is None)
    assert not w.server.pickups
    assert w._sent[0][0] == "Print and measure stopped" and "in its holder" in w._sent[0][1]


@pytest.fixture
def pick(win, monkeypatch):
    """The main window with a recording pickup and a recent print (no 'last hour' question)."""
    import dock
    w = win
    w.server.pickups = []
    w.server.dock_pickup = lambda: w.server.pickups.append(True) or True
    w.printer.finished_at = time.time()
    asked = []
    monkeypatch.setattr(main_window, "ask_sensor_place", lambda parent, reason: asked.append(reason) or w._answer)
    w._asked = asked
    dock.state_path().write_text("{damaged", encoding="utf-8")
    return w


def test_pickup_with_an_unknown_state_asks_and_cancel_does_nothing(pick):
    import dock
    w = pick
    w._answer = None
    assert w.pickup_sensor() is False
    assert w._asked and "damaged" in w._asked[0] and not w.server.pickups and dock.state() == dock.UNKNOWN
    assert w.pickup_sensor(ask=False) is False                 # no questions: refused, never picked up
    assert "does not know where the tactile sensor is" in w.measure.status.text() and not w.server.pickups


def test_pickup_with_an_unknown_state_on_the_head_records_it_and_does_not_pick_up(pick):
    import dock
    w = pick
    w._answer = dock.ON_HEAD
    assert w.pickup_sensor() is False
    assert dock.state() == dock.ON_HEAD and not w.server.pickups
    assert w.measure.dock_label.text() == "Sensor: on the head"


def test_pickup_with_an_unknown_state_in_the_holder_records_it_and_picks_up(pick):
    import dock
    w = pick
    w.measure.set_dock_state(dock.state())
    assert w.measure.dock_label.text() == "Sensor: unknown"
    w._answer = dock.IN_HOLDER
    assert w.pickup_sensor() is True
    assert w.server.pickups == [True] and dock.state() == dock.IN_HOLDER


def test_pickup_does_not_start_when_the_answer_cannot_be_saved(pick, monkeypatch):
    import dock
    w = pick
    w._answer = dock.IN_HOLDER
    errors = []
    monkeypatch.setattr(main_window.dock, "set_state",
                        lambda *a: (_ for _ in ()).throw(dock.DockStateError("Could not save: read-only")))
    from pathprogrammer.ui import dock_question
    monkeypatch.setattr(dock_question.QMessageBox, "critical", staticmethod(lambda *a: errors.append(a[2])))
    assert w.pickup_sensor() is False
    assert errors and "read-only" in errors[0] and not w.server.pickups
