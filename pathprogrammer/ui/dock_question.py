"""Ask the user where the tactile sensor is, when the app does not know (dock.py: UNKNOWN).

The dock state fails closed: a missing or damaged dock_state.json, or a pickup that did not finish,
makes it unknown, and unknown refuses homing and the pickup. This question is the way out: the
user looks at the printer and says where the sensor is."""
from PySide6.QtWidgets import QMessageBox

import dock


def ask_sensor_place(parent, reason):
    """dock.IN_HOLDER, dock.ON_HEAD, or None (cancelled). Does not save anything."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Warning)
    box.setWindowTitle("Where is the sensor?")
    box.setText(f"The app does not know where the tactile sensor is ({reason}).")
    box.setInformativeText("Look at the printer. Is the sensor hanging in its holder, or is it on the head?\n\n"
                           "Homing with the sensor on the head drives it into the front of the printer "
                           "(the printer homes Y towards the door first), and a pickup with the sensor "
                           "already on the head drives it into the holder. Only answer what you see.")
    holder = box.addButton("In its holder", QMessageBox.AcceptRole)
    head = box.addButton("On the head", QMessageBox.AcceptRole)
    box.addButton(QMessageBox.Cancel)
    box.setDefaultButton(QMessageBox.Cancel)
    box.exec()
    clicked = box.clickedButton()
    return dock.IN_HOLDER if clicked is holder else dock.ON_HEAD if clicked is head else None


def save_place(parent, place, how):
    """Record `place`; on a write failure show the error and return False (the state stays unknown)."""
    try:
        dock.set_state(place, how)
    except dock.DockStateError as e:
        QMessageBox.critical(parent, "Sensor state not saved", str(e))
        return False
    return True
