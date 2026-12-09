from dataclasses import replace
import math
import tomllib
from pathlib import Path

import pytest

from focusfield.config import Recipe, load_recipe, simulation_fixture
from machine_settings import DEFAULT_PATH, SETTINGS, SettingsError, parse


def test_recipe_and_z_wd_sign():
    recipe, fixture = load_recipe(), simulation_fixture()
    assert len(recipe.distances()) == 21
    assert recipe.distances()[0] == 19.5 and recipe.distances()[-1] == 20.5
    assert fixture.z_for_wd(20.05) == pytest.approx(100.05)
    assert fixture.wd_for_z(100.05) == pytest.approx(20.05)
    recipe.validate_fixture(fixture, SETTINGS.printer.z_max, simulation=True)
    recipe = replace(recipe, reverse_alternate=True)
    assert recipe.schedule(fixture)[21][1] == 20.5
    assert recipe.schedule(fixture)[-1][1] == 19.5


@pytest.mark.parametrize("kw", [dict(step_mm=0), dict(step_mm=0.03), dict(step_mm=math.nan),
    dict(wd_end_mm=math.inf), dict(wd_start_mm=21), dict(frames_per_position=True),
    dict(repetitions=0), dict(discard_frames=0), dict(settle_s=-1), dict(exposure_us=0),
    dict(fixed_frequency_cpp=0.3), dict(pixel_format="BayerRG12g24IDS")])
def test_invalid_recipes(kw):
    with pytest.raises(ValueError):
        replace(Recipe(), **kw)


def test_unmeasured_bounds_and_clearance_are_rejected():
    with pytest.raises(ValueError, match="disabled or unmeasured"):
        Recipe().validate_fixture(replace(SETTINGS.focusfield, enabled=False, measured=False), SETTINGS.printer.z_max)
    fixture = replace(simulation_fixture(), safe_z_min_mm=100)
    with pytest.raises(ValueError, match="bounds"):
        Recipe().validate_fixture(fixture, SETTINGS.printer.z_max, simulation=True)
    with pytest.raises(ValueError, match="below the minimum 19.5 mm"):
        Recipe().validate_fixture(replace(simulation_fixture(), minimum_wd_mm=19.5), 273, simulation=True)


def test_closest_safe_z_and_minimum_wd_are_separate_limits():
    """Setting the mechanical closest safe Z below the minimum-WD point is fine: motion
    starts at whichever limit is higher (the user set 33 mm and was told to raise it)."""
    data = tomllib.loads(DEFAULT_PATH.read_text())
    data["focusfield"].update(safe_z_min_mm=33.0, safe_z_max_mm=60.0, reference_z_mm=50.0,
                              reference_wd_mm=20.0, minimum_wd_mm=5.0, wd_uncertainty_mm=0.05)
    fixture = parse(data).focusfield          # WD at Z 33 is 3 mm: accepted
    assert fixture.wd_for_z(33) == pytest.approx(3)
    assert fixture.usable_z() == (35.05, 60.0)     # 5 mm + 0.05 mm uncertainty
    data["focusfield"].update(safe_z_min_mm=40.0)
    assert parse(data).focusfield.usable_z() == (40.0, 60.0)    # the mechanical limit wins
    data["focusfield"].update(safe_z_min_mm=30.0, safe_z_max_mm=34.0, reference_z_mm=32.0, reference_wd_mm=3.0)
    with pytest.raises(SettingsError, match="no Z in the safe range keeps the minimum clearance"):
        parse(data)


def test_optional_profile_backwards_compatibility_and_invalid_settings():
    data = tomllib.loads(DEFAULT_PATH.read_text())
    del data["focusfield"]
    assert not parse(data).focusfield.enabled
    data = tomllib.loads(DEFAULT_PATH.read_text())
    data["focusfield"].update(enabled=True, measured=False, camera_serial="", firmware_id="")  # whatever the real file has
    with pytest.raises(SettingsError, match=r"enabled = true still needs: measured = true; camera_serial \(empty\); firmware_id \(empty\)"):
        parse(data)
    data["focusfield"]["enabled"] = False
    data["focusfield"]["reference_wd_mm"] = math.nan
    with pytest.raises(SettingsError, match="finite"):
        parse(data)


def test_nominal_outside_focus_sweep_needs_explicit_separate_measurement_flag():
    with pytest.raises(ValueError, match='Nominal WD'):
        Recipe(wd_start_mm=20.2, wd_end_mm=20.4)
    recipe = Recipe(wd_start_mm=20.2, wd_end_mm=20.4, separate_nominal_plane_required=True)
    assert recipe.nominal_wd_mm == 20
    assert Recipe(**recipe.to_dict()) == recipe
    assert 20 not in recipe.distances()


def test_motion_and_camera_prerequisites_are_separate(verified_optical_fixture):
    f = replace(verified_optical_fixture, camera_pipeline_verified=False, frame_timing_verified=False)
    Recipe().validate_fixture(f, 273, dry_run=True)
    with pytest.raises(ValueError, match='camera_pipeline_verified = true'):
        Recipe().validate_fixture(f, 273)


def test_wd_reference_kept_in_the_project_travels_with_git(tmp_path):
    """A record inside the project is saved as a relative path, so every laptop with the repo finds
    it; the team's own record in calibration_records/ matches the settings."""
    import machine_settings
    from focusfield.calibration import validate_reference
    inside = machine_settings.RECORDS_DIR / "wd_reference_x.json"
    assert machine_settings.settings_path_text(inside) == "calibration_records/wd_reference_x.json"
    assert machine_settings.project_path("calibration_records/wd_reference_x.json") == inside
    outside = tmp_path / "wd.json"
    assert machine_settings.settings_path_text(outside) == str(outside.resolve())
    assert machine_settings.project_path(str(outside)) == outside
    fixture = machine_settings.load().focusfield
    if fixture.wd_reference_record and not Path(fixture.wd_reference_record).is_absolute():
        assert validate_reference(fixture)["calibration_id"] == fixture.calibration_id


def test_the_standard_lens_record_loads_and_fits_the_configured_camera():
    """[focusfield] lens_calibration_record (2026-12-09: calibration_records/lens_2026-12-09.json)
    is a lens.json kept with the code, loaded by default for the configured camera."""
    import machine_settings
    from focusfield.lens import LensCalibration
    fixture = machine_settings.load().focusfield
    if not fixture.lens_calibration_record:
        pytest.skip("no standard lens configured")
    lens = LensCalibration.load(machine_settings.project_path(fixture.lens_calibration_record))
    assert lens.camera_serial == fixture.camera_serial and lens.model == "fisheye"
    assert max(lens.validation_rms_px) <= 3 and lens.image_size_px == (4056, 3040)
