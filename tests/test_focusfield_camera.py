import importlib.util
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from focusfield.acquisition import Capture, capture_metadata


def test_capture_contract_rejects_missing_or_mislabelled_samples():
    capture = Capture(np.ones((4, 4), dtype=np.uint16)*4095,
                      capture_metadata("Mono12", "123", 1000, 1))
    assert capture.validate() is capture
    capture.pixels[0, 0] = 4096
    with pytest.raises(ValueError, match="bit depth"):
        capture.validate()
    capture.pixels = np.ones((4, 4, 3), dtype=np.uint16)
    with pytest.raises(ValueError, match="two-dimensional"):
        capture.validate()


@pytest.mark.parametrize("wire_format,dtype,bits", [("Mono8", np.uint8, 8), ("Mono10", np.uint16, 10),
    ("Mono12", np.uint16, 12), ("Mono16", np.uint16, 16), ("BayerRG12", np.uint16, 12),
    ("BayerRG12g24IDS", np.uint16, 12),
    ("BayerRG10", np.uint16, 10), ("BayerRG8", np.uint8, 8)])
def test_ids_native_samples_and_format_selected_before_buffer_allocation(monkeypatch, wire_format, dtype, bits):
    packed = wire_format == "BayerRG12g24IDS"
    pixel_format = "BayerRG12" if packed else wire_format
    nodes = {}
    sequence = []
    for key, value in (("PayloadSize", 16), ("PixelFormat", wire_format), ("DeviceSerialNumber", "CAM123"),
                       ("ExposureTime", 1000), ("Gain", 1), ("Width", 4), ("Height", 2),
                       ("OffsetX", 0), ("OffsetY", 0), ("BinningHorizontal", 1), ("BinningVertical", 1)):
        node = Mock()
        node.Value.return_value = value
        node.CurrentEntry.return_value.SymbolicValue.return_value = value
        nodes[key] = node
    pixel_node = nodes["PixelFormat"]
    def set_format(value):
        sequence.append(value)
        pixel_node.CurrentEntry.return_value.SymbolicValue.return_value = value
        pixel_node.Value.return_value = value

    pixel_node.CurrentEntry.return_value.SymbolicValue.return_value = "BayerRG10g40IDS"
    pixel_node.SetCurrentEntry.side_effect = set_format
    nodemap = Mock()
    nodemap.FindNode.side_effect = lambda name: nodes.setdefault(name, Mock())
    stream, device, info = Mock(), Mock(), Mock()
    stream.NumBuffersAnnouncedMinRequired.return_value = 2
    stream.AnnouncedBuffers.return_value = []
    stream.AllocAndAnnounceBuffer.side_effect = lambda size: sequence.append("buffer") or Mock()
    device.RemoteDevice.return_value.NodeMaps.return_value = [nodemap]
    device.DataStreams.return_value = [SimpleNamespace(OpenDataStream=lambda: stream)]
    info.IsOpenable.return_value = True
    info.OpenDevice.return_value = device
    devices = Mock()
    devices.empty.return_value = False
    devices.size.return_value = 1
    devices.__getitem__ = Mock(return_value=info)
    peak, conversion = Mock(), Mock()
    peak.DeviceManager.Instance.return_value.Devices.return_value = devices
    nodes['PixelFormat'].Entries.return_value = [
        SimpleNamespace(AccessStatus=lambda: peak.NodeAccessStatus_ReadWrite, SymbolicValue=lambda: wire_format)]
    expected = np.array([0, 1, 2, 3, 4, 5, 2**(bits-1), 2**bits-1], dtype=dtype).reshape(2, 4)
    conversion.BufferToImage.return_value.get_numpy_2D.return_value = expected
    conversion.BufferToImage.return_value.get_numpy_2D_16.return_value = expected
    conversion.BufferToImage.return_value.ConvertTo.return_value.get_numpy_2D_16.return_value = expected
    buffer = Mock()
    buffer.IsIncomplete.return_value = False
    buffer.FrameID.return_value = 17
    stream.WaitForFinishedBuffer.return_value = buffer
    monkeypatch.setitem(sys.modules, "ids_peak", SimpleNamespace(ids_peak=peak, ids_peak_ipl_extension=conversion))
    ipl = Mock()
    buffer.PixelFormat.return_value = getattr(ipl, f"PixelFormatName_{wire_format}")
    monkeypatch.setitem(sys.modules, "ids_peak_ipl", SimpleNamespace(ids_peak_ipl=ipl))
    monkeypatch.setattr(sys, "platform", "linux")
    camera_class = runpy.run_path(str(Path(__file__).resolve().parents[1] / "ids_camera.py"))["IDS_Camera"]
    camera = camera_class(pixel_format=pixel_format)
    try:
        assert sequence == [wire_format, "buffer", "buffer"]
        capture = camera.capture_raw().validate()
        np.testing.assert_array_equal(capture.pixels, expected)
        assert not np.shares_memory(capture.pixels, expected)
        assert capture.metadata["bit_depth"] == bits
        assert capture.metadata["pixel_format"] == pixel_format
        assert capture.metadata["native_pixel_format"] == wire_format
        assert capture.metadata["camera_serial"] == "CAM123"
        assert capture.metadata["device_frame_id"] == 17
        if packed:
            conversion.BufferToImage.return_value.ConvertTo.assert_called_once_with(ipl.PixelFormatName_BayerRG12)
        else:
            conversion.BufferToImage.return_value.ConvertTo.assert_not_called()
        if bits == 8:
            conversion.BufferToImage.return_value.get_numpy_2D_16.assert_not_called()
        else:
            conversion.BufferToImage.return_value.get_numpy_2D.assert_not_called()
        stream.QueueBuffer.assert_called_with(buffer)
        camera.restart_acquisition()
        nodes['AcquisitionStop'].WaitUntilDone.assert_called_once_with()
        nodes['AcquisitionStart'].WaitUntilDone.assert_called_once_with()
        stream.Flush.assert_called_once_with(peak.DataStreamFlushMode_DiscardAll)
        buffer.IsIncomplete.return_value = True
        with pytest.raises(RuntimeError, match="Incomplete"):
            camera.capture_raw()
        stream.QueueBuffer.assert_called_with(buffer)
    finally:
        camera.close()


