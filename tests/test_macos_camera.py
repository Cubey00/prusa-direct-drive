"""The existing camera API uses SCC on macOS and retains IDS peak elsewhere."""
from dataclasses import replace
import importlib.util
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest


ROOT = Path(__file__).resolve().parents[1]
needs_camera_package = pytest.mark.skipif(
    importlib.util.find_spec("scientific_camera") is None,
    reason="SCC compatibility tests require the camera package from requirements-macos.txt")


def test_macos_route_does_not_import_vendor_sdk(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "ids_peak", None)
    monkeypatch.setitem(sys.modules, "ids_peak_ipl", None)
    from macos_camera import IDS_Camera
    namespace = runpy.run_path(str(ROOT / "ids_camera.py"))
    assert namespace["IDS_Camera"] is IDS_Camera


def test_missing_mac_camera_package_has_install_guidance(monkeypatch):
    from macos_camera import IDS_Camera
    monkeypatch.setitem(sys.modules, "scientific_camera", None)
    with pytest.raises(RuntimeError, match="requirements-macos.txt"):
        IDS_Camera(backend="simulated")


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_other_platforms_retain_vendor_camera_contract(platform, monkeypatch):
    peak = Mock()
    nodes, stream, info, device = Mock(), Mock(), Mock(), Mock()
    nodes.FindNode.return_value.Value.return_value = 16
    stream.NumBuffersAnnouncedMinRequired.return_value = 2
    stream.AnnouncedBuffers.return_value = []
    device.RemoteDevice.return_value.NodeMaps.return_value = [nodes]
    device.DataStreams.return_value = [SimpleNamespace(OpenDataStream=lambda: stream)]
    info.IsOpenable.return_value = True
    info.OpenDevice.return_value = device
    devices = Mock()
    devices.empty.return_value = False
    devices.size.return_value = 1
    devices.__getitem__ = Mock(return_value=info)
    peak.DeviceManager.Instance.return_value.Devices.return_value = devices
    expected = np.arange(18, dtype=np.uint8).reshape(2, 3, 3)
    conversion = Mock()
    conversion.BufferToImage.return_value.ConvertTo.return_value.get_numpy_3D.return_value = expected
    monkeypatch.setitem(sys.modules, "ids_peak", SimpleNamespace(
        ids_peak=peak, ids_peak_ipl_extension=conversion))
    monkeypatch.setitem(sys.modules, "ids_peak_ipl", SimpleNamespace(ids_peak_ipl=Mock()))
    with monkeypatch.context() as routing:
        routing.setattr(sys, "platform", platform)
        namespace = runpy.run_path(str(ROOT / "ids_camera.py"))
    camera = namespace["IDS_Camera"]()
    try:
        peak.Library.Initialize.assert_called_once_with()
        actual = camera.snap()
        np.testing.assert_array_equal(actual, expected)
        assert not np.shares_memory(actual, expected)
        camera.set_exposure(50e3)
        nodes.FindNode.assert_called_with("ExposureTime")
        nodes.FindNode.return_value.SetValue.assert_called_with(50e3)
        camera.set_gain(2.0)
        nodes.FindNode.assert_called_with("Gain")
        nodes.FindNode.return_value.SetValue.assert_called_with(2.0)
        stream.WaitForFinishedBuffer.side_effect = TimeoutError
        camera.flush()
    finally:
        camera.close()
    peak.Library.Close.assert_called_once_with()
    camera.close()
    peak.Library.Close.assert_called_once_with()
    with pytest.raises(RuntimeError, match="closed"):
        camera.snap()


