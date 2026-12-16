import numpy as np
import pytest

from focusfield.focus_fit import fit_peak


def test_known_peak_and_repeated_frames():
    x = np.repeat(np.linspace(19.5, 20.5, 21), 3)
    y = 0.8 - (x-20.12)**2
    fit = fit_peak(x, y)
    assert fit["valid"]
    assert fit["best_wd_mm"] == pytest.approx(20.12)
    assert fit["fit_uncertainty_mm"] < 1e-8


@pytest.mark.parametrize("x,y,reason", [([1, 2, 3], [1, 3, 2], "fewer_than_five_positions"),
    ([1, 2, 3, 4, 5], [1, 2, 3, 4, 5], "peak_not_bracketed"),
    ([1, 2, 3, 4, 5, 6, 7], [0, 0, 1e-7, 0, 0, 0, 0], "flat_curve")])
def test_invalid_peaks_are_flagged(x, y, reason):
    result = fit_peak(x, y)
    assert not result["valid"] and result["reason"] == reason
