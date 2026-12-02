"""Pause für studio-test am Kern (Cloud 11acd05f, 02.12.2026): Datei da → sofort rc 75 mit Grund, ohne Rückfall."""
import importlib.machinery
import importlib.util
import sys
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent
_l = importlib.machinery.SourceFileLoader("studio_test_pause", str(HIER / "studio-test"))
_s = importlib.util.spec_from_loader("studio_test_pause", _l)
st = importlib.util.module_from_spec(_s)
_l.exec_module(st)


class Weiter(Exception):
    """Zeigt, dass main() an der Pause vorbei in den Lauf ging."""


@pytest.fixture
def welt(tmp_path, monkeypatch):
    aufrufe = []
    monkeypatch.setattr(st, "PAUSE_DATEI", tmp_path / "studio-test.pause")
    monkeypatch.setattr(st, "ssh", lambda args, *a, **k: aufrufe.append(("ssh", args)) or type("R", (), {"returncode": 0})())
    monkeypatch.setattr(st, "run_local", lambda *a, **k: aufrufe.append(("lokal",)) or 0)
    def _wurzel():
        raise Weiter()
    monkeypatch.setattr(st, "repo_root", _wurzel)
    return tmp_path, aufrufe


def _main(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["studio-test", *args])
    return st.main()


def test_pause_endet_sofort_mit_grund(welt, monkeypatch, capsys):
    tmp, aufrufe = welt
    (tmp / "studio-test.pause").write_text("bis Takt 23 live ist (Last am Kern)\n")
    assert _main(monkeypatch, "--", "tests/x.py") == 75
    err = capsys.readouterr().err
    assert "pausiert: bis Takt 23 live ist (Last am Kern)" in err and "später erneut" in err
    assert aufrufe == []


@pytest.mark.parametrize("args", [["--local"], ["--detach"], ["-n"]])
def test_pause_gilt_auch_lokal_und_detach(welt, monkeypatch, args):
    tmp, aufrufe = welt
    (tmp / "studio-test.pause").write_text("Wartung")
    assert _main(monkeypatch, *args) == 75
    assert aufrufe == []


def test_ohne_datei_kein_halt(welt, monkeypatch):
    with pytest.raises(Weiter):
        _main(monkeypatch, "--", "tests/x.py")


def test_status_und_ping_gehen_trotz_pause(welt, monkeypatch):
    tmp, aufrufe = welt
    (tmp / "studio-test.pause").write_text("Wartung")
    assert _main(monkeypatch, "ping") == 0
    assert aufrufe == [("ssh", ["studio-ci", "ping"])]


def test_leere_datei_pausiert_ohne_angabe(welt, monkeypatch, capsys):
    tmp, _ = welt
    (tmp / "studio-test.pause").write_text("")
    assert _main(monkeypatch) == 75
    assert "ohne Angabe" in capsys.readouterr().err


def test_unlesbare_datei_gilt_als_pausiert(welt, monkeypatch):
    tmp, _ = welt
    d = tmp / "studio-test.pause"
    d.mkdir()                                   # da, aber nicht als Datei lesbar
    assert _main(monkeypatch) == 75
