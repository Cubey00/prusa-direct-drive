"""No test here acquires a real OS power request."""
import ctypes
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import sleep_inhibitor as si


def fake_backends(monkeypatch, *backends):
    monkeypatch.setattr(si, "_backends", lambda platform: list(backends))


def test_scope_and_idempotent_cleanup(monkeypatch):
    release = Mock()
    acquire = Mock(return_value=release)
    fake_backends(monkeypatch, ("test", acquire))
    guard = si.SleepInhibitor()
    assert not guard.active
    with guard as active:
        assert active is guard and guard.active and guard.backend == "test"
        guard.acquire()
        acquire.assert_called_once_with()
    assert not guard.active and guard.backend is None
    guard.release()
    release.assert_called_once_with()


def test_exception_releases_and_is_not_suppressed(monkeypatch):
    release = Mock()
    fake_backends(monkeypatch, ("test", lambda: release))
    with pytest.raises(ValueError, match="run failed"):
        with si.SleepInhibitor():
            raise ValueError("run failed")
    release.assert_called_once_with()


def test_fallback_and_all_fail(monkeypatch):
    denied = Mock(side_effect=OSError("denied"))
    release = Mock()
    fake_backends(monkeypatch, ("first", denied), ("second", lambda: release))
    with si.SleepInhibitor() as guard:
        assert guard.backend == "second"
    release.assert_called_once_with()
    fake_backends(monkeypatch, ("first", denied), ("second", denied))
    guard = si.SleepInhibitor()
    with pytest.raises(si.SleepInhibitionError, match="first: denied; second: denied"):
        guard.acquire()
    assert not guard.active


def test_independent_owners(monkeypatch):
    first, second = Mock(), Mock()
    fake_backends(monkeypatch, ("test", Mock(side_effect=[first, second])))
    with si.SleepInhibitor():
        with si.SleepInhibitor() as inner:
            assert inner.active
        second.assert_called_once_with()
        first.assert_not_called()
    first.assert_called_once_with()


def test_release_error_does_not_mask_application_error(monkeypatch, caplog):
    fake_backends(monkeypatch, ("test", lambda: Mock(side_effect=OSError("release error"))))
    with pytest.raises(ValueError, match="app error"):
        with si.SleepInhibitor():
            raise ValueError("app error")
    assert "Failed to release sleep inhibitor" in caplog.text


@pytest.mark.parametrize("platform,expected", [
    ("win32", [si._windows]), ("darwin", [si._macos]),
    ("linux", [si._logind, si._desktop]), ("freebsd", []),
])
def test_platform_dispatch(platform, expected):
    assert [backend for _, backend in si._backends(platform)] == expected


def fake_windows(monkeypatch, set_results=(True, True, True)):
    api = SimpleNamespace(PowerCreateRequest=Mock(return_value=123),
                          PowerSetRequest=Mock(side_effect=set_results),
                          PowerClearRequest=Mock(return_value=True), CloseHandle=Mock(return_value=True))
    monkeypatch.setattr(ctypes, "WinDLL", lambda *a, **k: api, raising=False)
    monkeypatch.setattr(ctypes, "WinError", lambda *a: OSError("Win32 failure"), raising=False)
    monkeypatch.setattr(ctypes, "get_last_error", lambda: 5, raising=False)
    return api


def test_windows_requests_system_execution_and_display(monkeypatch):
    api = fake_windows(monkeypatch)
    release = si._windows()
    assert [c.args for c in api.PowerSetRequest.call_args_list] == [(123, 1), (123, 3), (123, 0)]
    release()
    assert [c.args for c in api.PowerClearRequest.call_args_list] == [(123, 0), (123, 3), (123, 1)]
    api.CloseHandle.assert_called_once_with(123)


def test_windows_display_request_is_best_effort(monkeypatch):
    api = fake_windows(monkeypatch, (True, True, False))
    release = si._windows()                     # sleep is still prevented
    release()
    assert [c.args for c in api.PowerClearRequest.call_args_list] == [(123, 3), (123, 1)]


def test_windows_partial_activation_is_rolled_back(monkeypatch):
    api = fake_windows(monkeypatch, (True, False))
    with pytest.raises(OSError, match="Win32 failure"):
        si._windows()
    api.PowerClearRequest.assert_called_once_with(123, 1)
    api.CloseHandle.assert_called_once_with(123)


