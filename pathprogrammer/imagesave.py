"""Background writer for RGB TIFFs and raw FITS images. No Qt."""
import queue
import threading
from pathlib import Path
from tempfile import NamedTemporaryFile

import tifffile


def _write_raw_fits(path, pixels, metadata):
    from astropy.io import fits

    header = fits.Header()
    header["BAYERPAT"] = (metadata["cfa_layout"], "Color filter array at the sensor origin")
    header["ROWORDER"] = ("TOP-DOWN", "First data row is the first camera row")
    header["BITDEPTH"] = (metadata["bit_depth"], "Significant bits per sensor sample")
    header["BUNIT"] = ("ADU", "Unscaled digital sensor counts")
    header["PIXFMT"] = (metadata["native_pixel_format"], "Camera transport pixel format")
    header["EXPTIME"] = (metadata["exposure_us"] / 1_000_000, "Exposure time in seconds")
    header["CAMGAIN"] = (metadata["gain"], "Camera gain setting")
    gain_unit = metadata.get("gain_unit")
    if gain_unit and gain_unit.isascii() and gain_unit.isprintable():
        header["GAINUNIT"] = (gain_unit, "Gain unit reported by the camera")
    header["DETSER"] = (metadata["camera_serial"], "Camera serial number")
    header["DATE-HST"] = (metadata["timestamp"].removesuffix("+00:00"), "UTC timestamp recorded by host")
    if "device_frame_id" in metadata:
        header["FRAMEID"] = (metadata["device_frame_id"], "Camera frame ID")

    with NamedTemporaryFile(dir=path.parent, suffix=".tmp", delete=False) as file:
        temp = Path(file.name)
    try:
        # Astropy stores uint16 as standard signed FITS integers with BZERO=32768.
        fits.writeto(temp, pixels, header, overwrite=True, checksum=True)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


class ImageSaver:
    def __init__(self, on_saved=None):
        self._q = queue.Queue()
        self._on_saved = on_saved
        self.errors = []
        self._thread = threading.Thread(target=self._work, daemon=True)
        self._thread.start()

    def put(self, array, path, *, raw_metadata=None):
        self._q.put((array, Path(path), raw_metadata))

    def _work(self):
        while True:
            item = self._q.get()
            if item is None:
                self._q.task_done()
                return
            arr, path, raw_metadata = item
            error = None
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                if raw_metadata is None:
                    tifffile.imwrite(path, arr)
                else:
                    _write_raw_fits(path, arr, raw_metadata)
            except Exception as e:
                error = f"{path.name}: {e}"
                self.errors.append(error)
            if self._on_saved is not None:
                try:
                    self._on_saved(path, error)
                except Exception:              # a broken callback must not stop the saver
                    pass
            self._q.task_done()                 # after the callback, so wait() sees its result

    def wait(self):
        """Waits until everything queued so far is written (or has failed); the saver stays open."""
        self._q.join()

    def close(self):
        """Waits until everything queued is on disk."""
        self._q.put(None)
        self._thread.join()
