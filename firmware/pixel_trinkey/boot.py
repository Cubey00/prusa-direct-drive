"""Expose one serial port for the bench tool and keep the CIRCUITPY drive."""

import usb_cdc

usb_cdc.enable(console=False, data=True)
