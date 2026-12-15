import csv
from dataclasses import replace
import json
from pathlib import Path

import numpy as np
import pytest

from focusfield.chart import load_chart
from focusfield.config import Recipe, simulation_fixture
from focusfield.controller import ScanController
from focusfield.hardware import SimCamera, SimStage
from focusfield.reports import analyze_run, validate_run
from machine_settings import SETTINGS


@pytest.fixture(scope="module")
def optical_run(tmp_path_factory):
    recipe = Recipe(step_mm=0.1, repetitions=1, frames_per_position=1, settle_s=0)
    fixture = simulation_fixture()
    stage = SimStage(fixture)
    camera = SimCamera(stage, recipe, load_chart(recipe.chart_path))
    controller = ScanController(recipe, SETTINGS, fixture, stage, camera, tmp_path_factory.mktemp("optical"))
    result = controller.run()
    assert result.state == "COMPLETED", result.message
    return Path(result.path), recipe


def test_known_simulated_focus_surface_and_reports(optical_run):
    path, recipe = optical_run
    summary = json.loads((path / "analysis.json").read_text())
    assert summary["valid_frames"] == 11
    assert summary["valid_focus_fits"] >= 115
    assert summary["measurement_validated"] is False
    assert summary['requested_nominal_wd_mm'] == 20
    assert summary['nominal_plane_measured'] and not summary['separate_nominal_plane_required']
    fits = list(csv.DictReader((path / "focus_results.csv").open()))
    errors = []
    for fit in fits:
        if fit["valid"] != "True":
            continue
        nx = (float(fit["x_mm"]) - 50)/30
        ny = (float(fit["y_mm"]) - 40)/22.5
        expected = 20 + 0.15*(nx*nx+ny*ny) + 0.06*nx - 0.04*ny
        errors.append(abs(float(fit["best_wd_mm"]) - expected))
    assert np.percentile(errors, 95) < 0.035
    for name in ("frames.csv", "sfr_results.csv", "focus_results.csv", "chart_detection.csv",
                 "focus_distance_map.png", "mtf_20mm_map.png", "best_mtf_map.png",
                 "apparent_tilt_residual_map.png", "through_focus_curves.png", "report.html"):
        assert (path / name).stat().st_size > 100
    report = (path / "report.html").read_text()
    assert "SIMULATED" in report and "not intrinsic Petzval curvature" in report


def test_manifest_validation_rejects_missing_count_changed_wd_and_duplicate_ids(optical_run):
    path, recipe = optical_run
    for kind in ("count", "wd", "ids", "path", "hash", "timestamp", "native_format"):
        manifest = json.loads((path / "manifest.json").read_text())
        if kind == "count":
            manifest["frames"].pop()
        elif kind == "wd":
            manifest["frames"][0]["nominal_working_distance_mm"] += 0.1
        elif kind == "ids":
            manifest["frames"][1]["image_id"] = manifest["frames"][0]["image_id"]
        elif kind == "path":
            manifest["frames"][0]["image"] = "../../anything.tiff"
        elif kind == "hash":
            manifest["frames"][0]["sha256"] = "wrong"
        elif kind == "native_format":
            manifest["frames"][1]["native_pixel_format"] = "BayerRG12g24IDS"
        else:
            manifest["frames"][1]["host_monotonic_ns"] = manifest["frames"][0]["host_monotonic_ns"] - 1
        with pytest.raises(ValueError):
            validate_run(path, manifest, recipe)


def test_partial_run_requires_explicit_offline_option(optical_run):
    path, recipe = optical_run
    manifest = json.loads((path / "manifest.json").read_text())
    manifest["frames"].pop()
    manifest["state"] = "ABORTED"
    with pytest.raises(ValueError, match="Incomplete"):
        validate_run(path, manifest, recipe)
    validate_run(path, manifest, recipe, allow_partial=True)


def test_offline_reanalysis_has_no_hardware_dependency(optical_run, monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "gantry_controls", None)
    monkeypatch.setitem(sys.modules, "ids_camera", None)
    summary = analyze_run(optical_run[0])
    assert summary["valid_focus_fits"] >= 115


def test_completed_acquisition_with_zero_usable_fits_is_not_a_valid_measurement(optical_run, monkeypatch):
    path, _ = optical_run
    monkeypatch.setattr('focusfield.reports.fit_peak', lambda *args, **kw: dict(valid=False, reason='peak_not_bracketed'))
    summary = analyze_run(path)
    assert summary['acquisition_complete'] and summary['analysis_complete']
    assert not summary['qa_passed'] and not summary['measurement_valid']
    assert summary['valid_focus_fits'] == 0
    assert any('center' in r for r in summary['qa_rejection_reasons'])
    assert any('peripheral' in r for r in summary['qa_rejection_reasons'])
    manifest = json.loads((path / 'manifest.json').read_text())
    assert not manifest['measurement_valid'] and manifest['analysis_complete']
    assert (path / 'images/frame_000001.tiff').is_file()
    assert 'Measurement valid: False' in (path / 'report.html').read_text()


