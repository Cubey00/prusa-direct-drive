"""Process-scoped OS sleep inhibition; never changes persistent power settings.

Acquire before opening hardware and release after the application closes. Each
process owns its own handle. Imports and test discovery do not inhibit sleep.
"""
import ctypes
import logging
import os
import sys
from ctypes import wintypes


LOG = logging.getLogger(__name__)
APP_NAME = "Prusa Direct Drive"
REASON = "Prusa Direct Drive is controlling research equipment"
GUIDANCE = ("Connect the laptop to AC power, keep the lid open, and do not manually "
            "suspend it. Automatic sleep protection is not a hardware safety guarantee.")


class SleepInhibitionError(RuntimeError):
    """No supported sleep prevention mechanism could be acquired."""


def _windows():
    """Use a process-owned Windows power request, not a thread-owned flag."""
    class DetailedReason(ctypes.Structure):
        _fields_ = [("LocalizedReasonModule", wintypes.HMODULE),
                    ("LocalizedReasonId", wintypes.ULONG),
                    ("ReasonStringCount", wintypes.ULONG),
                    ("ReasonStrings", ctypes.POINTER(wintypes.LPWSTR))]

    class ReasonUnion(ctypes.Union):
        _fields_ = [("SimpleReasonString", wintypes.LPWSTR),
                    ("Detailed", DetailedReason)]

    class ReasonContext(ctypes.Structure):
        _fields_ = [("Version", wintypes.ULONG), ("Flags", wintypes.DWORD),
                    ("Reason", ReasonUnion)]

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.PowerCreateRequest.argtypes = [ctypes.POINTER(ReasonContext)]
    api.PowerCreateRequest.restype = wintypes.HANDLE
    api.PowerSetRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
    api.PowerSetRequest.restype = wintypes.BOOL
    api.PowerClearRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
    api.PowerClearRequest.restype = wintypes.BOOL
    api.CloseHandle.argtypes = [wintypes.HANDLE]
    api.CloseHandle.restype = wintypes.BOOL

    context = ReasonContext()
    context.Version = 0  # POWER_REQUEST_CONTEXT_VERSION
    context.Flags = 1    # POWER_REQUEST_CONTEXT_SIMPLE_STRING
    context.Reason.SimpleReasonString = REASON
    handle = api.PowerCreateRequest(ctypes.byref(context))
    if handle in (None, 0, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())

    requests = []

    def release():
        try:
            for kind in reversed(requests):
                if not api.PowerClearRequest(handle, kind):
                    LOG.warning("PowerClearRequest(%s) failed: %s", kind,
                                ctypes.get_last_error())
        finally:
            # Closing the handle also releases outstanding requests.
            if not api.CloseHandle(handle):
                raise ctypes.WinError(ctypes.get_last_error())

    try:
        # POWER_REQUEST_TYPE: SystemRequired=1, ExecutionRequired=3 (both required).
        for kind in (1, 3):
            if not api.PowerSetRequest(handle, kind):
                raise ctypes.WinError(ctypes.get_last_error())
            requests.append(kind)
        # DisplayRequired=0: keep the screen on too (the user's wish, 2026-12-08: the run and
        # the Printer activity box stay visible). Best effort: without it sleep is still prevented.
        if api.PowerSetRequest(handle, 0):
            requests.append(0)
        else:
            LOG.warning("PowerSetRequest(DisplayRequired) failed: %s; the screen may turn off",
                        ctypes.get_last_error())
    except BaseException:
        try:
            release()
        except Exception:
            LOG.exception("Failed to clean up partial Windows power request")
        raise
    return release