def test_macos_releases_strings_and_assertion(monkeypatch):
    def create(kind, level, reason, assertion):
        assert level == 255
        ctypes.cast(assertion, ctypes.POINTER(ctypes.c_uint32))[0] = 77
        return 0
    cf = SimpleNamespace(CFStringCreateWithCString=Mock(side_effect=[10, 20]), CFRelease=Mock())
    io = SimpleNamespace(IOPMAssertionCreateWithName=Mock(side_effect=create),
                         IOPMAssertionRelease=Mock(return_value=0))
    monkeypatch.setattr(ctypes, "CDLL", lambda name: cf if "CoreFoundation" in name else io)
    release = si._macos()
    assert cf.CFStringCreateWithCString.call_args_list[0].args[1] == b"PreventUserIdleSystemSleep"
    assert [c.args for c in cf.CFRelease.call_args_list] == [(10,), (20,)]
    release()
    io.IOPMAssertionRelease.assert_called_once_with(77)


def test_desktop_rejects_fake_success(monkeypatch):
    import sys
    context = Mock()
    context.__enter__ = Mock(return_value=SimpleNamespace(active=True,
                                result=SimpleNamespace(real_success=False)))
    context.__exit__ = Mock()
    monkeypatch.setitem(sys.modules, "wakepy", SimpleNamespace(keep=SimpleNamespace(running=Mock(return_value=context))))
    with pytest.raises(OSError, match="No real desktop"):
        si._desktop()
    context.__exit__.assert_called_once_with(None, None, None)


def fake_jeepney(monkeypatch, *, reply):
    import sys
    address = Mock(return_value="logind address")
    method = Mock(return_value="inhibit message")
    connection = Mock()
    connection.send_and_get_reply.return_value = reply
    context = Mock()
    context.__enter__ = Mock(return_value=connection)
    context.__exit__ = Mock(return_value=False)
    open_connection = Mock(return_value=context)
    monkeypatch.setitem(sys.modules, "jeepney", SimpleNamespace(DBusAddress=address, new_method_call=method))
    monkeypatch.setitem(sys.modules, "jeepney.io", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "jeepney.io.blocking", SimpleNamespace(open_dbus_connection=open_connection))
    monkeypatch.setitem(sys.modules, "jeepney.low_level", SimpleNamespace(MessageType=SimpleNamespace(method_return=2)))
    return method, connection, open_connection


def test_logind_owns_noninheritable_fd_and_releases_it(monkeypatch):
    import os
    read_fd, write_fd = os.pipe()
    try:
        os.set_inheritable(read_fd, True)
        descriptor = Mock()
        descriptor.to_raw_fd.return_value = read_fd
        reply = SimpleNamespace(header=SimpleNamespace(message_type=2), body=[descriptor])
        method, connection, open_connection = fake_jeepney(monkeypatch, reply=reply)
        release = si._logind()
        method.assert_called_once_with("logind address", "Inhibit", "ssss",
                                      ("sleep", si.APP_NAME, si.REASON, "block"))
        connection.send_and_get_reply.assert_called_once_with("inhibit message", timeout=5)
        open_connection.assert_called_once_with(bus="SYSTEM", enable_fds=True)
        assert not os.get_inheritable(read_fd)
        os.fstat(read_fd)
        release()
        with pytest.raises(OSError):
            os.fstat(read_fd)
    finally:
        os.close(write_fd)
        try:
            os.close(read_fd)
        except OSError:
            pass


def test_logind_error_is_not_treated_as_success(monkeypatch):
    reply = SimpleNamespace(header=SimpleNamespace(message_type=3), body=["permission denied"])
    fake_jeepney(monkeypatch, reply=reply)
    with pytest.raises(OSError, match="permission denied"):
        si._logind()


def test_desktop_success_keeps_context_until_release(monkeypatch):
    import sys
    context = Mock()
    context.__enter__ = Mock(return_value=SimpleNamespace(active=True,
                                result=SimpleNamespace(real_success=True)))
    context.__exit__ = Mock()
    keep = SimpleNamespace(running=Mock(return_value=context))
    monkeypatch.setitem(sys.modules, "wakepy", SimpleNamespace(keep=keep))
    release = si._desktop()
    keep.running.assert_called_once_with(on_fail="raise")
    context.__exit__.assert_not_called()
    release()
    context.__exit__.assert_called_once_with(None, None, None)