@pytest.mark.parametrize("incomplete", [False, True])
def test_ids_full_resolution_bayer_photo_restores_preview(monkeypatch, incomplete):
    camera_path = Path(__file__).resolve().parents[1] / "ids_camera.py"
    peak = SimpleNamespace(AcquisitionStopMode_Default=1, DataStreamFlushMode_DiscardAll=2)
    ipl = SimpleNamespace(PixelFormatName_BayerRG12g24IDS=3, PixelFormatName_BayerRG12=4)
    pixels = np.zeros((3040, 4056), dtype=np.uint16)
    pixels[0, :4] = [1, 0x123, 0xABC, 4095]
    native = Mock()
    native.ConvertTo.return_value.get_numpy_2D_16.return_value = pixels
    extension = SimpleNamespace(BufferToImage=Mock(return_value=native))
    monkeypatch.setitem(sys.modules, "ids_peak", SimpleNamespace(ids_peak=peak, ids_peak_ipl_extension=extension))
    monkeypatch.setitem(sys.modules, "ids_peak_ipl", SimpleNamespace(ids_peak_ipl=ipl))
    monkeypatch.setattr(sys, "platform", "linux")
    camera_class = runpy.run_path(str(camera_path))["IDS_Camera"]
    camera = camera_class.__new__(camera_class)
    camera._closed = False
    camera._stream_started = camera._acquisition_started = True
    camera._lease = None
    camera._last_frame_info = {}
    camera.close = Mock()
    original = dict(Width=1000, Height=500, OffsetX=4, OffsetY=8, BinningHorizontal=2,
                    BinningVertical=2, ReverseX=True)
    values = dict(original, DeviceModelName="U3-38L1XLS-C", TLParamsLocked=1,
                  ExposureTime=1000, Gain=1, DeviceSerialNumber="CAM123")
    nodes = {name: Mock() for name in ("AcquisitionStart", "AcquisitionStop")}

    def value_node(name):
        node = Mock()
        node.IsReadable.return_value = True
        node.Value.side_effect = lambda: values[name]
        node.SetValue.side_effect = lambda value: values.update({name: value})
        return node

    for name in values:
        nodes[name] = value_node(name)
    nodes["Width"].Minimum.return_value = 24
    nodes["Height"].Minimum.return_value = 32
    nodes["Width"].Maximum.side_effect = lambda: 4056 // values["BinningHorizontal"] - values["OffsetX"]
    nodes["Height"].Maximum.side_effect = lambda: 3040 // values["BinningVertical"] - values["OffsetY"]

    def set_binning(name, dimension, full_size, value):
        if values[dimension] > full_size // value:
            raise RuntimeError("ROI too large for requested binning")
        values[name] = value

    nodes["BinningHorizontal"].SetValue.side_effect = lambda value: set_binning("BinningHorizontal", "Width", 4056, value)
    nodes["BinningVertical"].SetValue.side_effect = lambda value: set_binning("BinningVertical", "Height", 3040, value)
    pixel_format = nodes["PixelFormat"] = Mock()
    wire_format = ["BayerRG10g40IDS"]
    pixel_format.CurrentEntry.return_value.SymbolicValue.side_effect = lambda: wire_format[0]
    pixel_format.SetCurrentEntry.side_effect = lambda value: wire_format.__setitem__(0, value)

    def payload_size():
        return values["Width"] * values["Height"] * (12 if wire_format[0] == "BayerRG12g24IDS" else 10) // 8

    nodes["PayloadSize"] = SimpleNamespace(Value=payload_size)
    nodemap = camera.remote_nodemap = Mock()
    nodemap.FindNode.side_effect = lambda name: nodes[name]
    nodemap.TryFindNode.side_effect = nodes.get
    camera.diagnostics = Mock(side_effect=lambda: dict(
        available_pixel_formats=["BayerRG10g40IDS", "BayerRG12g24IDS"],
        features=dict(values, PayloadSize=payload_size())))
    buffer = Mock()
    buffer.IsIncomplete.return_value = incomplete
    buffer.PixelFormat.return_value = ipl.PixelFormatName_BayerRG12g24IDS
    buffer.FrameID.return_value = 10
    stream = camera.data_stream = Mock()
    stream.AnnouncedBuffers.return_value = []
    stream.NumBuffersAnnouncedMinRequired.return_value = 1
    stream.WaitForFinishedBuffer.return_value = buffer

    if incomplete:
        with pytest.raises(RuntimeError, match="Incomplete"):
            camera.capture_raw_full_resolution()
        native.ConvertTo.assert_not_called()
    else:
        capture = camera.capture_raw_full_resolution()
        assert capture.metadata["native_pixel_format"] == "BayerRG12g24IDS"
        assert capture.metadata["bit_depth"] == 12 and capture.metadata["cfa_layout"] == "RGGB"
        assert capture.pixels.shape == (3040, 4056) and not np.shares_memory(capture.pixels, pixels)
        np.testing.assert_array_equal(capture.pixels[0, :4], pixels[0, :4])
        native.ConvertTo.assert_called_once_with(ipl.PixelFormatName_BayerRG12)
    stream.QueueBuffer.assert_any_call(buffer)
    assert [call.args[0] for call in stream.AllocAndAnnounceBuffer.call_args_list] == [
        4056 * 3040 * 12 // 8, 1000 * 500 * 10 // 8]
    assert {name: values[name] for name in original} == original
    assert wire_format == ["BayerRG10g40IDS"] and values["TLParamsLocked"] == 1
    assert stream.StartAcquisition.call_count == 2
    camera.close.assert_not_called()


def test_ids_ipl_unpacking_preserves_twelve_bit_bayer_samples():
    ipl = pytest.importorskip("ids_peak_ipl.ids_peak_ipl")
    image = ipl.Image.CreateFromSize(ipl.PixelFormatName_BayerRG12g24IDS, 4, 2)
    image.get_numpy_1D()[:] = [0x00, 0x12, 0x31, 0xAB, 0xFF, 0xFC] * 2
    unpacked = image.ConvertTo(ipl.PixelFormatName_BayerRG12)
    np.testing.assert_array_equal(unpacked.get_numpy_2D_16(), [[1, 0x123, 0xABC, 4095]] * 2)


@pytest.mark.skipif(importlib.util.find_spec("scientific_camera") is None, reason="optional SCC backend not installed")
@pytest.mark.parametrize("pixel_format,bits", [("Mono16", 16), ("BayerRG8", 8), ("BayerRG10p", 10),
                                              ("BayerRG12p", 12), ("BayerRG12", 12)])
def test_scc_raw_decoder_keeps_native_bit_depth_and_owned_samples(pixel_format, bits):
    from macos_camera import IDS_Camera
    camera = IDS_Camera(backend="simulated", pixel_format=pixel_format)
    try:
        camera.set_exposure(1000)
        camera.set_gain(1)
        camera.restart_acquisition()
        capture = camera.capture_raw().validate()
        assert capture.metadata["bit_depth"] == bits
        assert capture.metadata["pixel_format"] == pixel_format
        assert capture.pixels.ndim == 2 and capture.pixels.flags.owndata
        assert capture.pixels.dtype == (np.uint8 if bits == 8 else np.uint16)
        assert camera.snap().dtype == np.uint8
    finally:
        camera.close()


@pytest.mark.skipif(importlib.util.find_spec("scientific_camera") is None, reason="optional SCC backend not installed")
@pytest.mark.parametrize("pixel_format", ["RGB8", "BayerRG12"])
def test_focusfield_applies_the_nearest_supported_exposure(pixel_format, monkeypatch):
    from dataclasses import replace
    from scientific_camera.types import NumericRange
    from focusfield.acquisition import CameraAdapter
    from focusfield.config import Recipe
    from macos_camera import IDS_Camera

    increment = 37.561381606325426

    def open_camera(**kwargs):
        camera = IDS_Camera(backend="simulated", **kwargs)
        device = camera._camera.device
        limits = NumericRange(increment, 1_999_692.8339575531, increment, "us")
        caps = replace(device.capabilities(), exposure_us=limits)
        monkeypatch.setattr(device, "capabilities", lambda: caps)
        return camera

    monkeypatch.setitem(sys.modules, "ids_camera", SimpleNamespace(IDS_Camera=open_camera))
    adapter = CameraAdapter(Recipe(pixel_format=pixel_format))
    try:
        adapter.open()
        assert adapter.capture().metadata["exposure_us"] == pytest.approx(266 * increment)
    finally:
        adapter.close()


@pytest.mark.skipif(importlib.util.find_spec('scientific_camera') is None, reason='optional SCC backend not installed')
@pytest.mark.parametrize('fmt,bits', [('Mono8', 8), ('Mono16', 16), ('BayerRG8', 8),
                                     ('BayerRG10p', 10), ('BayerRG12p', 12), ('BayerRG12', 12)])
def test_scc_formats_decode_known_native_pixel_values(monkeypatch, fmt, bits):
    from scientific_camera import Frame, FrameMetadata
    from macos_camera import IDS_Camera
    expected = np.array([[0, 1, 2**bits-1, 2**(bits-1)], [3, 4, 5, 6]],
                        dtype=np.uint8 if bits == 8 else np.uint16)
    wire_format = fmt
    if fmt == 'BayerRG12':
        wire_format = 'BayerRG12g24IDS'
        expected = np.array([[1, 0x123, 0xABC, 4095], [2, 0x456, 0x789, 0]], dtype=np.uint16)
        payload = bytes.fromhex("00 12 31 ab ff fc 00 45 62 78 00 09")
    elif fmt.endswith('p'):
        # PFNC standard little-endian contiguous packing, not IDS vendor grouping.
        payload = b''.join(sum(int(v) << (bits*i) for i, v in enumerate(row)).to_bytes(4*bits//8, 'little')
                           for row in expected)
    else:
        payload = expected.astype('<u2' if bits == 16 else 'u1').tobytes()
    frame = Frame(FrameMetadata(camera_id='test', acquisition_index=1, device_frame_id=42,
        status='complete', host_received_monotonic_ns=1, width=4, height=2, stride=len(payload)//2,
        payload_bytes=len(payload), pixel_format=wire_format), payload)
    camera = IDS_Camera(backend='simulated', pixel_format=fmt)
    try:
        monkeypatch.setattr(camera._stream, 'next_frame', lambda **kwargs: frame)
        capture = camera.capture_raw()
        np.testing.assert_array_equal(capture.pixels, expected)
        assert capture.metadata['pixel_format'] == fmt and capture.metadata['native_pixel_format'] == wire_format
        assert capture.metadata['width_px'] == 4 and capture.metadata['height_px'] == 2
        assert capture.metadata['cfa_layout'] == ('RGGB' if fmt.startswith('Bayer') else 'none')
        assert capture.metadata['device_frame_id'] == 42
    finally:
        camera.close()
