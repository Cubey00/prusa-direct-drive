"""Ordered execution of a program. run_program is plain Python; ExecutorWorker wraps it for a QThread."""
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import acquisition, config, heightmap, run_folder
from . import program as prog_mod
from .imagesave import ImageSaver


@dataclass
class RunSummary:
    outcome: str = "error"          # completed | aborted | failed | error
    done: int = 0
    total: int = 0
    message: str = ""
    log_path: str = ""              # the run folder
    results: list = field(default_factory=list)
    images_valid: int = 0
    images_invalid: int = 0         # captures whose file was not written (marked invalid in images.json)
    targets_missed: int = 0         # planned image targets not captured at the target (touch.TARGET_OUTCOMES)

    @property
    def status(self):
        """complete | partial | aborted | failed (see run_status.py): an image that was not saved fails
        the run; a planned image target that was passed or lay beyond the travel makes it partial."""
        if self.outcome == "aborted":
            return "aborted"
        if self.outcome != "completed" or self.images_invalid:
            return "failed"
        if self.targets_missed:
            return "partial"
        return "complete"


def _now():
    return datetime.now().isoformat(timespec="milliseconds")


class _JsonFile:
    """JSON document rewritten atomically after every change, so a crash still leaves the data on disk."""

    def __init__(self, path, data):
        self.path, self.data = path, data
        self.flush()

    def flush(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        tmp.replace(self.path)


# where the data come from (review 2026-12-14: a simulated run could not be told from a real one)
SOURCE_NOTE = {"printer": "the printer, load cell and camera", "simulated":
               "SIMULATION (SimHardware): synthetic images and made-up forces, no printer, load cell or camera"}


def _source(hw):
    return getattr(hw, "source", None) or "unknown"


class RunLog(_JsonFile):
    def __init__(self, program, run_dir, run_name="", source="unknown"):
        super().__init__(Path(run_dir) / "run_log.json",
                         {"run_id": Path(run_dir).name, "run_name": run_name, "started": _now(),
                          "acquisition_source": source, "acquisition_source_note": SOURCE_NOTE.get(source),
                          "program": prog_mod.to_dict(program),
                          "points": [], "outcome": None})

    def add(self, record):
        self.data["points"].append(record)
        self.flush()

    def finish(self, summary):
        self.data.update(outcome=summary.outcome, message=summary.message, finished=_now(),
                         status=summary.status, targets_missed=summary.targets_missed, images_valid=summary.images_valid,
                         images_invalid=summary.images_invalid)
        self.flush()


class ImageIndex(_JsonFile):
    """images.json: every image with the measured force and the gantry XY in PRINT (face) coordinates."""

    def __init__(self, run_dir, run_name="", source="unknown", exposure_us=None, camera=None):
        super().__init__(Path(run_dir) / "images.json", {
            "run_id": Path(run_dir).name, "run_name": run_name, "started": _now(),
            "acquisition_source": source, "acquisition_source_note": SOURCE_NOTE.get(source),
            "exposure_us": exposure_us if exposure_us is not None else config.CAMERA_EXPOSURE_US,
            "exposure_note": "the exposure requested for this run; camera = requested vs read back",
            "camera": camera,
            "coordinates": "x, y = gantry position in print (face) coordinates, mm: origin back-left "
                           "corner of the touched face, x right, y toward the front. machine = printer X, Y.",
            "naming": "images/point_<point>_<increment>.tiff; increment k = k-th image target of the point",
            "force_g": "mean of force_before_g and force_after_g (|force|, g); the facts behind it are in "
                       "acquisition (pathprogrammer/acquisition.py). The software does not judge labels.",
            "acquisition_schema": acquisition.SCHEMA_VERSION,
            "images": []})

    def add(self, records):
        self.data["images"].extend(records)
        self.flush()

    def finish(self, summary):
        self.data.update(status=summary.status, targets_missed=summary.targets_missed, images_valid=summary.images_valid,
                         images_invalid=summary.images_invalid, finished=_now())
        self.flush()


def _image_problem(path, error):
    """Why the image at `path` is not usable (None when it is): the saver's error, or no/empty file."""
    if error:
        return f"not saved: {error}"
    try:
        size = path.stat().st_size
    except OSError:
        return "not saved: the file is missing"
    return None if size > 0 else "not saved: the file is empty"


def image_name(point_no, k, n):
    return f"point_{point_no:02d}_{k:0{max(2, len(str(n)))}d}.tiff"


def run_program(program, transform, hw, on_event=lambda *a: None, should_abort=lambda: False,
                run_dir=None, mesh=None, run_name="", reserved=False, identity=None):
    """on_event(kind, *args): ("status", msg), ("point_started", i), ("point_finished", i, result).
    Any touch status other than "ok" ends the run. Everything goes into the run folder: run_log.json,
    images.json, images/*.tiff and (with a mesh) heightmap.csv/.png.

    The run folder is always this run's own (run_folder.py): reserved=True means the caller already
    reserved `run_dir` with run_folder.reserve (it must exist and is never created here); otherwise
    `run_dir` (default <runs folder>/run_<date_time>) is the wanted name and a new folder is
    reserved now (name, name_2, ... when taken). summary.log_path is the folder actually used; its
    name is `run_id` in run_log.json and images.json."""
    pts = program.points
    summary = RunSummary(total=len(pts))
    if run_dir is None:
        run_dir = config.RUNS_DIR / f"run_{datetime.now():%Y%m%d_%H%M%S}"
    run_dir = Path(run_dir)
    summary.log_path = str(run_dir)
    try:                            # no run log, no run: nothing moves before these are on disk
        run_dir = run_folder.require(run_dir) if reserved else run_folder.reserve(run_dir.parent, run_dir.name)
        summary.log_path = str(run_dir)
        (run_dir / "images").mkdir(exist_ok=False)
        log = RunLog(program, run_dir, run_name, _source(hw))
        if identity is not None:        # the Measure box's material / specimen / sensor / polymer text
            from . import run_manifest
            log.data["sensor"] = run_manifest.identity(identity)
            log.flush()
        index = ImageIndex(run_dir, run_name, _source(hw), getattr(hw, "exposure_us", None))
    except (OSError, ValueError) as e:
        summary.outcome, summary.message = "error", f"Cannot write the run log in {run_dir}: {e}"
        on_event("status", summary.message)
        return summary
    save_errors = {}                # image file name -> the saver's error

    def on_saved(path, error):
        if error:
            save_errors[Path(path).name] = error

    saver = ImageSaver(on_saved)
    (x0, x1), (y0, y1) = config.MACHINE_XY_BOUNDS
    try:
        if mesh is not None:
            on_event("status", "Computing heightmap...")
            try:
                xs, ys, H = heightmap.compute(mesh)
                heightmap.save_csv(run_dir / "heightmap.csv", xs, ys, H)
                heightmap.save_png(run_dir / "heightmap.png", xs, ys, H, [(p.x, p.y) for p in pts])
                log.data["heightmap"] = {"csv": "heightmap.csv", "png": "heightmap.png",
                                         "cell_mm": float(xs[1] - xs[0]) if len(xs) > 1 else None}
            except Exception as e:
                log.data["heightmap"] = {"error": str(e)}
                on_event("status", f"Heightmap failed: {e}")
            log.flush()
        on_event("status", "Connecting...")
        hw.open()
        camera = getattr(hw, "camera_settings", None)
        if camera is not None:          # what the camera was asked for and what it reports
            index.data["camera"] = camera
            log.data["camera"] = camera
            index.flush()
            log.flush()
        travel_z = hw.position()[2]
        on_event("status", f"Travel height Z{travel_z:.2f}")
        for i, p in enumerate(pts):
            if should_abort():
                summary.outcome, summary.message = "aborted", "Stopped by user"
                break
            X, Y = transform.face_to_machine(p.x, p.y)
            if not (x0 <= X <= x1 and y0 <= Y <= y1):
                summary.outcome, summary.message = "failed", f"Point {i + 1} maps outside the machine area"
                break
            on_event("point_started", i)
            on_event("status", f"Point {i + 1}/{len(pts)}: moving to X{X:.2f} Y{Y:.2f}")
            t_start = _now()
            hw.move_xy(X, Y, program.settings.travel_speed)
            if should_abort():
                summary.outcome, summary.message = "aborted", "Stopped by user"
                break
            # where the head really is, in print coordinates (not the commanded point)
            pos = hw.position()
            fx, fy = transform.machine_to_face(pos[0], pos[1])
            files = {}
            n_img = p.n_images()

            def capture(k, target, i=i, files=files, n_img=n_img):
                name = image_name(i + 1, k, n_img)
                saver.put(hw.snap(), run_dir / "images" / name)
                files[k] = name
                info = getattr(hw, "last_capture_info", None)      # S07: for the acquisition record
                return info() if info is not None else None

            on_event("status", f"Point {i + 1}/{len(pts)}: touching ({p.describe()}, {p.speed:g} mm/s)")
            try:
                res = hw.touch(p, program.settings, capture if n_img else None)
            except Exception as e:
                # review 2026-12-14: a camera exception on the 2nd snap left the 1st TIFF on disk but in no
                # record. Index what was captured (forces unknown: the touch did not return them), then fail.
                saver.wait()
                orphans = [{"file": f"images/{name}", "point": i + 1, "increment": k, "mode": p.mode.value,
                            "target": round(k * p.image_step, 6),
                            "unit": p.mode.unit, "force_g": None, "x": round(fx, 3), "y": round(fy, 3),
                            "machine": [round(pos[0], 3), round(pos[1], 3)],
                            "incomplete": f"the touch ended with an error after this capture: {e}"}
                           for k, name in sorted(files.items())]
                for r in orphans:
                    problem = _image_problem(run_dir / r["file"], save_errors.get(Path(r["file"]).name))
                    r.update(valid=problem is None, invalid_reason=problem)
                if orphans:
                    index.add(orphans)
                    summary.images_valid += sum(r["valid"] for r in orphans)
                    summary.images_invalid += sum(not r["valid"] for r in orphans)
                log.add({"index": i + 1, "face": [p.x, p.y], "machine": [X, Y], "measured_face": [fx, fy],
                         "mode": p.mode.value, "value": p.value, "speed": p.speed, "image_step": p.image_step,
                         "started": t_start, "finished": _now(), "status": "error", "message": str(e),
                         "images": [r["file"] for r in orphans]})
                raise
            saver.wait()            # every image of this point on disk (or failed) before it is published
            records = [{"file": f"images/{files[im['increment']]}", "point": i + 1,
                        "increment": im["increment"], "mode": p.mode.value, "target": im["target"],
                        "unit": p.mode.unit, "force_g": im["force_g"],
                        "force_before_g": im["force_before_g"], "force_after_g": im["force_after_g"],
                        "x": round(fx, 3), "y": round(fy, 3),
                        "machine": [round(pos[0], 3), round(pos[1], 3)],
                        "z_machine": im["z"], "time": im["t"],
                        **({"acquisition": im["acquisition"]} if "acquisition" in im else {})}
                       for im in res.images if im["increment"] in files]
            for r in records:       # a failed save is an invalid entry, never a valid record
                problem = _image_problem(run_dir / r["file"], save_errors.get(Path(r["file"]).name))
                r.update(valid=problem is None, invalid_reason=problem)
            bad = [r for r in records if not r["valid"]]
            summary.images_valid += len(records) - len(bad)
            summary.images_invalid += len(bad)
            if records:
                index.add(records)
            result = res.to_dict()
            result["images"] = [r["file"] for r in records]
            if res.targets is not None:
                result["targets_planned"] = p.n_images()
                summary.targets_missed += sum(1 for t in res.targets if t["outcome"] != "captured")
            if bad:
                result["invalid_images"] = [r["file"] for r in bad]
            log.add({"index": i + 1, "face": [p.x, p.y], "machine": [X, Y], "measured_face": [fx, fy],
                     "mode": p.mode.value, "value": p.value, "speed": p.speed, "image_step": p.image_step,
                     "started": t_start, "finished": _now(), **result})
            summary.results.append(res)
            on_event("point_finished", i, res)
            if bad:                 # stop: a full disk or a broken folder will not get better
                summary.outcome = "failed"
                summary.message = (f"Point {i + 1}: {len(bad)} image(s) not saved "
                                   f"({'; '.join(r['invalid_reason'] for r in bad)})")
                break
            if res.status != "ok":
                summary.outcome = "aborted" if res.status == "aborted" else "failed"
                summary.message = f"Point {i + 1}: {res.status}" + (f" ({res.message})" if res.message else "")
                break
            summary.done += 1
        else:
            summary.outcome, summary.message = "completed", f"All {len(pts)} points done"
    except Exception as e:
        summary.outcome = "aborted" if should_abort() else "error"
        summary.message = str(e)
    finally:
        try:
            hw.close()
        except Exception as e:
            summary.message += f" (close failed: {e})"
        saver.close()
        late = [e for e in saver.errors if e.split(":", 1)[0] not in
                {Path(r["file"]).name for r in index.data["images"]}]
        if late:            # failed saves of images that never got a record (e.g. the run ended mid-touch)
            summary.message += f" (image save errors: {'; '.join(late)})"
        if summary.images_invalid and summary.outcome == "completed":
            summary.outcome = "failed"
        for doc in (index, log):
            try:
                doc.finish(summary)
            except (OSError, ValueError) as e:
                if summary.outcome == "completed":
                    summary.outcome = "failed"
                summary.message += f" ({doc.path.name} could NOT be written: {e})"
    on_event("status", summary.message)
    return summary


try:
    from PySide6.QtCore import QObject, Signal, Slot

    class ExecutorWorker(QObject):
        pointStarted = Signal(int)
        pointFinished = Signal(int, object)
        status = Signal(str)
        finished = Signal(object)

        def __init__(self, program, transform, hw, run_dir, mesh=None, run_name="", reserved=False, identity=None):
            super().__init__()
            self.program, self.transform, self.hw = program, transform, hw
            self.identity = identity
            self.run_dir, self.mesh, self.run_name = Path(run_dir), mesh, run_name
            self.reserved = reserved          # run_dir already reserved by the caller (run_folder.reserve)
            self._abort = False

        @Slot()
        def run(self):
            def on_event(kind, *args):
                {"status": self.status, "point_started": self.pointStarted,
                 "point_finished": self.pointFinished}[kind].emit(*args)
            summary = run_program(self.program, self.transform, self.hw, on_event, lambda: self._abort,
                                  run_dir=self.run_dir, mesh=self.mesh, run_name=self.run_name,
                                  reserved=self.reserved, identity=self.identity)
            self.finished.emit(summary)

        def abort(self):
            """Called from the UI thread."""
            self._abort = True
            self.hw.stop()
except ImportError:          # executor logic stays usable without Qt
    pass
