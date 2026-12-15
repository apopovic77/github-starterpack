"""#6518: Vorrang der Takt-Suite auf studio.

Waehrend ein Lauf mit Rolle `takt` laeuft, startet kein neuer Entwicklungslauf (rc 75, der Client rechnet auf
arkserver). Laufende Entwicklungslaeufe bleiben unberuehrt, und ein Entwicklungslauf kann die Takt-Suite nicht aufhalten.
"""
from __future__ import annotations

import fcntl
import importlib.machinery
import importlib.util
import io
import json
import threading
import time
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
    home = tmp_path / "home"
    for name, pfad in {"HOME": home, "CI": home / "ci", "WS": home / "ci" / "ws", "CACHE": home / "ci" / "cache",
                       "RUNS": home / "ci" / "runs", "SLOTS": home / "ci" / "slots"}.items():
        monkeypatch.setattr(m, name, pfad)
    m.ensure_dirs()
    monkeypatch.setattr(m, "VORRANG_DATEI", tmp_path / "geteilt" / "takt.lock")
    monkeypatch.setattr(m, "MAX_SLOTS", 1)
    monkeypatch.delenv("STUDIO_CI_ROLLE", raising=False)

    def kein_lauf(*_a, **_k):                           # nach dem Platz: nichts rechnen
        raise RuntimeError("platz")

    monkeypatch.setattr(m, "Lock", kein_lauf)
    return m


def _rolle(monkeypatch, wert):
    monkeypatch.setenv("STUDIO_CI_ROLLE", wert)


def _halten(ci, art):
    ci.VORRANG_DATEI.parent.mkdir(parents=True, exist_ok=True)
    fh = open(ci.VORRANG_DATEI, "a")
    fcntl.flock(fh, art | fcntl.LOCK_NB)
    return fh


def _platz_belegen(ci):
    fh = open(ci.SLOTS / "1.lock", "w")
    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fh


RUN_ID = "20261213-150000-abcdef"


def _execute(ci, monkeypatch, wait_max=60):
    """execute bis zum Platz. Rueckgabe (rc, Platz bekommen, Ausgabe); rc None heisst: Lauf haette begonnen."""
    out = io.StringIO()
    meta = {"id": RUN_ID, "status": "läuft"}
    try:
        ci.execute(RUN_ID, meta, Path("/x/r"), Path("/x/w"), "python", ["true"], 60, wait_max, out)
    except SystemExit as e:
        return e.code, False, out.getvalue()
    except RuntimeError:
        return None, True, out.getvalue()
    return 0, True, out.getvalue()


def _status(ci):
    return json.loads((ci.RUNS / f"{RUN_ID}.json").read_text())


def test_rolle_vorgabe_und_takt(ci, monkeypatch):
    assert ci.rolle() == "entwicklung"
    _rolle(monkeypatch, "takt")
    assert ci.rolle() == "takt"
    _rolle(monkeypatch, "irgendwas")
    assert ci.rolle() == "entwicklung"


def test_ohne_takt_startet_ein_entwicklungslauf(ci, monkeypatch):
    rc, platz, _ = _execute(ci, monkeypatch)
    assert rc is None and platz is True


def test_waehrend_takt_wartet_ein_entwicklungslauf_mit_grund(ci, monkeypatch):
    fh = _halten(ci, fcntl.LOCK_SH)
    try:
        rc, platz, aus = _execute(ci, monkeypatch)
    finally:
        fh.close()
    assert rc == 75 and platz is False
    assert "Takt-Suite laeuft" in aus and "arkserver" in aus


def test_nach_dem_takt_wieder_frei(ci, monkeypatch):
    fh = _halten(ci, fcntl.LOCK_SH)
    fh.close()
    assert ci.takt_laeuft() is False
    rc, platz, _ = _execute(ci, monkeypatch)
    assert rc is None and platz is True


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
    assert rc is None and platz is True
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
    assert rc is None and platz is True and "nicht gesetzt" in aus


