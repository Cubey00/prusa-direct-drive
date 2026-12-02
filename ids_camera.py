import numpy as np
import sys


IDS_GROUPED_BAYER12 = "BayerRG12g24IDS"
BAYER12_WIRE_FORMATS = (IDS_GROUPED_BAYER12, "BayerRG12")

if sys.platform != "darwin":
    from ids_peak import ids_peak as peak
    from ids_peak import ids_peak_ipl_extension

    from ids_peak_ipl import ids_peak_ipl


class IDS_Camera:
    """
    just do:

        camera = IDS_Camera()
        image = camera.snap()
    """

    def __init__(self, camera_index=0, *, pixel_format=None):
        """
        Open the IDS camera and prepare it for image acquisition.

        camera_index=0 means:

            "Use the first IDS camera that is found."

        If you have multiple IDS cameras connected, you could use:

            IDS_Camera(camera_index=1)

        to use the second camera.
        """

        # These variables will hold the IDS objects we create below.
        self.device = None
        self.data_stream = None
        self.remote_nodemap = None

        # We use this to prevent accidentally using the camera after
        # camera.close() has been called.
        self._closed = False
        self._stream_started = False
        self._acquisition_started = False
        self._lease = None
        self._last_frame_info = {}


        # ===================================================================
        # 1. START IDS PEAK
        # ===================================================================
        peak.Library.Initialize()


        try:
            from device_session import DeviceLease
            self._lease = DeviceLease("camera").acquire()

            # =================================================================
            # 2. FIND CONNECTED CAMERAS
            # =================================================================
            #
            # DeviceManager is IDS peak's way of finding cameras connected
            # to the computer.
            #
            # This can find cameras connected via USB3 Vision, such as
            # your U3-38L1XLS-C.
            #
            device_manager = peak.DeviceManager.Instance()

            # Ask the DeviceManager to rescan the computer for cameras.
            device_manager.Update()

            # Get the list of cameras that were found.
            devices = device_manager.Devices()


            # If the list is empty, there is no camera available.
            if devices.empty():
                raise RuntimeError(
                    "No IDS camera found. "
                    "Check that the camera is connected."
                )


            # Make sure the requested camera actually exists.
            if camera_index >= devices.size():
                raise RuntimeError(
                    f"Camera {camera_index} does not exist. "
                    f"Found {devices.size()} camera(s)."
                )


            # =================================================================
            # 3. OPEN THE CAMERA
            # =================================================================

            device_info = devices[camera_index]


            # Check whether another program is already using the camera.
            if not device_info.IsOpenable():
                raise RuntimeError(
                    "The IDS camera was found, but it cannot be opened. "
                    "Is IDS peak Cockpit or another program using it?"
                )


            # Actually open the camera.
            #
            # "Control" means that we want to be able to change camera
            # settings as well as acquire images.
            #
            self.device = device_info.OpenDevice(
                peak.DeviceAccessType_Control
            )


            # =================================================================
            # 4. GET THE CAMERA'S SETTINGS
            # =================================================================
            #
            # IDS cameras expose their settings through a GenICam "node map".
            #
            # You can think of this as a dictionary of camera controls:
            #
            #     ExposureTime
            #     Gain
            #     Width
            #     Height
            #     PixelFormat
            #     AcquisitionMode
            #     ...
            #
            # We save the node map because we will use it later.
            #
            self.remote_nodemap = (
                self.device.RemoteDevice().NodeMaps()[0]
            )

            # Select the transport format before allocating payload buffers.
            if pixel_format is not None:
                supported = {"Mono8", "Mono10", "Mono12", "Mono16", "BayerRG8", "BayerRG10", "BayerRG12"}
                if pixel_format not in supported:
                    raise ValueError("IDS raw capture requires a supported Mono/BayerRG format")
                pixel_node = self.remote_nodemap.FindNode("PixelFormat")
                wire_format = pixel_format
                if pixel_format == "BayerRG12":
                    available = self.diagnostics()["available_pixel_formats"]
                    if "BayerRG12" not in available and IDS_GROUPED_BAYER12 in available:
                        wire_format = IDS_GROUPED_BAYER12
                        if not hasattr(ids_peak_ipl, "PixelFormatName_BayerRG12g24IDS"):
                            raise RuntimeError("Update IDS peak IPL for BayerRG12g24IDS, or use Quick check (RGB8)")
                pixel_node.SetCurrentEntry(wire_format)
                for name in ("ExposureAuto", "GainAuto"):
                    try:
                        self.remote_nodemap.FindNode(name).SetCurrentEntry("Off")
                    except Exception:
                        pass  # Capture readback is checked; physical processing verification is still required.
                if pixel_node.CurrentEntry().SymbolicValue() != wire_format:
                    raise RuntimeError("Native pixel format readback differs from requested format")


            # =================================================================
            # 5. OPEN THE CAMERA'S DATA STREAM
            # =================================================================

            self.data_stream = (
                self.device.DataStreams()[0].OpenDataStream()
            )
            self._start_stream()

        except Exception:

            # If anything went wrong while setting up the camera,
            # make sure we clean up whatever was successfully created.
            self.close()

            # Then pass the original error back to the user.
            raise


    def _start_stream(self):
        nodes = self.remote_nodemap
        stream = self.data_stream
        size = nodes.FindNode("PayloadSize").Value()
        for _ in range(stream.NumBuffersAnnouncedMinRequired()):
            stream.QueueBuffer(stream.AllocAndAnnounceBuffer(size))
        nodes.FindNode("TLParamsLocked").SetValue(1)
        stream.StartAcquisition()
        self._stream_started = True
        nodes.FindNode("AcquisitionStart").Execute()
        self._acquisition_started = True

    def _stop_stream(self):
        """Stop and release buffers before changing the camera's payload size."""
        nodes = self.remote_nodemap
        stream = self.data_stream
        if self._acquisition_started:
            stop = nodes.FindNode("AcquisitionStop")
            stop.Execute()
            stop.WaitUntilDone()
            self._acquisition_started = False
        if self._stream_started:
            stream.StopAcquisition(peak.AcquisitionStopMode_Default)
            self._stream_started = False
        stream.Flush(peak.DataStreamFlushMode_DiscardAll)
        for buffer in stream.AnnouncedBuffers():
            stream.RevokeBuffer(buffer)
        nodes.FindNode("TLParamsLocked").SetValue(0)

    # =========================================================================
    # SNAP AND FLUSH
    # =========================================================================

    def flush(self):
        """
        Discard any stale/queued frames so the next real capture is fresh.
        Unlike data_stream.Flush(DiscardAll), this works while acquisition
        is running, by draining ready buffers with a short timeout instead.
        """
        if self._closed:
            raise RuntimeError("Camera has been closed.")

        while True:
            try:
                # Very short timeout: if a frame is already sitting ready,
                # this returns almost instantly. If none is ready, it times
                # out quickly and we know the queue is drained.
                buffer = self.data_stream.WaitForFinishedBuffer(10)  # 10 ms
            except Exception:
                # Timeout (no more buffered frames) -> queue is empty, done.
                break

            # Put the stale buffer straight back for reuse, without processing it.
            self.data_stream.QueueBuffer(buffer)

    def snap(self):
        """
        Capture one image.

        Returns
        -------
        numpy.ndarray

            For your colour camera this should be approximately:

                (3040, 4056, 3)

            corresponding to:

                height × width × RGB channels

        The returned NumPy array is independent of the IDS buffer,
        so you can safely keep it after this function returns.
        """

        # Don't allow somebody to take a picture after camera.close().
        if self._closed:
            raise RuntimeError(
                "Camera has been closed."
            )


        # =====================================================================
        # 1. WAIT FOR AN IMAGE
        # =====================================================================
        #
        # The camera is continuously acquiring.
        #
        # WaitForFinishedBuffer() waits until the camera has filled one
        # of our buffers with an image.
        #
        # 5000 means:
        #
        #     wait a maximum of 5000 milliseconds = 5 seconds
        #
        # If no image arrives within 5 seconds, IDS will raise an error.
        #
        buffer = self.data_stream.WaitForFinishedBuffer(5000)


        try:

            # =================================================================
            # 2. TURN THE IDS BUFFER INTO AN IDS IMAGE
            # =================================================================
            #
            # At this point "buffer" is essentially a chunk of memory
            # containing the raw image received from the camera.
            #
            # BufferToImage() makes it available as an IDS IPL image,
            # which gives us convenient image-processing functions.
            #
            image = ids_peak_ipl_extension.BufferToImage(
                buffer
            )


            # =================================================================
            # 3. CONVERT THE CAMERA'S COLOUR DATA
            # =================================================================
            #
            # Your U3-38L1XLS-C is a colour camera.
            #
            # Its sensor uses a Bayer colour filter, so the raw camera
            # image isn't necessarily:
            #
            #     [R G B]
            #     [R G B]
            #
            # for every pixel.
            #
            # Instead, the pixels contain a Bayer pattern from which the
            # RGB image needs to be reconstructed ("debayered").
            #
            # IDS IPL can perform this conversion for us.
            #
            # We convert to RGB8:
            #
            #     RGB
            #     8 bits per colour channel
            #
            # giving us the familiar NumPy representation:
            #
            #     height × width × 3
            #
            image = image.ConvertTo(
                ids_peak_ipl.PixelFormatName_RGB8
            )


            # =================================================================
            # 4. GET THE IMAGE AS A NUMPY ARRAY
            # =================================================================
            #
            # IDS IPL provides the image data in a NumPy-compatible form.
            #
            # get_numpy_3D() is appropriate for our RGB image because
            # it has three dimensions:
            #
            #     height
            #     width
            #     colour channel
            #
            # So we should get:
            #
            #     (3040, 4056, 3)
            #
            # for a full-resolution image from your camera.
            #
            array = image.get_numpy_3D()


            # =================================================================
            # 5. MAKE OUR OWN COPY
            # =================================================================
            #
            # This is VERY important.
            #
            # "array" is associated with the IDS image/buffer.
            #
            # We are about to return the camera buffer to IDS so that
            # it can be reused for the next image.
            #
            # Therefore we make a completely independent NumPy copy.
            #
            self._last_frame_info = self._buffer_info(buffer)
            return np.array(array, copy=True)


        finally:

            # =================================================================
            # 6. RETURN THE BUFFER TO IDS
            # =================================================================
            #
            # We have finished using this buffer.
            #
            # Put it back into the queue so that the camera can use it
            # again for another image.
            #
            self.data_stream.QueueBuffer(buffer)


    # =========================================================================
    # EXPOSURE
    # =========================================================================

    def set_exposure(self, exposure_us):
        """
        Set the camera exposure time.

        Parameters
        ----------
        exposure_us : float
            Exposure time in microseconds.

        Examples
        --------
        1000  = 1 ms
        5000  = 5 ms
        10000 = 10 ms
        """

        # Find the camera's ExposureTime setting.
        exposure_node = self.remote_nodemap.FindNode(
            "ExposureTime"
        )

        # Set it.
        exposure_node.SetValue(exposure_us)


    # =========================================================================
    # GAIN
    # =========================================================================

    def set_gain(self, gain):
        """
        Set the camera gain.

        The exact valid range depends on the camera configuration.
        """

        # Find the camera's Gain setting.
        gain_node = self.remote_nodemap.FindNode(
            "Gain"
        )

        # Set the requested gain.
        gain_node.SetValue(gain)

    def capture_info(self, pixel_format=None):
        from focusfield.acquisition import capture_metadata
        native = self.remote_nodemap.FindNode("PixelFormat").CurrentEntry().SymbolicValue()
        info = capture_metadata(pixel_format or native,
            self.remote_nodemap.FindNode("DeviceSerialNumber").Value(),
            self.remote_nodemap.FindNode("ExposureTime").Value(),
            self.remote_nodemap.FindNode("Gain").Value(), native_pixel_format=native, backend="ids_peak")
        info.update(self._last_frame_info)
        return info

    def diagnostics(self):
        from focusfield.camera_info import peak_inventory
        return peak_inventory(self.remote_nodemap, peak)

    def _buffer_info(self, buffer):
        info = {"acquisition_status": "complete"}
        try:
            frame_id = buffer.FrameID()
            if type(frame_id) is int:
                info["device_frame_id"] = frame_id
        except Exception:
            pass  # Legacy RGB preview must not depend on optional metadata support.
        try:
            stamp = buffer.Timestamp_ns()
            if type(stamp) is int:
                info.update(device_timestamp=stamp, device_timestamp_unit="ns",
                            device_clock_domain="camera; not synchronized to host; exposure meaning unverified")
        except Exception:
            pass
        return info

    def capture_raw(self):
        from focusfield.acquisition import Capture
        from focusfield.camera_info import validate_raw_geometry

        if self._closed:
            raise RuntimeError("Camera has been closed.")
        source_format = self.remote_nodemap.FindNode("PixelFormat").CurrentEntry().SymbolicValue()
        pixel_format = "BayerRG12" if source_format in BAYER12_WIRE_FORMATS else source_format
        if pixel_format not in {"Mono8", "Mono10", "Mono12", "Mono16", "BayerRG8", "BayerRG10", "BayerRG12"}:
            raise RuntimeError(f"Unsupported IDS raw pixel format: {source_format}")
        buffer = self.data_stream.WaitForFinishedBuffer(5000)
        try:
            if buffer.IsIncomplete():
                raise RuntimeError("Incomplete IDS frame")
            if buffer.PixelFormat() != getattr(ids_peak_ipl, f"PixelFormatName_{source_format}"):
                raise RuntimeError("IDS frame pixel format differs from the camera setting")
            native = ids_peak_ipl_extension.BufferToImage(buffer)
            if source_format == IDS_GROUPED_BAYER12:
                # Expand the IDS transport packing into one 12-bit sample per pixel, retaining RGGB.
                native = native.ConvertTo(ids_peak_ipl.PixelFormatName_BayerRG12)
            self._last_frame_info = self._buffer_info(buffer)
            info = self.capture_info(pixel_format)
            # Unpacked formats above eight bits need the explicit uint16 view.
            view = native.get_numpy_2D() if info["bit_depth"] == 8 else native.get_numpy_2D_16()
            pixels = np.array(view, copy=True)
            inventory = self.diagnostics()
            validate_raw_geometry(inventory, pixel_format)
            features = inventory["features"]
            info.update(camera_inventory=inventory, payload_bytes=features["PayloadSize"])
            for node, key in (("Width", "width_px"), ("Height", "height_px")):
                if type(features[node]) is int:
                    info[key] = features[node]
            return Capture(pixels, info).validate()
        finally:
            self.data_stream.QueueBuffer(buffer)

    def capture_raw_full_resolution(self):
        """Take a fresh 12-bit Bayer photo at full sensor size, then restore the live stream."""
        from focusfield.camera_info import read_node

        if self._closed:
            raise RuntimeError("Camera has been closed.")
        nodemap = self.remote_nodemap
        pixel_format = nodemap.FindNode("PixelFormat")
        original_format = pixel_format.CurrentEntry().SymbolicValue()
        available = self.diagnostics()["available_pixel_formats"]
        target_format = next((name for name in BAYER12_WIRE_FORMATS if name in available), None)
        if target_format is None:
            raise RuntimeError("This camera does not offer a supported 12-bit Bayer format")

        offsets = [nodemap.FindNode(name) for name in ("OffsetX", "OffsetY")]
        dimensions = [nodemap.FindNode(name) for name in ("Width", "Height")]
        sampling = [(nodemap.TryFindNode(name), value) for name, value in (
            ("BinningHorizontal", 1), ("BinningVertical", 1),
            ("DecimationHorizontal", 1), ("DecimationVertical", 1),
            ("ReverseX", False), ("ReverseY", False),
        )]
        sampling = [(node, value) for node, value in sampling if node is not None and node.IsReadable()]
        original = [(node, node.Value()) for node in dimensions + offsets]
        original_sampling = [(node, node.Value()) for node, _ in sampling]
        resampling = any(type(target) is int and current != target
                         for (_, current), (_, target) in zip(original_sampling, sampling))

        def set_value(node, value):
            if node.Value() != value:
                node.SetValue(value)
            if node.Value() != value:
                raise RuntimeError(f"IDS camera did not set {node.Name()} to {value}")

        def set_format(name):
            if pixel_format.CurrentEntry().SymbolicValue() != name:
                pixel_format.SetCurrentEntry(name)
            if pixel_format.CurrentEntry().SymbolicValue() != name:
                raise RuntimeError(f"IDS camera did not set pixel format to {name}")

        def clear_roi():
            for node in offsets:
                set_value(node, 0)
            if resampling:
                # Fit both sampling modes before changing the binning/decimation factors.
                for node in dimensions:
                    set_value(node, node.Minimum())

        try:
            self._stop_stream()
        except Exception:
            self.close()
            raise
        try:
            clear_roi()
            for node, value in sampling:
                set_value(node, value)
            set_format(target_format)
            width, height = (node.Maximum() for node in dimensions)
            if ("U3-38L1XLS-C" in str(read_node(nodemap, "DeviceModelName"))
                    and (width, height) != (4056, 3040)):
                raise RuntimeError(f"Expected full sensor size 4056 × 3040, got {width} × {height}")
            for node, value in zip(dimensions, (width, height)):
                set_value(node, value)
            self._start_stream()
            capture = self.capture_raw()
            if capture.pixels.shape != (height, width):
                raise RuntimeError("IDS raw frame dimensions differ from full sensor size")
            return capture
        finally:
            try:
                self._stop_stream()
                clear_roi()
                set_format(original_format)
                for node, value in original_sampling:
                    set_value(node, value)
                for node, value in original:
                    set_value(node, value)
                self._start_stream()
            except Exception:
                self.close()  # The live feed will reopen the camera if restoration failed.
                raise

    def restart_acquisition(self):
        """Discard queued/in-flight pre-motion exposures, without changing pixel format."""
        if self._closed:
            raise RuntimeError("Camera has been closed.")
        self.remote_nodemap.FindNode("AcquisitionStop").Execute()
        self.remote_nodemap.FindNode("AcquisitionStop").WaitUntilDone()
        self.data_stream.StopAcquisition(peak.AcquisitionStopMode_Default)
        self.data_stream.Flush(peak.DataStreamFlushMode_DiscardAll)
        for buffer in self.data_stream.AnnouncedBuffers():
            self.data_stream.QueueBuffer(buffer)
        self.data_stream.StartAcquisition()
        self.remote_nodemap.FindNode("AcquisitionStart").Execute()
        self.remote_nodemap.FindNode("AcquisitionStart").WaitUntilDone()


    # =========================================================================
    # CLOSE
    # =========================================================================

    def close(self):
        """
        Properly shut down the camera.

        Call this when your program is finished with the camera:

            camera.close()
        """

        # If we've already closed it, there is nothing to do.
        if self._closed:
            return


        try:

            # =================================================================
            # 1. TELL THE CAMERA TO STOP ACQUIRING
            # =================================================================
            if self.remote_nodemap is not None:

                try:
                    self.remote_nodemap.FindNode(
                        "AcquisitionStop"
                    ).Execute()

                except Exception:
                    # If acquisition wasn't running, don't worry.
                    pass


            # =================================================================
            # 2. STOP THE DATA STREAM
            # =================================================================
            if self.data_stream is not None:

                try:

                    self.data_stream.StopAcquisition(
                        peak.AcquisitionStopMode_Default
                    )

                except Exception:
                    pass


                # =============================================================
                # 3. CLEAR THE REMAINING BUFFERS
                # =============================================================
                #
                # Discard any buffers still sitting in the acquisition queue.
                #
                try:

                    self.data_stream.Flush(
                        peak.DataStreamFlushMode_DiscardAll
                    )

                except Exception:
                    pass


                # =============================================================
                # 4. RELEASE THE BUFFERS
                # =============================================================
                #
                # We no longer need the memory that we allocated for
                # camera images.
                #
                try:

                    for buffer in self.data_stream.AnnouncedBuffers():

                        self.data_stream.RevokeBuffer(buffer)

                except Exception:
                    pass


            # =================================================================
            # 5. UNLOCK TRANSPORT PARAMETERS
            # =================================================================
            if self.remote_nodemap is not None:

                try:

                    self.remote_nodemap.FindNode(
                        "TLParamsLocked"
                    ).SetValue(0)

                except Exception:
                    pass


        finally:

            # Mark the camera as closed so that snap() cannot be called
            # accidentally afterwards.
            self._closed = True

            if self._lease is not None:
                self._lease.release()
                self._lease = None

            # Finally shut down the IDS peak library.
            peak.Library.Close()


    # =========================================================================
    # AUTOMATIC CLEANUP
    # =========================================================================

    def __del__(self):

        # Python calls this when the object is being destroyed.
        #
        # This is just an additional safety net in case the user forgot
        # to explicitly call camera.close().
        try:
            self.close()

        except Exception:
            pass


if sys.platform == "darwin":
    from macos_camera import IDS_Camera
