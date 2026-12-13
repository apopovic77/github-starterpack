"""#6518: Vorrang der Takt-Suite auf studio.

Waehrend ein Lauf mit Rolle `takt` laeuft, startet kein neuer Entwicklungslauf (rc 75, der Client rechnet auf
arkserver). Laufende Entwicklungslaeufe bleiben unberuehrt, und ein Entwicklungslauf kann die Takt-Suite nicht aufhalten.
"""
from __future__ import annotations

import fcntl
import importlib.machinery
import importlib.util
import io
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent


def _laden():
    lader = importlib.machinery.SourceFileLoader("studio_ci_6518", str(HIER / "studio-ci"))
    spec = importlib.util.spec_from_loader("studio_ci_6518", lader)
    modul = importlib.util.module_from_spec(spec)
    lader.exec_module(modul)
    return modul


@pytest.fixture
def ci(tmp_path, monkeypatch):
    m = _laden()
    monkeypatch.setattr(m, "VORRANG_DATEI", tmp_path / "geteilt" / "takt.lock")
    monkeypatch.delenv("STUDIO_CI_ROLLE", raising=False)
    return m


def _rolle(monkeypatch, wert):
    monkeypatch.setenv("STUDIO_CI_ROLLE", wert)


def _halten(ci, art):
    ci.VORRANG_DATEI.parent.mkdir(parents=True, exist_ok=True)
    fh = open(ci.VORRANG_DATEI, "a")
    fcntl.flock(fh, art | fcntl.LOCK_NB)
    return fh


def _execute(ci, monkeypatch):
    """execute bis zum Platz; der Platz selbst bricht ab, damit nichts gerechnet wird."""
    aufgerufen = []

    def platz(out, wait_max):
        aufgerufen.append(True)
        raise RuntimeError("platz")

    monkeypatch.setattr(ci, "take_slot", platz)
    out = io.StringIO()
    try:
        ci.execute("20261213-150000-abcdef", {}, Path("/x/r"), Path("/x/w"), "python", ["true"], 60, 60, out)
    except SystemExit as e:
        return e.code, aufgerufen, out.getvalue()
    except RuntimeError:
        return None, aufgerufen, out.getvalue()
    return 0, aufgerufen, out.getvalue()


def test_rolle_vorgabe_und_takt(ci, monkeypatch):
    assert ci.rolle() == "entwicklung"
    _rolle(monkeypatch, "takt")
    assert ci.rolle() == "takt"
    _rolle(monkeypatch, "irgendwas")
    assert ci.rolle() == "entwicklung"


def test_ohne_takt_startet_ein_entwicklungslauf(ci, monkeypatch):
    rc, platz, _ = _execute(ci, monkeypatch)
    assert rc is None and platz == [True]


def test_waehrend_takt_wartet_ein_entwicklungslauf_mit_grund(ci, monkeypatch):
    fh = _halten(ci, fcntl.LOCK_SH)
    try:
        rc, platz, aus = _execute(ci, monkeypatch)
    finally:
        fh.close()
    assert rc == 75 and platz == []
    assert "Takt-Suite laeuft" in aus and "arkserver" in aus


def test_nach_dem_takt_wieder_frei(ci, monkeypatch):
    fh = _halten(ci, fcntl.LOCK_SH)
    fh.close()
    assert ci.takt_laeuft() is False
    rc, platz, _ = _execute(ci, monkeypatch)
    assert rc is None and platz == [True]


def test_takt_nimmt_vorrang_und_sperrt_neue_entwicklungslaeufe(ci, monkeypatch):
    _halten(ci, fcntl.LOCK_SH).close()                  # die Einrichtung legt die Datei an
    out = io.StringIO()
    fh = ci.vorrang_nehmen(out)
    try:
        assert fh is not None and ci.takt_laeuft() is True
    finally:
        fh.close()
    assert ci.takt_laeuft() is False


def test_takt_laesst_sich_nicht_aufhalten(ci, monkeypatch):
    """Haelt jemand die Datei exklusiv, laeuft die Takt-Suite trotzdem (ohne Vorrang, mit Hinweis)."""
    _rolle(monkeypatch, "takt")
    fremd = _halten(ci, fcntl.LOCK_EX)
    try:
        rc, platz, aus = _execute(ci, monkeypatch)
    finally:
        fremd.close()
    assert rc is None and platz == [True]
    assert "Vorrang der Takt-Suite nicht gesetzt" in aus


def test_zwei_takt_laeufe_zugleich(ci):
    """Teile einer Suite (mehrere Laeufe der Rolle takt) vertragen sich: die Sperre ist geteilt."""
    _halten(ci, fcntl.LOCK_SH).close()
    a, b = ci.vorrang_nehmen(io.StringIO()), ci.vorrang_nehmen(io.StringIO())
    try:
        assert a is not None and b is not None and ci.takt_laeuft() is True
    finally:
        a.close()
        b.close()


def test_ohne_datei_laeuft_die_takt_suite_ohne_vorrang(ci, monkeypatch):
    """Fehlt die Datei (Einrichtung nicht gelaufen), legt das Gate sie nicht an und laeuft mit Hinweis weiter."""
    _rolle(monkeypatch, "takt")
    rc, platz, aus = _execute(ci, monkeypatch)
    assert rc is None and platz == [True] and "nicht gesetzt" in aus
