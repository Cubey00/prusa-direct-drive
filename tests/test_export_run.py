"""python -m pathprogrammer.export_run: one flat CSV, one row per photo / planned target, nothing dropped."""
import csv
import json

from pathprogrammer import export_run
from tests.test_validate_run import _sim_run


def _read(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f, delimiter=";"))


def test_executor_export_has_a_row_for_every_planned_target(tmp_path):
    folder = _sim_run(tmp_path)                       # 50 g point, image every 25 g: 2 targets
    log = json.loads((folder / "run_log.json").read_text())
    log["points"][0]["targets"][1].update(outcome="passed", image=False, reason="force already 60 g")
    (folder / "run_log.json").write_text(json.dumps(log))
    assert export_run.main([str(folder)]) == 0
    rows = _read(folder / export_run.FILE_NAME)
    assert [r["outcome"] for r in rows] == ["captured", "passed"]
    assert rows[0]["file"].endswith(".tiff") and rows[1]["file"] == "" and rows[1]["reason"] == "force already 60 g"
    assert rows[0]["origin"] == "simulated" and rows[0]["target"] == "25.0"


def test_not_a_run_folder(tmp_path):
    assert export_run.main([str(tmp_path)]) == 2
