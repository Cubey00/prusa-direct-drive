"""Started from the shortcut (pythonw) there is no console: printing must not crash the app."""
import sys

import pathprogrammer.__main__ as entry


def test_output_goes_to_the_log_without_a_console(tmp_path, monkeypatch):
    log = tmp_path / "console.log"
    monkeypatch.setattr(entry, "CONSOLE_LOG", log)
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)
    entry.give_output_a_place()
    sys.stderr.write("\rprogress 10%")         # what tqdm does during the MNIST 3D download
    print("done")
    out = sys.stdout
    monkeypatch.undo()
    out.close()
    text = log.read_text(encoding="utf-8")
    assert "progress 10%" in text and text.rstrip().endswith("done")


def test_a_real_console_is_left_alone(monkeypatch):
    before = sys.stdout, sys.stderr
    entry.give_output_a_place()
    assert (sys.stdout, sys.stderr) == before