def _macos():
    """Native IOKit assertion works with Intel and Apple Silicon."""
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    io = ctypes.CDLL("/System/Library/Frameworks/IOKit.framework/IOKit")
    cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
    cf.CFStringCreateWithCString.restype = ctypes.c_void_p
    cf.CFRelease.argtypes = [ctypes.c_void_p]
    cf.CFRelease.restype = None
    io.IOPMAssertionCreateWithName.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                              ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    io.IOPMAssertionCreateWithName.restype = ctypes.c_int32
    io.IOPMAssertionRelease.argtypes = [ctypes.c_uint32]
    io.IOPMAssertionRelease.restype = ctypes.c_int32

    strings = []
    assertion = ctypes.c_uint32()
    try:
        for value in ("PreventUserIdleSystemSleep", REASON):
            ref = cf.CFStringCreateWithCString(None, value.encode("utf-8"), 0x08000100)
            if not ref:
                raise OSError("CFStringCreateWithCString failed")
            strings.append(ref)
        result = io.IOPMAssertionCreateWithName(strings[0], 255, strings[1],
                                                ctypes.byref(assertion))
        if result != 0:
            raise OSError(f"IOPMAssertionCreateWithName failed: {result}")
    finally:
        for ref in strings:
            cf.CFRelease(ref)

    def release():
        result = io.IOPMAssertionRelease(assertion.value)
        if result != 0:
            raise OSError(f"IOPMAssertionRelease failed: {result}")

    return release


def _logind():
    """Hold the logind inhibitor FD; kernel closes it even on SIGKILL."""
    from jeepney import DBusAddress, new_method_call
    from jeepney.io.blocking import open_dbus_connection
    from jeepney.low_level import MessageType

    manager = DBusAddress("/org/freedesktop/login1", bus_name="org.freedesktop.login1",
                          interface="org.freedesktop.login1.Manager")
    # Inhibit sleep only. Inhibiting idle could also affect screen locking.
    message = new_method_call(manager, "Inhibit", "ssss",
                              ("sleep", APP_NAME, REASON, "block"))
    fd = None
    try:
        with open_dbus_connection(bus="SYSTEM", enable_fds=True) as connection:
            reply = connection.send_and_get_reply(message, timeout=5)
            if reply.header.message_type != MessageType.method_return:
                raise OSError(f"logind Inhibit failed: {reply.body}")
            fd = reply.body[0].to_raw_fd()
            os.set_inheritable(fd, False)
    except BaseException:
        if fd is not None:
            os.close(fd)
        raise
    return lambda: os.close(fd)


def _desktop():
    """Fallback for Linux desktops without a usable logind inhibitor."""
    from wakepy import keep

    context = keep.running(on_fail="raise")
    mode = context.__enter__()
    # Do not mistake wakepy's test-only fake success for actual protection.
    if not mode.active or not mode.result.real_success:
        context.__exit__(None, None, None)
        raise OSError("No real desktop sleep inhibitor acquired")
    return lambda: context.__exit__(None, None, None)


def _backends(platform):
    if platform == "win32":
        return [("Windows power request", _windows)]
    if platform == "darwin":
        return [("macOS power assertion", _macos)]
    if platform.startswith("linux"):
        return [("Linux logind", _logind), ("Linux desktop inhibitor", _desktop)]
    return []


class SleepInhibitor:
    """One independent inhibitor per app entrypoint, with idempotent cleanup."""
    def __init__(self):
        self.backend = None
        self._release = None

    @property
    def active(self):
        return self._release is not None

    def acquire(self):
        if self.active:
            return self
        errors = []
        for name, acquire in _backends(sys.platform):
            try:
                release = acquire()
            except Exception as exc:
                errors.append(f"{name}: {exc}")
                LOG.warning("Sleep prevention unavailable via %s: %s", name, exc)
                continue
            self.backend = name
            self._release = release
            LOG.info("Sleep prevention acquired via %s", name)
            return self
        detail = "; ".join(errors) or f"Unsupported platform: {sys.platform}"
        raise SleepInhibitionError(f"Could not prevent automatic system sleep. {detail}")

    def release(self):
        release, self._release = self._release, None
        self.backend = None
        if release is not None:
            try:
                release()
            except Exception:
                LOG.exception("Failed to release sleep inhibitor; process exit will release its OS resources")

    def __enter__(self):
        return self.acquire()

    def __exit__(self, *exc):
        self.release()
