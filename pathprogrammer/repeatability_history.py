"""Which Camera XY test to do next, from the runs already recorded (pure, read only)."""
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path

# Easy and quick first; every test builds on what the ones before it showed.
ORDER = ("pilot", "baseline", "homing", "backlash", "speeds", "protocol")


@dataclass(frozen=True)
class Record:
    test: str               # one of ORDER
    complete: bool          # the run finished and every planned reading is usable
    when: datetime
    readings: str           # "7/10", "" when not recorded


@dataclass(frozen=True)
class Suggestion:
    test: str | None        # None: everything is done
    done: dict              # test -> when it was last completed
    failed: Record | None   # the latest attempt at `test`, when it did not complete


def read_record(folder, *, simulated, profile):
    """The run in `folder`, or None when it is another kind of run, another setup or unreadable."""
    try:
        path = Path(folder) / "session.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        plan = manifest["plan"]
        # A simulation says nothing about the printer; another profile is another camera mount.
        if bool(plan["simulate"]) != simulated or (plan.get("profile") or "") != profile:
            return None
        test = plan["mode"]
        if test == "baseline" and plan.get("trial_speeds"):
            test = "speeds"
        if test not in ORDER:
            return None
        quality = manifest.get("measurement_quality") or {}
        complete = manifest.get("state") == "complete" and quality.get("status") == "complete"
        readings = f"{quality['valid']}/{quality['expected']}" if "expected" in quality else ""
        return Record(test, complete, datetime.fromtimestamp(path.stat().st_mtime), readings)
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return None


def read_history(folder, *, simulated=False, profile=""):
    """Every recorded run of this setup under `folder` (runs/repeatability/camera_xy), oldest first."""
    try:
        folders = [path for path in Path(folder).iterdir() if path.is_dir()]
    except OSError:
        return []
    records = (read_record(path, simulated=simulated, profile=profile) for path in folders)
    return sorted((record for record in records if record is not None), key=lambda record: record.when)


def suggest(records):
    """The first test in ORDER that has no complete run yet."""
    done = {record.test: record.when for record in records if record.complete}
    if "protocol" in done:                      # its phases A and B are these two tests
        done.setdefault("baseline", done["protocol"])
        done.setdefault("homing", done["protocol"])
    # Any complete test shows what the Pilot is for: the camera sees every target.
    passed = set(done) | ({"pilot"} if done else set())
    test = next((name for name in ORDER if name not in passed), None)
    attempts = [record for record in records if record.test == test]
    return Suggestion(test, done, attempts[-1] if attempts else None)