@pytest.mark.parametrize('mode', ['outside_sweep', 'between_samples'])
def test_unsampled_nominal_plane_is_explicitly_missing_not_interpolated(optical_run, tmp_path, mode):
    import shutil
    source, recipe = optical_run
    path = tmp_path / mode
    shutil.copytree(source, path)
    manifest = json.loads((path / 'manifest.json').read_text())
    if mode == 'outside_sweep':
        # Relabel the same synthetic sensor data with a consistent WD offset.
        # Focus fits remain usable, but no frame was acquired at requested 20 mm.
        recipe = replace(recipe, wd_start_mm=20.5, wd_end_mm=21.5,
                         nominal_wd_mm=20, separate_nominal_plane_required=True)
        manifest['wd_calibration']['reference_wd_mm'] += 1
        for frame in manifest['frames']:
            frame['nominal_working_distance_mm'] += 1
    else:
        recipe = replace(recipe, nominal_wd_mm=20.05)
    (path / 'config.json').write_text(json.dumps(recipe.to_dict()))
    (path / 'manifest.json').write_text(json.dumps(manifest))
    summary = analyze_run(path)
    assert summary['valid_focus_fits'] >= 115
    assert summary['requested_nominal_wd_mm'] == recipe.nominal_wd_mm
    assert not summary['nominal_plane_measured'] and summary['separate_nominal_plane_required']
    assert not summary['measurement_valid']
    assert any('Separate measurement at requested' in r for r in summary['qa_rejection_reasons'])
    rows = list(csv.DictReader((path / 'focus_results.csv').open()))
    assert all(not row['nominal_fixed_mtf'] and not row['nominal_mtf50_cpp'] for row in rows)
    assert 'Separate nominal-plane measurement required: True' in (path / 'report.html').read_text()


def _embedded(path):
    """The page's data exactly as its script reads it."""
    import re
    text = (path / 'report.html').read_text(encoding='utf-8')
    assert '{{' not in text
    return text, json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>', text, re.S)[1])


@pytest.fixture
def two_sweeps(optical_run, tmp_path):
    """The simulated run with its sweep repeated, so the report has two sweeps to compare."""
    import shutil
    source, recipe = optical_run
    path = tmp_path / 'two'
    shutil.copytree(source, path)
    recipe = replace(recipe, repetitions=2)
    manifest = json.loads((path / 'manifest.json').read_text())
    for frame in list(manifest['frames']):
        again = dict(frame, image_id=frame['image_id'] + 100, repetition=1, image=frame['image'].replace('frame_', 'again_'),
                     host_monotonic_ns=frame['host_monotonic_ns'] + 10**15)
        if frame.get('capture_sequence') is not None:
            again['capture_sequence'] += 10**6
        if frame.get('device_frame_id') is not None:
            again['device_frame_id'] += 10**6
        shutil.copyfile(path / frame['image'], path / again['image'])
        manifest['frames'].append(again)
    manifest['expected_frames'] *= 2
    (path / 'config.json').write_text(json.dumps(recipe.to_dict()))
    (path / 'manifest.json').write_text(json.dumps(manifest))
    return path, recipe


def test_the_page_shows_the_numbers_of_the_csv_and_json_and_never_recommends(two_sweeps):
    path, recipe = two_sweeps
    summary = analyze_run(path)
    assert summary == json.loads((path / 'analysis.json').read_text())
    text, data = _embedded(path)
    assert not any(word in text for word in ('http://', 'https://')) or text.count('http') == text.count('http://www.w3.org/2000/svg')
    rows = [r for r in csv.DictReader((path / 'sfr_results.csv').open()) if r['valid'] == 'True']
    k, region = 4, next(r for r in data['regions'] if r['role'] == 'center')
    own = [float(r['fixed_mtf']) for r in rows if r['region'] == region['id'] and r['edge'] == 'top'
           and r['repetition'] == '1' and abs(float(r['commanded_wd_mm']) - data['positions'][k]) < 1e-6]
    assert region['edges']['top']['mtf'][1][k] == pytest.approx(np.mean(own))
    section, distribution = summary['focus_objectives'], summary['field_distribution']
    assert section['schema_version'] == 1 and distribution['schema_version'] == 1
    assert data['modes']['raw']['objectives']['curves'][0]['roi_mean'] == section['curves'][0]['roi_mean']
    for s, sweep in enumerate(distribution['sweeps']):
        for shown, saved in zip(data['modes']['raw']['field']['sweeps'][s]['mtf50'], sweep['mtf50_cpp']):
            assert [v is None for v in shown] == [v is None for v in saved]
            assert [v for v in shown if v is not None] == pytest.approx([v for v in saved if v is not None], rel=1e-5)
    # Identical sweeps of a known focus surface: the candidate is found, the recommendation stays off.
    for entry in section['objectives'].values():
        assert entry['available'] and entry['decision']['recommended_wd_mm'] is None
        assert abs(entry['candidate']['sampled_max_wd_mm'] - 20) <= 0.1 + 1e-9
    assert distribution['between_sweeps'][0]['correlation'] == pytest.approx([1]*len(data['positions']))
    # No lens profile in the simulation: no pose, so nothing is compensated and the page says why.
    assert not summary['alignment']['available'] and not data['modes']['geometric']['available']
    assert 'no lens profile' in text and not (path / 'compensated_results.csv').exists()
    assert len(list(csv.DictReader((path / 'alignment.csv').open()))) == summary['total_frames']
    assert 'Recommended working distance' not in text
    assert 'SIMULATED' in text


