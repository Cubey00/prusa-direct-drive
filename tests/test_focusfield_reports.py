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
                 "through_focus_curves.png", "report.html"):
        assert (path / name).stat().st_size > 100
    report = (path / "report.html").read_text(encoding='utf-8')
    assert "SIMULATED" in report and "It is not the lens alone" in report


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
    assert 'Why provisional?' in (path / 'report.html').read_text(encoding='utf-8')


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
    assert f'There are no photos at the planned {recipe.nominal_wd_mm:g} mm.' in (path / 'report.html').read_text(encoding='utf-8')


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


def test_the_page_opens_with_the_card_and_shows_the_numbers_of_the_files(two_sweeps):
    from focusfield.result import card
    path, recipe = two_sweeps
    (path / 'compensated_results.csv').write_text('of an older version')
    summary = analyze_run(path)
    assert summary == json.loads((path / 'analysis.json').read_text())
    assert not {'tilt_compensation', 'focal_tilt'} & set(summary) and not (path / 'compensated_results.csv').exists()
    text, data = _embedded(path)
    assert text.count('http') == text.count('http://www.w3.org/2000/svg')          # works offline
    shown, result = card(summary, {}), summary['focus_result']
    assert result['state'] == 'found' and result['sharpest_wd_mm'] == pytest.approx(20, abs=0.15)
    places = [text.index(line) for line in (shown['title'], *shown['lines'], 'Next: ', '<h2>Sharpness against distance', '<h2>Details')]
    assert places == sorted(places)
    assert 'Recommended working distance' not in text and 'SIMULATED' in text and 'no lens profile' in text
    section = summary['focus_objectives']
    assert data['score'][1]['y'] == pytest.approx(section['curves'][1]['roi_mean'], rel=1e-5)
    assert data['positions'][data['start_index']] == section['objectives']['roi_mean']['candidate']['sampled_max_wd_mm']
    assert data['good_range'] == result['good_range_mm'] and [p['wd'] for p in data['peaks']] == pytest.approx(result['sweep_peaks_mm'], rel=1e-5)
    rows = [r for r in csv.DictReader((path / 'sfr_results.csv').open()) if r['valid'] == 'True']
    k, region = 4, next(r for r in data['regions'] if r['role'] == 'center')
    own = [float(r['mtf50_cpp']) for r in rows if r['region'] == region['id'] and r['edge'] == 'top'
           and r['repetition'] == '1' and abs(float(r['commanded_wd_mm']) - data['positions'][k]) < 1e-6]
    assert region['edges']['top']['y'][1][k] == pytest.approx(np.mean(own), rel=1e-5)
    column = summary['field_distribution']['regions'].index(region['id'])
    assert region['mtf50'][k] == pytest.approx(np.mean([s['mtf50_cpp'][k][column] for s in summary['field_distribution']['sweeps']]), rel=1e-5)
    assert summary['field_distribution']['between_sweeps'][0]['correlation'] == pytest.approx([1]*len(data['positions']))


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
    assert 'No result' in text and 'overexposed' in text and 'The center of the chart has no clear peak.' in text
    assert all(v is None for r in data['regions'] for e in r['edges'].values() for s in e['y'] for v in s)
    assert all(v is None for r in data['regions'] for v in r['mtf50']) and not data['peaks']


def test_embedded_text_cannot_leave_its_element(optical_run):
    from focusfield.report_page import _table, count_reasons, embed
    nasty = '</script><img src=x onerror=alert(1)>&'
    assert '<' not in embed([nasty]) and json.loads(embed([nasty])) == [nasty]
    assert '<img' not in _table((nasty,), [(nasty,)], caption=nasty)
    grouped = count_reasons([dict(valid=False, reason=f'Edge angle {a} degrees outside configured limits') for a in (1.61, 1.7, 26)])
    assert grouped[0]['count'] == 3 and grouped[0]['explanation']


def test_alignment_does_not_touch_qa_or_results(optical_run, monkeypatch):
    path, _ = optical_run
    before = analyze_run(path)
    raw = {name: (path / name).read_bytes() for name in ('sfr_results.csv', 'focus_results.csv', 'chart_detection.csv')}
    monkeypatch.setattr('focusfield.reports.alignment', lambda *a: dict(schema_version=1, available=False, reason='Broken'))
    after = analyze_run(path)
    assert raw == {name: (path / name).read_bytes() for name in raw}
    own = {'alignment'}
    assert {k: v for k, v in before.items() if k not in own} == {k: v for k, v in after.items() if k not in own}