@needs_camera_package
def test_macos_camera_public_methods_and_owned_rgb_frames(monkeypatch):
    from macos_camera import IDS_Camera
    monkeypatch.setenv("PRUSA_CAMERA_BACKEND", "simulated")
    camera = IDS_Camera()
    try:
        camera.set_exposure(50e3)
        camera.set_gain(2)
        assert camera._camera.configuration.exposure_us == 50e3
        assert camera._camera.configuration.gain == 2
        camera.flush()
        first = camera.snap()
        original = first.copy()
        assert first.shape == (48, 64, 3) and first.dtype == np.uint8
        assert first.flags.owndata
        second = camera.snap()
        np.testing.assert_array_equal(first, original)
        assert not np.shares_memory(first, second)
        with pytest.raises(Exception):
            camera.set_exposure(0)
        assert camera.snap().shape == first.shape
    finally:
        camera.close()
    camera.close()
    for method in (camera.snap, camera.flush, lambda: camera.set_gain(1),
                   lambda: camera.set_exposure(1000)):
        with pytest.raises(RuntimeError, match="closed"):
            method()


@needs_camera_package
def test_photo_settings_use_the_supported_range_and_increment(monkeypatch):
    from macos_camera import IDS_Camera
    from scientific_camera.types import NumericRange

    camera = IDS_Camera(backend="simulated")
    try:
        device = camera._camera.device
        caps = replace(device.capabilities(), exposure_us=NumericRange(32, 1_900_000, 10, "us"))
        monkeypatch.setattr(device, "capabilities", lambda: caps)

        applied, limits = camera.set_photo_settings(exposure_us=2_000_000, gain=1.24)

        assert limits == (32, 1_899_992)
        assert applied.exposure_us == limits[1]
        assert applied.gain == pytest.approx(1.2)
        camera.snap()
        assert camera._last_frame_info["exposure_us"] == applied.exposure_us
    finally:
        camera.close()


@needs_camera_package
@pytest.mark.parametrize(("ignored", "label"), [("exposure_us", "exposure"), ("gain", "gain")])
def test_photo_settings_require_camera_readback_and_resume_preview(monkeypatch, ignored, label):
    from macos_camera import IDS_Camera

    camera = IDS_Camera(backend="simulated")
    try:
        device = camera._camera.device
        configure = device.configure
        monkeypatch.setattr(device, "configure", lambda request: configure(replace(request, **{ignored: None})))

        with pytest.raises(RuntimeError, match=f"Requested {label} .*camera reported"):
            camera.set_photo_settings(exposure_us=50_000, gain=2)

        assert camera.snap().shape == (48, 64, 3)
    finally:
        camera.close()


@needs_camera_package
@pytest.mark.parametrize("pixel_format", ["Mono8", "Mono16", "BayerRG8", "BayerRG10p", "BayerRG12p",
                                          "BayerRG12g24IDS"])
def test_verified_formats_keep_legacy_rgb8_array_shape(pixel_format):
    from macos_camera import IDS_Camera
    camera = IDS_Camera(backend="simulated")
    try:
        camera._configure(width=8, height=4, pixel_format=pixel_format)
        image = camera.snap()
        assert image.shape == (4, 8, 3) and image.dtype == np.uint8
        assert image.flags.owndata
    finally:
        camera.close()


@needs_camera_package
def test_bayer_rgb_conversion_uses_camera_library(monkeypatch):
    from macos_camera import IDS_Camera
    from scientific_camera import Frame, FrameMetadata
    mosaic = np.zeros((4, 4), dtype=np.uint8)
    mosaic[::2, ::2] = 255
    frame = Frame(FrameMetadata(camera_id="test", acquisition_index=0, device_frame_id=0,
                                status="complete", host_received_monotonic_ns=1,
                                width=4, height=4, stride=4, payload_bytes=16,
                                pixel_format="BayerRG8"), mosaic.tobytes())
    camera = IDS_Camera(backend="simulated")
    try:
        monkeypatch.setattr(camera._stream, "next_frame", lambda **kwargs: frame)
        result = camera.snap()
        assert np.all(result[..., 0] == 255)
        assert not np.any(result[..., 1:])
    finally:
        camera.close()


