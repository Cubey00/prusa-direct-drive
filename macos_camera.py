"""macOS implementation of the existing IDS_Camera API via Scientific Camera Capture.

The printer application and its Windows/Linux IDS peak implementation are unchanged.
Native transport and verified pixel decoding belong to the separate camera package.
"""
import math
import os
import threading

import numpy as np


IDS_GROUPED_BAYER12 = "BayerRG12g24IDS"
BAYER12_WIRE_FORMATS = (IDS_GROUPED_BAYER12, "BayerRG12p")
RAW_FORMATS = {"Mono8", "Mono16", "BayerRG8", "BayerRG10p", *BAYER12_WIRE_FORMATS}
FULL_SENSOR_SAMPLING = dict(binning_horizontal=1, binning_vertical=1,
                            decimation_horizontal=1, decimation_vertical=1,
                            reverse_x=False, reverse_y=False)
SCC_UPDATE_GUIDANCE = "Update Scientific Camera Capture as described in docs/macos-setup.md."
# Synchronous USB reads on macOS lose part of a full 18.5 MB frame at the camera's default link
# speed (162 MB/s): Aravis returns it as 'size-mismatch' (incomplete) and sometimes no complete
# frame came for 8-12 s (2026-12-09: Focus-Field "Check checkerboard" failed with
# 'no retained complete frame before timeout'). Measured on the U3-38L1XLS-C: 162 MB/s almost
# none complete, 100 MB/s ~1 in 4 broken, 80 and 60 MB/s all complete (4.2 / 3.1 fps).
USB_THROUGHPUT_LIMIT_BPS = 60_000_000
FRAME_TIMEOUT_S = 5


def _last_supported_value(bounds):
    if not bounds.increment:
        return bounds.maximum
    steps = math.floor((bounds.maximum - bounds.minimum) / bounds.increment + 1e-9)
    return min(bounds.maximum, bounds.minimum + steps * bounds.increment)


