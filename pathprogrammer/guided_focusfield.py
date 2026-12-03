"""The settings that scope a guided Focus-Field motion check."""
from dataclasses import dataclass


def reference_identity(fixture):
    return (
        fixture.fixture_id, fixture.calibration_id, fixture.camera_serial,
        fixture.wd_reference_record, fixture.reference_z_mm,
        fixture.reference_wd_mm, fixture.wd_uncertainty_mm,
    )


def motion_identity(fixture):
    return (
        reference_identity(fixture), fixture.firmware_id, fixture.enabled, fixture.measured,
        fixture.motion_safety_verified, fixture.safe_z_min_mm, fixture.safe_z_max_mm,
        fixture.minimum_wd_mm, fixture.z_speed_mm_s, fixture.position_tolerance_mm,
    )


def scan_z_bounds(recipe, fixture):
    return fixture.z_for_wd(recipe.wd_start_mm), fixture.z_for_wd(recipe.wd_end_mm)


@dataclass(frozen=True)
class DryRun:
    setup: tuple
    low_z: float
    high_z: float

    def covers(self, setup, low_z, high_z):
        return (self.setup == setup
                and self.low_z - 1e-8 <= low_z <= high_z <= self.high_z + 1e-8)
