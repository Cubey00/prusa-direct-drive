"""S07 in the point executor: images.json carries each image's acquisition record (facts, no verdict), and
the capture hands the camera's timing to the touch."""
import json

from pathprogrammer import acquisition
from pathprogrammer.executor import run_program
from pathprogrammer.hardware import SimHardware
from tests.test_executor import T, prog


class CameraInfoSim(SimHardware):
    """SimHardware whose snap reports camera timing and whose touch builds acquisition records from
    what capture() returned, with a force that relaxes on the last image."""

    def last_capture_info(self):
        return {"start_after_request": True, "exposure_us": 15000.0, "camera": {"device_frame_id": 7}}

    def touch(self, point, settings, capture=None):
        res = super().touch(point, settings, None)
        if capture is not None and point.image_step > 0:
            for k in range(1, point.n_images() + 1):
                info = capture(k, k * point.image_step)
                f0 = 25.0 * k
                f1 = f0 - (30.0 if k == point.n_images() else 1.0)
                rec = acquisition.record(
                    source="point_executor", requested=10.0 * k, completed=10.0 * k + 0.2,
                    completed_event="frame_received",
                    force_before=acquisition.Sample(f0, 10.0 * k - 0.1),
                    force_after=acquisition.Sample(f1, 10.0 * k + 0.3), force_basis="sim",
                    start_after_request=info["start_after_request"],
                    camera={"exposure_us": info["exposure_us"], **info["camera"]})
                res.images.append({"increment": k, "target": k * point.image_step, "force_before_g": f0,
                                   "force_after_g": f1, "force_g": (f0 + f1) / 2, "z": 1.0, "t": 0.0,
                                   "acquisition": rec})
        return res


def test_images_json_carries_the_acquisition_record_without_a_verdict(tmp_path):
    p = prog(2)
    p.points[1].image_step = 25.0            # 100 g force point -> 4 images
    s = run_program(p, T, CameraInfoSim(time_scale=0), run_dir=tmp_path / "r")
    assert s.outcome == "completed"
    data = json.loads((tmp_path / "r" / "images.json").read_text())
    assert data["acquisition_schema"] == acquisition.SCHEMA_VERSION and "does not judge" in data["force_g"]
    idx = data["images"]
    assert all("label_valid" not in i and "valid" not in i["acquisition"] for i in idx)
    assert idx[-1]["acquisition"]["force"]["change_g"] == -30.0          # the relaxation is recorded
    assert idx[0]["acquisition"]["exposure"]["camera"] == {"device_frame_id": 7}
    assert idx[0]["acquisition"]["exposure"]["exposure_us"] == 15000.0
    assert idx[0]["force_g"] == 24.5                         # the old key is kept as it was


def test_images_without_a_record_stay_as_before(tmp_path):
    p = prog(2)
    p.points[1].image_step = 50.0
    run_program(p, T, SimHardware(time_scale=0), run_dir=tmp_path / "r")
    idx = json.loads((tmp_path / "r" / "images.json").read_text())["images"]
    assert idx and all("acquisition" not in i and "label_valid" not in i for i in idx)
