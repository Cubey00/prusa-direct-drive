# Automatic sleep prevention

## Scope and design

The Touch Path Programmer (`python -m pathprogrammer`) and the manual/linked/hidden
calibrator (`python GUI.py`) each acquire an independent OS sleep inhibitor before
constructing any hardware-controlling window. It stays requested until the process
closes, including while idle, printing via PrusaLink, waiting for attention, calibrating,
measuring, and switching between USB and Ethernet. The application's own window/event
loop owns its request; no ownership changes to `DeviceLease`, firmware, force guard,
serial protocol or motion code are needed.

If no real backend can be acquired, startup fails closed with a visible English error.
This deliberately also prevents offline GUI use when inhibition is unavailable; a
separate read-only mode could be added later. CLI diagnostics and simulation tools
are unchanged; this feature only protects the two desktop entrypoints.

| Platform | Mechanism | Notes |
|---|---|---|
| Windows 10/11 | Kernel32 PowerCreateRequest + SystemRequired and ExecutionRequired, plus DisplayRequired | System/Execution must succeed; DisplayRequired (screen stays on, 2026-12-08) is best effort; handle closed on exit. |
| macOS Intel/Apple Silicon | IOKit PreventUserIdleSystemSleep assertion | The display may still sleep; the process owns its assertion. |
| Linux | logind Inhibit(sleep, block) over system D-Bus | File descriptor closed on exit. May also inhibit manual suspend. |
| Linux fallback | Wakepy keep.running (desktop D-Bus) | Availability depends on desktop and session permissions. |

Windows and macOS use the standard library only. Linux needs the platform-marked
`jeepney` and `wakepy` dependencies in `requirements.txt`. No persistent settings,
root/admin privileges or simulated input are used; only Windows also asks to keep the display on. Existing
OS permission/policy may reject a request. An accepted inhibitor is not a guarantee
that no future system event can suspend the host; the indicator says **requested**.

## Operator instructions

- Use AC power and keep the lid open for the entire experiment. Windows Modern Standby
  can terminate system/execution requests on battery five minutes after the system
  sleep timeout. Manual sleep, critical battery, lid closure, forced shutdown, policy
  overrides and power loss are not universally preventable.
- Windows: the screen stays on while the app is open (DisplayRequired); macOS/Linux: screen timeout and locking continue normally (subject to OS/session policy).
- If startup reports failure, install current requirements and check the OS/session
  power-management service. Do not start a hardware run without verified protection.
- An inhibitor is not a substitute for the existing force/telemetry safety mechanisms
  or supervision of research hardware. Do not assume a run can resume after suspend.
- Closing the applications restores normal power policy. If the calibrator is still
  running independently, its own request remains until it exits.

## Verification before merging

Run `python -m pytest -q` on the existing CI matrix (Windows, Ubuntu, Intel macOS,
Apple Silicon macOS). `tests/test_sleep_inhibitor.py` uses fake backends and mock native
APIs; it does not change host power state. In addition, perform real-laptop tests:

1. On AC power set an automatic sleep timeout of 1–2 minutes and a shorter display
   timeout; start the application and check its requested indicator and OS diagnostics.
2. With hardware disconnected first, wait beyond both timeouts. Verify the computer
   stays awake (on Windows the display stays on too; elsewhere it can turn off). Lock/unlock; check normal display behavior.
3. With the actual machine, perform a supervised representative Print and measure cycle,
   including waiting for a print, sensor pickup, calibration and acquisition; verify the
   USB/UDP/Ethernet links stay up and no unexpected timeout gaps appear.
4. Open both applications, close one, verify the remaining process still owns a request.
   Close the last one and verify sleep returns to normal. Repeat after a forced process
   exit with hardware disconnected. Check that the hidden calibrator also exits normally.
5. Test failure by denying or removing available Linux inhibitor mechanisms in a test
   environment. Verify error and no hardware startup; test GNOME and KDE, including
   logind denial and desktop fallback. Verify native support on Windows S3 and Modern
   Standby, Intel and ARM macOS, and at least one systemd Linux desktop. Non-systemd
   Linux may work via the desktop backend but must be validated individually.
6. Test AC-to-battery separately with hardware disconnected; never claim an unlimited
   Modern Standby battery guarantee. Check that the existing safety behavior on actual
   link/telemetry loss is unchanged.

Diagnostics: Windows `powercfg /requests`, macOS `pmset -g assertions`, Linux
`systemd-inhibit --list` (logind backend; desktop fallback uses its own D-Bus service).

References:
- https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-powersetrequest
- https://developer.apple.com/documentation/iokit/kiopmassertiontypepreventuseridlesystemsleep
- https://wiki.freedesktop.org/Software/systemd/logind/
- https://wakepy.readthedocs.io/stable/methods-reference.html