@needs_camera_package
def test_explicit_selection_and_bad_indices(monkeypatch):
    from macos_camera import IDS_Camera
    monkeypatch.setenv("PRUSA_CAMERA_BACKEND", "simulated")
    for index in (-1, 1):
        with pytest.raises(RuntimeError, match="does not exist"):
            IDS_Camera(index)
    monkeypatch.setenv("PRUSA_CAMERA_ID", "simulated")
    camera = IDS_Camera()
    camera.close()
    with pytest.raises(ValueError, match="aravis or simulated"):
        IDS_Camera(backend="unknown")


@needs_camera_package
@pytest.mark.parametrize("camera_id, expected_mode", [(None, "sync"), ("aravis:gige", None)])
def test_macos_selects_sync_for_the_selected_usb_camera(monkeypatch, camera_id, expected_mode):
    import scientific_camera
    from scientific_camera.backends import aravis
    from macos_camera import IDS_Camera

    driver = SimpleNamespace(usb_mode=None)
    session = Mock()
    session.configuration.pixel_format = "BayerRG12g24IDS"
    session.device.device.get_integer_feature_bounds.return_value = (46_000_000, 300_000_000)
    session.capabilities.return_value.frame_rate = None
    manager = Mock(diagnostics={})
    manager.discover.return_value = [
        scientific_camera.CameraInfo("aravis:usb", "aravis", transport="usb3vision"),
        scientific_camera.CameraInfo("aravis:gige", "aravis", transport="gigevision"),
    ]

    def open_camera(selected_id):
        assert selected_id == (camera_id or "aravis:usb")
        assert driver.usb_mode == expected_mode
        return session

    manager.open.side_effect = open_camera
    monkeypatch.delenv("PRUSA_CAMERA_ID", raising=False)
    monkeypatch.setattr(aravis, "AravisBackend", lambda: driver)
    monkeypatch.setattr(scientific_camera, "CameraManager", lambda **kwargs: manager)
    camera = IDS_Camera(backend="aravis", camera_id=camera_id)
    camera.close()
    limit = session.device.device.set_integer_feature_value
    if expected_mode == "sync":
        # Full frames over synchronous USB on macOS arrive broken at the default 162 MB/s.
        limit.assert_called_once_with("DeviceLinkThroughputLimit", 60_000_000)
    else:
        limit.assert_not_called()


@needs_camera_package
@pytest.mark.parametrize("formats, expected", [(("BayerRG8",), "BayerRG8"),
                                              (("BayerRG10g40IDS", "BayerRG12g24IDS"), "BayerRG12g24IDS"),
                                              (("BayerRG10g40IDS",), None)])
def test_unverified_native_format_is_not_guessed(formats, expected, monkeypatch):
    import scientific_camera
    from macos_camera import IDS_Camera
    session = Mock()
    session.configuration = SimpleNamespace(pixel_format="BayerRG10g40IDS")
    session.capabilities.return_value.pixel_formats = formats
    manager = Mock()
    manager.discover.return_value = [SimpleNamespace(id="native")]
    manager.diagnostics = {}
    manager.open.return_value = session
    monkeypatch.setattr(scientific_camera, "CameraManager", lambda **kwargs: manager)
    if expected is None:
        with pytest.raises(RuntimeError, match="No verified RGB converter"):
            IDS_Camera(backend="simulated")
        session.close.assert_called_once_with()
        session.start_stream.assert_not_called()
    else:
        camera = IDS_Camera(backend="simulated")
        try:
            config, = session.configure.call_args.args
            assert config.pixel_format == expected
        finally:
            camera.close()


@needs_camera_package
def test_missing_native_backend_does_not_fall_back_to_simulator(monkeypatch):
    from macos_camera import IDS_Camera
    monkeypatch.setitem(sys.modules, "gi", None)
    with pytest.raises(RuntimeError, match="backend unavailable") as error:
        IDS_Camera(backend="aravis")
    assert "Set up Aravis 0.8 and PyGObject" in str(error.value)
    assert "Python environment running this app" in str(error.value)
    assert "docs/macos-setup.md" in str(error.value)


