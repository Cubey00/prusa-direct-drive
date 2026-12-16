"""Test helper: the plain panel behind the Camera focus tab."""


def add_base_panel(window):
    """The plain Focus-Field panel the Camera focus tab is built on, as an extra tab: `window.focusfield`."""
    from pathprogrammer.ui.focusfield_panel import FocusFieldPanel
    panel = window.focusfield = FocusFieldPanel(window)
    panel.hardwareActivityChanged.connect(window._optical_activity)
    window._focusfield_panels.append(panel)
    window.sensor_profiles.changed.connect(panel.sync_sensor_profile)
    panel.sync_sensor_profile(bool(window.sensor_profiles.active))
    window.centralWidget().addTab(panel, "Base")
    return panel