def test_report_hides_unsupported_residuals_per_direction_and_keeps_raw_csv(optical_run, monkeypatch):
    from focusfield.alignment import focal_tilt
    path, _ = optical_run

    def horizontal_only(fits, *args):
        return focal_tilt([f for f in fits if f["edge"] in ("top", "bottom")], *args)

    monkeypatch.setattr("focusfield.reports.focal_tilt", horizontal_only)
    analyze_run(path)
    _, data = _embedded(path)
    directions = data["modes"]["focal"]["directions"]
    assert directions["horizontal"]["available"] and not directions["vertical"]["available"]
    assert any(r["maps"]["horizontal"]["tilt_um"][0] is not None for r in data["regions"])
    assert all(r["maps"]["vertical"]["tilt_um"][0] is None for r in data["regions"])
    assert all(r["edges"][edge]["fits"][0]["tilt_residual_mm"] is None
               for r in data["regions"] for edge in ("left", "right"))
    with (path / "focus_results.csv").open() as raw:
        assert any(f["apparent_plane_residual_mm"] for f in csv.DictReader(raw) if f["orientation"] == "vertical")


def test_stored_circle_is_used_not_the_live_settings(optical_run):
    path, _ = optical_run
    manifest = json.loads((path / 'manifest.json').read_text())
    original = json.dumps(manifest)
    manifest['settings']['camera'].update(roi_centre=[0.5, 0.5], roi_radius=0.2)
    (path / 'manifest.json').write_text(json.dumps(manifest))
    try:
        small = analyze_run(path)['focus_objectives']
        assert small['roi']['radius'] == 0.2
        del manifest['settings']['camera']['roi_radius']
        (path / 'manifest.json').write_text(json.dumps(manifest))
        missing = analyze_run(path)['focus_objectives']
    finally:
        (path / 'manifest.json').write_text(original)
    assert missing['roi'] is None and not missing['objectives']['roi_mean']['available']
    assert missing['objectives']['center']['available']
    assert small['counts']['regions'] < len(small['edges']) / 4


def test_overexposed_run_keeps_its_diagnostics_and_shows_no_optimum(optical_run, monkeypatch):
    """Stand-in for run 20261215T124800_a6cb7919f8 (no longer there): every edge clipped, 0 accepted fits."""
    def clipped(*args, **kw):
        raise ValueError('Clipped edge ROI')
    monkeypatch.setattr('focusfield.reports.slanted_edge', clipped)
    path, _ = optical_run
    summary = analyze_run(path)
    text, data = _embedded(path)
    assert summary['valid_focus_fits'] == 0
    assert all(not o['available'] for o in summary['focus_objectives']['objectives'].values())
    assert 'No reliable optimum' in text and 'overexposed' in text and 'there is nothing to map' in text
    assert all(v is None for r in data['regions'] for e in r['edges'].values() for s in e['mtf'] for v in s)


def test_embedded_text_cannot_leave_its_element(optical_run):
    from focusfield.report_page import _table, count_reasons, embed
    nasty = '</script><img src=x onerror=alert(1)>&'
    assert '<' not in embed([nasty]) and json.loads(embed([nasty])) == [nasty]
    assert '<img' not in _table((nasty,), [(nasty,)], caption=nasty)
    grouped = count_reasons([dict(valid=False, reason=f'Edge angle {a} degrees outside configured limits') for a in (1.61, 1.7, 26)])
    assert grouped[0]['count'] == 3 and grouped[0]['explanation']


def test_alignment_and_compensation_do_not_touch_qa_or_raw_results(optical_run, monkeypatch):
    path, _ = optical_run
    before = analyze_run(path)
    raw = {name: (path / name).read_bytes() for name in ('sfr_results.csv', 'focus_results.csv', 'chart_detection.csv')}
    monkeypatch.setattr('focusfield.reports.alignment', lambda *a: dict(schema_version=1, available=False, reason='Broken'))
    after = analyze_run(path)
    assert raw == {name: (path / name).read_bytes() for name in raw}
    own = {'alignment', 'tilt_compensation', 'focal_tilt'}
    assert {k: v for k, v in before.items() if k not in own} == {k: v for k, v in after.items() if k not in own}
