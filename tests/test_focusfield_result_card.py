"""The result card, the list of saved scans and the way to them."""
from dataclasses import replace
import json

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QFileDialog

from focusfield.result import card, plain_reasons, saved_scans
from pathprogrammer.ui import guided_focusfield_panel
from pathprogrammer.ui.guided_focusfield_panel import Step
from pathprogrammer.ui.main_window import MainWindow

FOUND = dict(state="found", headline="Sharpest at 16.6 mm", reason="", direction=None, sharpest_wd_mm=16.58,
             sweep_peaks_mm=[16.60, 16.57], sweep_difference_mm=0.023, good_range_mm=[16.0, 17.25], good_range_open=False,
             nominal_wd_mm=20.0, nominal_part_of_best=0.539, center_wd_mm=17.58, wd_uncertainty_mm=2.0,
             next="Repeat this scan to confirm.")
MISSED = dict(FOUND, state="not_reached", headline="Focus not reached: scan closer than 19.5 mm",
              next="Scan 14–20.5 mm, step 0.25 mm.")


def analysis(result, **changes):
    return {**dict(focus_result=result, simulated=False, partial=False, measurement_valid=False, requested_nominal_wd_mm=20.0,
                   measurement_rejection_reasons=["Sweep 1: insufficient peripheral peak coverage: r0_c0",
                                                  "Sweep 2: insufficient peripheral peak coverage: r0_c0", "Something new"]), **changes}


def save(root, name, started, summary=None, **manifest):
    folder = root / "focusfield" / name
    folder.mkdir(parents=True)
    (folder / "manifest.json").write_text(json.dumps({**dict(state="COMPLETED", started=started, simulated=False, frames=[{}]), **manifest}))
    if summary is not None:
        (folder / "analysis.json").write_text(json.dumps(summary))
        (folder / "report.html").write_text("report")
    return folder


def test_the_card_gives_the_answer_in_a_few_lines():
    text = card(analysis(FOUND), {})
    assert text["title"] == "Sharpest at 16.6 mm" and text["note"] == "Average over the sensor circle, provisional"
    assert text["lines"] == ["Good range: 16–17.25 mm", "2 sweeps, at most 0.02 mm apart", "At 20 mm: 54% of the best sharpness",
                             "Center alone: 17.6 mm", "Absolute distance: ±2 mm"]
    assert text["reasons"] == ["The corners of the chart have no clear peak.", "Something new"]      # once, and nothing hidden
    missed = card(analysis(MISSED, simulated=True, partial=True), {})
    assert missed["title"].startswith("Focus not reached") and not missed["lines"]
    assert missed["note"] == "Simulated, scan stopped early"
    limited = card(analysis(MISSED, focus_range=dict(limit="the safe range ends at 14.0 mm")), {})
    assert limited["lines"] == ["Limit: the safe range ends at 14.0 mm"]
    assert card(analysis(dict(FOUND, sweep_difference_mm=None, sweep_peaks_mm=[16.6])), {})["lines"][1] == "Only one sweep, so not repeated"


def test_every_reason_the_analysis_can_give_has_plain_words():
    reasons = ["Sweep 1: center peak missing, unbracketed or unusable (r2_c3)", "Too many frames with missing markers or failed registration",
               "Separate measurement at requested 20 mm WD is required; no complete acquisition at that commanded plane",
               "Sweep 1: requested nominal-plane center/peripheral edges are unusable",
               "Insufficient frames with usable center/peripheral edges (blur, clipping or edge-fit failure)", "Partial acquisition",
               "Distance discrepancy on 5 frame(s); scan potentially invalid",
               "Synthetic data; physical measurement not validated", "RGB8 processing is provisional for quantitative MTF",
               "Independent same-image SFR reference validation has not been verified",
               "Physical fixture, WD reference, camera pipeline or exposure timing not verified"]
    plain = plain_reasons(dict(requested_nominal_wd_mm=20.0, measurement_rejection_reasons=reasons))
    assert len(plain) == len(reasons) and not set(plain) & set(reasons)