class IDS_Camera:
    def __init__(self, camera_index=0, *, camera_id=None, backend=None, pixel_format=None):
        self._lock = threading.RLock()
        self._camera = self._stream = None
        self._closed = False
        self._lease = None
        self._last_frame_info = {}
        try:
            from scientific_camera import CameraManager, CameraConfiguration
            from scientific_camera.pixels.registry import lookup
        except ModuleNotFoundError as exc:
            if exc.name != "scientific_camera":
                raise
            raise RuntimeError(
                "macOS camera support requires Scientific Camera Capture. "
                "Install with: python -m pip install -r requirements-macos.txt"
            ) from exc
        backend = backend or os.environ.get("PRUSA_CAMERA_BACKEND", "aravis")
        if backend == "aravis":
            from scientific_camera.backends.aravis import AravisBackend
            driver = AravisBackend()
        elif backend == "simulated":
            from scientific_camera.backends.simulated import SimulatedBackend
            driver = SimulatedBackend()
        else:
            raise ValueError("PRUSA_CAMERA_BACKEND must be aravis or simulated")
        manager = CameraManager(backends=[driver])
        devices = manager.discover(backends=[backend])
        if manager.diagnostics:
            detail = manager.diagnostics[backend]
            if backend == "aravis":
                raise RuntimeError(
                    "macOS camera backend unavailable. Set up Aravis 0.8 and PyGObject "
                    "for the Python environment running this app. "
                    f"See docs/macos-setup.md.\n{detail}"
                )
            raise RuntimeError(f"macOS camera backend unavailable: {detail}")
        camera_id = camera_id or os.environ.get("PRUSA_CAMERA_ID")
        if camera_id is None:
            if not isinstance(camera_index, int) or camera_index < 0 or camera_index >= len(devices):
                raise RuntimeError(f"Camera {camera_index} does not exist. Found {len(devices)} camera(s).")
            camera_id = devices[camera_index].id
        usb3 = backend == "aravis" and any(
            info.id == camera_id and info.transport == "usb3vision" for info in devices
        )
        if usb3:
            # Asynchronous USB transfers can stall at acquisition startup on macOS.
            driver.usb_mode = "sync"
        try:
            from device_session import DeviceBusy, DeviceLease
            try:
                self._lease = DeviceLease("camera").acquire()
            except DeviceBusy as exc:
                raise RuntimeError(f"Camera {camera_id} is busy: {exc}") from exc
            self._camera = manager.open(camera_id)
            if usb3:
                self._limit_usb_throughput()
            if pixel_format is not None:
                # FocusField uses the unpacked sample name in recipes and records.
                if pixel_format == "BayerRG12":
                    pixel_format = IDS_GROUPED_BAYER12
                if pixel_format not in RAW_FORMATS:
                    raise ValueError("macOS raw capture requires a verified SCC pixel format")
                if not lookup(pixel_format).decodable:
                    raise RuntimeError(SCC_UPDATE_GUIDANCE)
                if pixel_format not in self._camera.capabilities().pixel_formats:
                    raise RuntimeError(f"Camera does not offer {pixel_format}")
                self._set_capture_config(pixel_format=pixel_format)
            # The legacy snap contract is RGB8. Never guess vendor-specific packing.
            pixel_format = self._camera.configuration.pixel_format
            if not lookup(pixel_format).decodable:
                formats = self._camera.capabilities().pixel_formats
                preview_formats = ("BayerRG8", "BayerRG12p", "BayerRG10p", "Mono8", "Mono16", IDS_GROUPED_BAYER12)
                supported = next((name for name in preview_formats if name in formats and lookup(name).decodable), None)
                if supported is None:
                    raise RuntimeError(
                        f"No verified RGB converter for {pixel_format}. "
                        + (SCC_UPDATE_GUIDANCE if IDS_GROUPED_BAYER12 in formats else
                           "Select a Mono/Bayer RG format supported by Scientific Camera Capture.")
                    )
                self._camera.configure(CameraConfiguration(pixel_format=supported))
            self._stream = self._camera.start_stream()
        except Exception:
            self.close()
            raise

    def _limit_usb_throughput(self):
        """Cap the camera's USB link (see USB_THROUGHPUT_LIMIT_BPS) on the idle camera, then run
        at the highest frame rate the cap allows. A camera without the node is left alone."""
        native = getattr(getattr(self._camera, "device", None), "device", None)
        if native is None or not hasattr(native, "is_feature_available"):
            return
        if not native.is_feature_available("DeviceLinkThroughputLimit"):
            return
        low, high = native.get_integer_feature_bounds("DeviceLinkThroughputLimit")
        native.set_integer_feature_value("DeviceLinkThroughputLimit",
                                         max(low, min(high, USB_THROUGHPUT_LIMIT_BPS)))
        rate = self._camera.capabilities().frame_rate
        if rate is not None:
            from scientific_camera import CameraConfiguration
            self._camera.configure(CameraConfiguration(frame_rate=_last_supported_value(rate)))

    def _next_complete_frame(self):
        from scientific_camera.errors import CaptureTimeoutError
        try:
            return self._stream.next_frame(timeout=FRAME_TIMEOUT_S)
        except CaptureTimeoutError as exc:
            stats = self._stream.stats()
            raise CaptureTimeoutError(
                f"no complete camera frame within {FRAME_TIMEOUT_S} s: {stats.delivered_frames} "
                f"frames arrived, {stats.incomplete_frames} of them incomplete (USB transfer). "
                "Check the camera cable and USB port.") from exc

    def _ensure_open(self):
        if self._closed:
            raise RuntimeError("Camera has been closed.")

    def flush(self):
        """The next snap already waits for a new complete frame, so no stale queue is used."""
        with self._lock:
            self._ensure_open()

    def snap(self):
        """Return an owned RGB8 array, matching the existing camera consumer contract."""
        frame = self.snap_frame()
        return frame if isinstance(frame, np.ndarray) else frame.rgb()

    def snap_frame(self):
        """The next frame, converted only as far as it is used: a Bayer frame comes back as a
        pathprogrammer.preview_frames.BayerFrame (decoded on first use, rgb() = what snap() gives,
        preview() shrinks the raw mosaic before demosaicing); a mono frame as snap()'s RGB8 array.
        Only the wait for the frame happens here, the conversion on whichever thread uses it."""
        from scientific_camera.pixels.demosaic import demosaic_rggb
        from scientific_camera.pixels.registry import lookup
        from scientific_camera.pixels.standard import decode
        from pathprogrammer.preview_frames import BayerFrame, to_uint8
        with self._lock:
            self._ensure_open()
            frame = self._next_complete_frame()
            if frame.metadata.status != "complete":
                raise RuntimeError("Incomplete SCC frame")
            self._last_frame_info = self._frame_info(frame)
        spec = lookup(frame.metadata.pixel_format)
        if spec.cfa:
            # SCC frames own their payload and decode() copies, so decoding later is safe.
            return BayerFrame(lambda: decode(frame), demosaic_rggb, spec.bit_depth)
        samples = decode(frame)
        return to_uint8(np.repeat(samples[..., None], 3, axis=2), spec.bit_depth)

    def _configure(self, **values):
        from scientific_camera import CameraConfiguration
        with self._lock:
            self._ensure_open()
            self._stream.stop()
            self._stream = None
            try:
                self._camera.configure(CameraConfiguration(**values))
            finally:
                self._stream = self._camera.start_stream()

    def set_exposure(self, exposure_us):
        self.set_photo_settings(exposure_us=exposure_us, gain=None, clamp_to_range=False)

    def set_gain(self, gain):
        self._configure(gain=gain)

    def set_photo_settings(self, *, exposure_us, gain, clamp_to_range=True):
        """Apply camera settings using supported increments and verify readback."""
        from scientific_camera import CameraConfiguration
        from scientific_camera.errors import ConfigurationError

        with self._lock:
            self._ensure_open()
            self._stop_stream()
            try:
                caps = self._camera.capabilities()
                settings = {}
                controls = (("exposure_us", exposure_us, caps.exposure_us, 0.5),
                            ("gain", gain, caps.gain, 0.05))  # half the displayed unit for each control
                for name, requested, bounds, _ in controls:
                    if requested is None:
                        continue
                    if bounds is None:
                        raise RuntimeError(f"Camera did not report the supported {name} range")
                    if not clamp_to_range and not bounds.minimum <= requested <= bounds.maximum:
                        raise ConfigurationError(f"{name} outside {bounds}")
                    value = min(max(requested, bounds.minimum), _last_supported_value(bounds))
                    if bounds.increment:
                        steps = round((value - bounds.minimum) / bounds.increment)
                        value = min(bounds.maximum, bounds.minimum + steps * bounds.increment)
                    settings[name] = value
                exposure_limits = (None if caps.exposure_us is None else
                                   (caps.exposure_us.minimum, _last_supported_value(caps.exposure_us)))
                applied = self._camera.configure(CameraConfiguration(**settings))
                for name, _, bounds, tolerance in controls:
                    if name not in settings:
                        continue
                    expected = settings[name]
                    readback = getattr(applied, name)
                    if bounds.increment:
                        tolerance = min(tolerance, bounds.increment / 2)
                    if readback is None or not math.isclose(readback, expected, rel_tol=0, abs_tol=tolerance):
                        unit = " µs" if name == "exposure_us" else ""
                        label = "exposure" if name == "exposure_us" else name
                        actual = "unavailable" if readback is None else f"{readback:g}{unit}"
                        raise RuntimeError(f"Requested {label} {expected:g}{unit}, camera reported {actual}")
                return applied, exposure_limits
            finally:
                self._stream = self._camera.start_stream()

    def capture_info(self, pixel_format=None):
        from focusfield.acquisition import capture_metadata
        config = self._camera.configuration
        sample_format = pixel_format or config.pixel_format
        if sample_format == IDS_GROUPED_BAYER12:
            sample_format = "BayerRG12"
        info = capture_metadata(sample_format, self._camera.info.serial or self._camera.info.id,
                                config.exposure_us, config.gain, native_pixel_format=config.pixel_format,
                                backend=f"scc_{self._camera.info.backend}",
                                simulated=self._camera.info.backend == "simulated")
        info.update(self._last_frame_info)
        return info

    def diagnostics(self):
        from focusfield.camera_info import FEATURES
        features = {}
        for name in FEATURES:
            try:
                value = self._camera.read_feature(name)
                features[name] = value if type(value) in (str, int, float, bool) else None
            except Exception:
                features[name] = None
        c = self._camera.configuration
        features.update(Width=c.width, Height=c.height, OffsetX=c.offset_x, OffsetY=c.offset_y)
        return dict(backend=f"scc_{self._camera.info.backend}", features=features,
                    available_pixel_formats=list(self._camera.capabilities().pixel_formats),
                    native_pixel_format=c.pixel_format, hardware_validated=False)

    @staticmethod
    def _frame_info(frame):
        m = frame.metadata
        info = dict(device_frame_id=m.device_frame_id, acquisition_status=m.status,
                    scc_host_received_monotonic_ns=m.host_received_monotonic_ns,
                    device_timestamp=m.device_timestamp, device_timestamp_unit=m.device_timestamp_unit,
                    device_timestamp_frequency_hz=m.device_timestamp_frequency_hz,
                    device_clock_domain=m.timestamp_validity + "; not synchronized to host",
                    payload_bytes=m.payload_bytes, width_px=m.width, height_px=m.height)
        if m.exposure_us is not None:
            info['exposure_us'] = m.exposure_us
        if m.gain is not None:
            info['gain'] = m.gain
        if m.gain_unit:
            info['gain_unit'] = m.gain_unit
        return info

    def capture_raw(self):
        from scientific_camera.pixels.standard import decode
        from focusfield.acquisition import Capture
        with self._lock:
            self._ensure_open()
            frame = self._next_complete_frame()
            if frame.metadata.status != "complete":
                raise RuntimeError("Incomplete SCC frame")
            if frame.metadata.pixel_format not in RAW_FORMATS:
                raise RuntimeError("Unsupported SCC raw pixel format")
            if frame.metadata.pixel_format != self._camera.configuration.pixel_format:
                raise RuntimeError("SCC frame pixel format differs from the camera setting")
            samples = np.array(decode(frame), copy=True, order="C")
            from focusfield.camera_info import validate_raw_geometry
            inventory = self.diagnostics()
            validate_raw_geometry(inventory, frame.metadata.pixel_format)
            self._last_frame_info = self._frame_info(frame)
            info = self.capture_info(frame.metadata.pixel_format)
            info.update(device_frame_id=frame.metadata.device_frame_id,
                        scc_host_received_monotonic_ns=frame.metadata.host_received_monotonic_ns)
            info["camera_inventory"] = inventory
            return Capture(samples, info).validate()

    def _stop_stream(self):
        if self._stream is not None:
            self._stream.stop()
            self._stream = None

    def _set_capture_config(self, **values):
        """Set fields on an idle SCC session and verify its camera readback."""
        from scientific_camera import CameraConfiguration

        current = self._camera.configuration
        values = {name: value for name, value in values.items()
                  if value is not None and getattr(current, name) != value}
        if values:
            actual = self._camera.configure(CameraConfiguration(**values))
            for name, value in values.items():
                if getattr(actual, name) != value:
                    raise RuntimeError(f"SCC camera did not set {name} to {value}")

    def _roi_sizes(self, bound):
        caps = self._camera.capabilities()
        if caps.width is None or caps.height is None:
            raise RuntimeError("SCC camera did not report its ROI limits")
        return {name: int(getattr(getattr(caps, name), bound)) for name in ("width", "height")}

    def _restore_capture_config(self, original):
        current = self._camera.configuration
        if current == original:
            return
        sampling = {name: getattr(original, name) for name in FULL_SENSOR_SAMPLING
                    if getattr(original, name) is not None}
        self._set_capture_config(offset_x=0, offset_y=0)
        if any(getattr(current, name) != value for name, value in sampling.items()):
            # Shrink the full image before restoring a smaller binned sensor footprint.
            self._set_capture_config(**self._roi_sizes("minimum"))
        self._set_capture_config(pixel_format=original.pixel_format)
        self._set_capture_config(**sampling)
        self._set_capture_config(width=original.width, height=original.height)
        self._set_capture_config(offset_x=original.offset_x, offset_y=original.offset_y)
        self._set_capture_config(exposure_us=original.exposure_us, gain=original.gain,
                                 frame_rate=original.frame_rate)

    def capture_raw_full_resolution(self):
        """Capture at the full unbinned sensor size and resume the previous preview."""
        from scientific_camera.pixels.registry import lookup

        with self._lock:
            self._ensure_open()
            original = self._camera.configuration
            if not lookup(IDS_GROUPED_BAYER12).decodable or not hasattr(original, "binning_horizontal"):
                raise RuntimeError(SCC_UPDATE_GUIDANCE)
            if original.offset_x is None or original.offset_y is None:
                raise RuntimeError("SCC camera did not report its ROI offsets")
            sampling = {name: value for name, value in FULL_SENSOR_SAMPLING.items()
                        if getattr(original, name) is not None}
            restored = False
            try:
                self._stop_stream()
                try:
                    available = self._camera.capabilities().pixel_formats
                    target = next((name for name in BAYER12_WIRE_FORMATS if name in available), None)
                    if target is None:
                        raise RuntimeError("This camera does not offer a supported 12-bit Bayer format")

                    self._set_capture_config(offset_x=0, offset_y=0)
                    if any(getattr(original, name) != value for name, value in sampling.items()):
                        self._set_capture_config(**self._roi_sizes("minimum"))
                    self._set_capture_config(**sampling)
                    self._set_capture_config(pixel_format=target)
                    size = self._roi_sizes("maximum")
                    width, height = size["width"], size["height"]
                    if ("U3-38L1XLS-C" in (self._camera.info.model or "")
                            and (width, height) != (4056, 3040)):
                        raise RuntimeError(f"Expected full sensor size 4056 × 3040, got {width} × {height}")
                    self._set_capture_config(**size)
                    self._stream = self._camera.start_stream()
                    capture = self.capture_raw()
                    if capture.pixels.shape != (height, width):
                        raise RuntimeError("SCC raw frame dimensions differ from full sensor size")
                    return capture
                finally:
                    self._stop_stream()
                    self._restore_capture_config(original)
                    self._stream = self._camera.start_stream()
                    self._last_frame_info = {}
                    restored = True
            except Exception:
                if not restored:
                    # The feed can reopen the camera if its stream could not be restored.
                    try:
                        self.close()
                    except Exception:
                        pass
                raise

    # restart_acquisition frees the old Aravis stream with its buffers and starts acquisition on a
    # new one: no queued frame survives it and the USB3 Vision block ID (device_frame_id) starts
    # over. focusfield.acquisition.CameraAdapter then starts a new frame ID epoch.
    RESTART_RESETS_FRAME_IDS = True

    def restart_acquisition(self):
        with self._lock:
            self._ensure_open()
            self._stream.stop()
            self._stream = self._camera.start_stream()

    def close(self):
        with self._lock:
            if self._closed:
                return
            try:
                if self._camera is not None:
                    self._camera.close()
            finally:
                self._closed = True
                if self._lease is not None:
                    self._lease.release()
                    self._lease = None

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