def test_wartender_lauf_endet_wenn_der_takt_beginnt(ci, monkeypatch):
    """ReviewCodex 28891: Ein Lauf, der auf einen Platz wartet, beginnt nicht mehr, wenn waehrend des Wartens
    die Takt-Suite startet."""
    belegt = _platz_belegen(ci)
    ergebnis = {}
    t = threading.Thread(target=lambda: ergebnis.update(r=_execute(ci, monkeypatch, wait_max=60)))
    t.start()
    time.sleep(0.5)
    takt = _halten(ci, fcntl.LOCK_SH)
    belegt.close()                                      # Platz wird frei, der Takt laeuft aber schon
    t.join(10)
    takt.close()
    assert not t.is_alive()
    rc, platz, aus = ergebnis["r"]
    assert rc == 75 and platz is False and "Takt-Suite laeuft" in aus
    assert _status(ci)["status"] == "abgewiesen" and _status(ci)["rc"] == 75


def test_takt_zwischen_pruefung_und_platz(ci, monkeypatch):
    antworten = iter([False, True])
    monkeypatch.setattr(ci, "takt_laeuft", lambda: next(antworten))
    rc, platz, aus = _execute(ci, monkeypatch)
    assert rc == 75 and platz is False and "Takt-Suite laeuft" in aus
    frei = open(ci.SLOTS / "1.lock", "w")               # der Platz ist wieder frei
    fcntl.flock(frei, fcntl.LOCK_EX | fcntl.LOCK_NB)
    frei.close()


def test_volle_plaetze_setzen_status_abgewiesen(ci, monkeypatch):
    belegt = _platz_belegen(ci)
    try:
        rc, platz, _ = _execute(ci, monkeypatch, wait_max=0)
    finally:
        belegt.close()
    assert rc == 75 and platz is False
    assert _status(ci)["status"] == "abgewiesen"


@pytest.mark.parametrize("detach", ["0", "1"])
def test_run_weist_vor_lauf_id_und_fork_ab(ci, monkeypatch, capsys, detach):
    """ReviewCodex 28891: Auch --detach bekommt rc 75 mit Grund statt rc 0 und einer Lauf-ID."""
    (ci.WS / "repo").mkdir(parents=True)

    def kein_fork():
        raise AssertionError("fork trotz Takt")

    monkeypatch.setattr(ci.os, "fork", kein_fork)
    takt = _halten(ci, fcntl.LOCK_SH)
    try:
        with pytest.raises(SystemExit) as e:
            ci.cmd_run(["repo", ".", "none", "60", "60", detach, "--", "true"], from_gate=True)
    finally:
        takt.close()
    assert e.value.code == 75
    aus = capsys.readouterr()
    assert "Takt-Suite laeuft" in aus.err and aus.out == ""
    assert list(ci.RUNS.glob("*.json")) == []


def test_takt_lauf_wird_nicht_abgewiesen(ci, monkeypatch):
    _rolle(monkeypatch, "takt")
    takt = _halten(ci, fcntl.LOCK_SH)                   # ein anderer Teil der Suite laeuft schon
    try:
        rc, platz, _ = _execute(ci, monkeypatch)
    finally:
        takt.close()
    assert rc is None and platz is True


def test_takt_beginnt_waehrend_der_arbeitsbereich_sperre(ci, monkeypatch):
    """ReviewCodex 28894: Beginnt der Takt, waehrend der Lauf auf die Sperre seines Arbeitsbereichs wartet, laeuft
    kein Setup an. Der Lauf endet mit 75 und steht als abgewiesen."""
    gehalten = []

    class SperreMitTakt:
        def __init__(self, _pfad, _kennung="", _beim_warten=None):    # #6795: Lauf-ID und Rueckruf fuer den Halter
            pass

        def __enter__(self):
            gehalten.append(_halten(ci, fcntl.LOCK_SH))  # Takt startet genau jetzt
            return self

        def __exit__(self, *a):
            return False

    setup = []
    monkeypatch.setattr(ci, "Lock", SperreMitTakt)
    monkeypatch.setattr(ci, "repo_conf", lambda root: setup.append(root) or {})
    monkeypatch.setattr(ci, "prepare_python", lambda *a, **k: setup.append("python") or {})
    out = io.StringIO()
    try:
        rc = ci.execute(RUN_ID, {"id": RUN_ID, "status": "läuft"}, Path("/x/r"), Path("/x/w"), "python", ["true"],
                        60, 60, out)
    finally:
        for fh in gehalten:
            fh.close()
    assert rc == 75 and setup == []
    assert "Takt-Suite laeuft" in out.getvalue() and "--detach" in out.getvalue()
    assert _status(ci)["status"] == "abgewiesen" and _status(ci)["rc"] == 75