def test_saved_scans_are_listed_newest_first_without_setup_work(tmp_path):
    old = save(tmp_path, "a", "2026-12-15T13:54:44+00:00", {"simulated": False})
    new = save(tmp_path, "b", "2026-12-16T09:29:58+00:00", analysis(FOUND))
    stopped = save(tmp_path, "c", "2026-12-16T10:00:00+00:00", state="ABORTED")
    save(tmp_path, "dry", "2026-12-16T11:00:00+00:00", frames=[])
    save(tmp_path, "scout", "2026-12-16T11:00:00+00:00", operation="scout")
    save(tmp_path, "damaged", "not a date")
    (tmp_path / "focusfield" / "check-1").mkdir()
    scans = saved_scans(tmp_path / "focusfield")
    assert [folder for folder, _ in scans] == [stopped, new, old]
    assert [label.split(" · ")[1] for _, label in scans] == ["Scan stopped", "Sharpest at 16.6 mm", "Analyzed by an older version"]
    assert saved_scans(tmp_path / "nothing") == []


@pytest.fixture
def window(qtbot, tmp_path):
    window = MainWindow(QSettings(str(tmp_path / "settings.ini"), QSettings.IniFormat))
    window.settings.setValue("runs_folder", str(tmp_path))
    qtbot.addWidget(window)
    window.centralWidget().setCurrentWidget(window.guided_focusfield)
    yield window
    window.server.close()


def test_results_open_from_the_first_page_and_back_returns_there(window, tmp_path, monkeypatch):
    panel = window.guided_focusfield
    start = panel.step
    panel.show_results()
    assert panel.card.title.text() == "No scans yet" and not panel.report_btn.isEnabled() and not panel.analyze_btn.isEnabled()
    panel.back()
    assert panel.step is start
    missed = save(tmp_path, "a", "2026-12-15T13:54:44+00:00", analysis(MISSED, focus_range=dict(
        suggested_recipe=dict(wd_start_mm=14.0, wd_end_mm=20.5, step_mm=0.25))))
    found = save(tmp_path, "b", "2026-12-16T09:29:58+00:00", analysis(FOUND))
    assert panel.results_btn.isVisibleTo(panel)
    panel.results_btn.click()
    assert panel.step is Step.RESULTS and panel.card.title.text() == "Sharpest at 16.6 mm"
    assert panel.report_path == found / "report.html" and panel.report_btn.isEnabled()
    assert not panel.proposal_btn.isVisibleTo(panel) and not panel.next_btn.isVisibleTo(panel)
    panel.scans.setCurrentIndex(1)
    assert panel.card.title.text().startswith("Focus not reached") and panel.run_path == missed
    assert panel.proposal_btn.isVisibleTo(panel) and "14–20.5 mm" in panel.proposal_btn.text()
    started = []
    monkeypatch.setattr(panel, "reanalyze", lambda path=None: started.append(path))
    panel.analyze_btn.click()
    assert started == [str(missed)]
    panel.back()
    assert panel.step is start
    panel.results_btn.click()
    assert panel.run_path == missed         # the scan chosen last


def test_scanning_from_the_results_starts_at_the_first_step_not_done(window, tmp_path, monkeypatch):
    panel = window.guided_focusfield
    sweep = dict(wd_start_mm=14.0, wd_end_mm=20.5, step_mm=0.25)
    save(tmp_path, "a", "2026-12-15T13:54:44+00:00", analysis(MISSED, focus_range=dict(suggested_recipe=sweep)))
    monkeypatch.setattr(guided_focusfield_panel, "validate_reference", lambda fixture: None)
    panel.fixture_profile = replace(panel.fixture_profile, enabled=True, measured=True, motion_safety_verified=True)
    for action, step in ((panel.after_run_btn.click, Step.TARGET), (panel.change_sweep_btns[0].click, Step.SWEEP),
                         (panel.proposal_btn.click, Step.TARGET)):
        panel.show_results()
        action()
        assert panel.step is step                   # nothing is confirmed yet
    assert panel.fields["wd_start_mm"].value() == 14.0 and panel.fields["step_mm"].value() == 0.25
    panel.simulate.setChecked(True)
    panel.show_results()
    panel.after_run_btn.click()
    assert panel.step is Step.CHART


def test_other_folder_still_asks_for_a_folder(window, monkeypatch):
    asked = []
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: asked.append(args) or "")
    window.guided_focusfield.reanalyze_btn.click()
    assert len(asked) == 1