@needs_camera_package
def test_camera_ownership_is_released_after_close():
    from macos_camera import IDS_Camera
    camera = IDS_Camera(backend="simulated")
    try:
        with pytest.raises(Exception, match="simulated"):
            IDS_Camera(backend="simulated")
    finally:
        camera.close()
    reopened = IDS_Camera(backend="simulated")
    reopened.close()


def _simulate_ids_sensor(camera, monkeypatch):
    """Give the SCC simulator camera-specific ROI limits and starting preview settings."""
    session = camera._camera
    device = session.device
    limits = device.capabilities()
    writable = (*limits.writable_features, "BinningHorizontal", "BinningVertical",
                "DecimationHorizontal", "ReverseX")
    camera._stop_stream()
    session.info = replace(session.info, model="IDS U3-38L1XLS-C Rev.1.2")
    device.configuration = replace(device.configuration, width=80, height=48,
                                   offset_x=8, offset_y=10, binning_horizontal=2,
                                   binning_vertical=2, decimation_horizontal=2,
                                   reverse_x=True, exposure_us=5000.0, gain=2.0)
    original_configure = device.configure

    def capabilities():
        c = device.configuration
        return replace(limits, writable_features=writable,
                       width=replace(limits.width, maximum=4056 // c.binning_horizontal
                                     // c.decimation_horizontal - c.offset_x),
                       height=replace(limits.height, maximum=3040 // c.binning_vertical - c.offset_y))

    def configure(request):
        c = device.configuration
        bin_x = request.binning_horizontal or c.binning_horizontal
        bin_y = request.binning_vertical or c.binning_vertical
        decimation = request.decimation_horizontal or c.decimation_horizontal
        if c.width > 4056 // bin_x // decimation or c.height > 3040 // bin_y:
            raise RuntimeError("The current ROI is too large for the requested sampling")
        return original_configure(request)

    monkeypatch.setattr(device, "capabilities", capabilities)
    monkeypatch.setattr(device, "configure", configure)
    camera._stream = session.start_stream()
    return session.configuration


@needs_camera_package
def test_macos_photo_panel_saves_full_resolution_fits_and_resumes_preview(qtbot, monkeypatch, tmp_path):
    from astropy.io import fits
    from PySide6.QtCore import QSettings
    from macos_camera import IDS_Camera
    from pathprogrammer.camera_feed import DISABLE_ENV
    from pathprogrammer.ui.photo_panel import PhotoPanel

    settings = QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat)
    settings.setValue("photo_folder", str(tmp_path / "photos"))
    settings.setValue("camera/exposure_ms", 5.0)
    settings.setValue("camera/gain", 2.0)
    monkeypatch.delenv(DISABLE_ENV, raising=False)
    with monkeypatch.context() as routing:
        routing.setattr(sys, "platform", "darwin")
        camera_class = runpy.run_path(str(ROOT / "ids_camera.py"))["IDS_Camera"]
    assert camera_class is IDS_Camera
    camera = camera_class(backend="simulated")
    try:
        original = _simulate_ids_sensor(camera, monkeypatch)
        panel = PhotoPanel(settings, open_camera=lambda: camera)
        qtbot.addWidget(panel)
        try:
            qtbot.waitUntil(panel.photo_btn.isEnabled, timeout=5000)
            assert panel.raw_photos.isEnabled()
            panel.raw_photos.setChecked(True)
            with qtbot.waitSignal(panel.photoSaved, timeout=10000) as saved:
                panel.photo_btn.click()
            path, error = saved.args
            assert error is None and path.name.endswith("_raw.fits")
            with fits.open(path, checksum=True) as hdus:
                raw = hdus[0]
                assert raw.verify_checksum() == 1
                assert raw.data.shape == (3040, 4056) and raw.data.dtype == np.uint16
                assert raw.header["PIXFMT"] == "BayerRG12g24IDS"
                assert raw.header["BAYERPAT"] == "RGGB" and raw.header["BITDEPTH"] == 12
                assert raw.header["EXPTIME"] == 0.005 and raw.header["CAMGAIN"] == 2
                assert raw.header["GAINUNIT"] == "dB"
                frame_id = raw.header["FRAMEID"]
                assert np.all(raw.data[:, ::2] == frame_id % 4096)
                assert np.all(raw.data[:, 1::2] == (frame_id + 1) % 4096)
            assert camera._camera.configuration == original
            with qtbot.waitSignal(panel.frameReady, timeout=5000) as preview:
                pass
            assert preview.args[0].shape == (48, 80, 3)
        finally:
            panel.shutdown()
    finally:
        camera.close()


@needs_camera_package
def test_macos_full_resolution_timeout_restores_preview(monkeypatch):
    from macos_camera import IDS_Camera
    from scientific_camera.errors import CaptureTimeoutError

    camera = IDS_Camera(backend="simulated")
    try:
        original = _simulate_ids_sensor(camera, monkeypatch)

        def capture_raw():
            raw = camera._camera.configuration
            assert (raw.width, raw.height, raw.offset_x, raw.offset_y) == (4056, 3040, 0, 0)
            assert raw.binning_horizontal == raw.binning_vertical == raw.decimation_horizontal == 1
            assert raw.reverse_x is False
            raise CaptureTimeoutError("Timed out waiting for a raw frame")

        monkeypatch.setattr(camera, "capture_raw", capture_raw)
        with pytest.raises(CaptureTimeoutError, match="raw frame"):
            camera.capture_raw_full_resolution()
        assert camera._camera.configuration == original
        assert camera.snap().shape == (48, 80, 3)
    finally:
        camera.close()


@needs_camera_package
@pytest.mark.skipif(sys.platform != "darwin", reason="Tests the native macOS legacy script routes")
def test_imaging_and_benchmark_use_portable_mac_output(monkeypatch, tmp_path):
    import time
    import tifffile
    monkeypatch.setenv("PRUSA_CAMERA_BACKEND", "simulated")
    monkeypatch.setenv("PRUSA_PHOTO_DIR", str(tmp_path / "photos"))
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "matplotlib"))
    imaging = runpy.run_path(str(ROOT / "imaging.py"))
    try:
        assert imaging["PHOTO_FOLDER"] == tmp_path / "photos"
        assert imaging["single_image"]().shape == (48, 64, 3)
        imaging["image_and_annotate"]("macos")
        deadline = time.monotonic() + 5
        while not list((tmp_path / "photos").glob("*.tiff")) and time.monotonic() < deadline:
            time.sleep(0.01)
        path, = (tmp_path / "photos").glob("*.tiff")
        # Wait until the asynchronous writer has finished, not merely created the file. A half
        # written TIFF can also read as an empty array with only a warning (CI 2026-12-08).
        while True:
            try:
                image = tifffile.imread(path)
                if image.shape == (48, 64, 3) or time.monotonic() >= deadline:
                    break
            except (ValueError, OSError):
                if time.monotonic() >= deadline:
                    raise
            time.sleep(0.01)
        assert image.shape == (48, 64, 3) and image.dtype == np.uint8
    finally:
        imaging["camera"].close()
        imaging["save_queue"].put(None)
    benchmark = runpy.run_path(str(ROOT / "camera speedtester.py"))
    try:
        assert benchmark["PHOTO_FOLDER"] == tmp_path / "photos"
        image, timings = benchmark["snap_image_timed"]()
        assert image.shape == (48, 64, 3) and timings["snap_image_ms"] >= 0
    finally:
        benchmark["camera"].close()
        benchmark["save_queue"].put(None)
