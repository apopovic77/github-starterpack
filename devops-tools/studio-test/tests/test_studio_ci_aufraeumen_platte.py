"""Aufräumen auf studio (Cloud-release 0db191d8, studio-Systemplatte 14.12.2026).

Am echten Skript, mit einem privaten Heim je Test. Arbeitsbereiche und Läufe gehen nach 3 Tagen ohne Nutzung, die
Nutzung steht als Marke außerhalb des Arbeitsbereichs, und über der Obergrenze gehen die am längsten ungenutzten.
"""
import importlib.machinery
import importlib.util
import os
import time
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent
TAG = 86400


def _laden():
    lader = importlib.machinery.SourceFileLoader("studio_ci_platte", str(HIER / "studio-ci"))
    spec = importlib.util.spec_from_loader("studio_ci_platte", lader)
    modul = importlib.util.module_from_spec(spec)
    lader.exec_module(modul)
    return modul


@pytest.fixture
def ci(tmp_path, monkeypatch):
    m = _laden()
    home = tmp_path / "home"
    for name, pfad in {"HOME": home, "CI": home / "ci", "WS": home / "ci" / "ws", "CACHE": home / "ci" / "cache",
                       "RUNS": home / "ci" / "runs", "SLOTS": home / "ci" / "slots",
                       "GENUTZT": home / "ci" / "ws-genutzt"}.items():
        monkeypatch.setattr(m, name, pfad, raising=False)
    monkeypatch.delenv("STUDIO_CI_WS_GB", raising=False)
    m.ensure_dirs()
    m.GENUTZT.mkdir(parents=True, exist_ok=True)
    return m


def _alt(pfad: Path, sekunden: float):
    t = time.time() - sekunden
    os.utime(pfad, (t, t))


def _bereich(m, name, alter_s, mb=0, marke_s=None):
    d = m.WS / name
    (d / "src").mkdir(parents=True)
    (d / "src" / "a.py").write_bytes(os.urandom(mb * 1024 * 1024) if mb else b"x = 1\n")
    _alt(d / "src" / "a.py", alter_s)
    _alt(d / "src", alter_s)
    _alt(d, alter_s)
    if marke_s is not None:
        marke = m.GENUTZT / name
        marke.touch()
        _alt(marke, marke_s)
    return d


def test_arbeitsbereich_nach_drei_tagen_weg(ci):
    alt = _bereich(ci, "agent-wt-alt", 4 * TAG)
    neu = _bereich(ci, "agent-wt-neu", 2 * TAG)
    assert ci.cmd_aufraeumen([]) == 0
    assert not alt.exists() and neu.exists()


def test_laeufe_nach_drei_tagen_weg(ci):
    alt, neu = ci.RUNS / "20261210-100000-aaaaaa.log", ci.RUNS / "20261213-100000-bbbbbb.log"
    for p, s in ((alt, 4 * TAG), (neu, 1 * TAG)):
        p.write_text("x")
        _alt(p, s)
    assert ci.cmd_aufraeumen([]) == 0
    assert not alt.exists() and neu.exists()


def test_frische_marke_haelt_alten_ordner(ci):
    """rsync ändert tief im Baum, das mtime des Ordners bleibt alt. Die Marke zählt."""
    d = _bereich(ci, "agent-repo", 10 * TAG, marke_s=3600)
    assert ci.cmd_aufraeumen([]) == 0
    assert d.exists()


def test_sync_setzt_marke(ci, monkeypatch):
    class Exec(Exception):
        pass

    def kein_exec(*_a):
        raise Exec()
    monkeypatch.setattr(ci.os, "execv", kein_exec)
    monkeypatch.setattr(ci, "first_existing", lambda _p: "/usr/bin/rsync")
    monkeypatch.chdir(ci.CI)                     # gate_rsync wechselt den Ordner; so kommt er zurück
    with pytest.raises(Exec):
        ci.gate_rsync(["--server", "-logDtprze.iLsfxCIvu", "--delete", ".", "ws/agent-neu"])
    marke = ci.GENUTZT / "agent-neu"
    assert marke.is_file() and time.time() - marke.stat().st_mtime < 60


def test_lauf_setzt_marke(ci):
    d = _bereich(ci, "agent-lauf", 5 * TAG)
    _alt(d, 5 * TAG)
    (ci.GENUTZT / "agent-lauf").touch()
    _alt(ci.GENUTZT / "agent-lauf", 5 * TAG)
    with pytest.raises(SystemExit):              # Unterordner fehlt: Abbruch nach dem Festhalten der Nutzung
        ci.cmd_run(["agent-lauf", "fehlt", "none", "60", "10", "0", "--", "true"], False)
    assert time.time() - (ci.GENUTZT / "agent-lauf").stat().st_mtime < 60
    assert ci.cmd_aufraeumen([]) == 0
    assert d.exists()


def test_grenze_nimmt_die_aeltesten(ci, monkeypatch):
    monkeypatch.setattr(ci, "_ws_grenze", lambda: 0.0025, raising=False)        # 2,5 MB
    a = _bereich(ci, "a-alt", 2 * TAG, mb=1)
    b = _bereich(ci, "b-mittel", 1 * TAG, mb=1)
    c = _bereich(ci, "c-jung", 6 * 3600, mb=1)
    assert ci.cmd_aufraeumen([]) == 0
    assert not a.exists() and b.exists() and c.exists()
    assert not (ci.GENUTZT / "a-alt").exists()


def test_grenze_verschont_eben_genutzte(ci, monkeypatch):
    monkeypatch.setattr(ci, "_ws_grenze", lambda: 0.0001, raising=False)
    a = _bereich(ci, "a-alt", 3 * 3600, mb=1)
    b = _bereich(ci, "b-eben", 0, mb=1, marke_s=60)
    assert ci.cmd_aufraeumen([]) == 0
    assert not a.exists() and b.exists()


def test_loeschfehler_wird_gemeldet(ci, capsys):
    if os.geteuid() == 0:
        pytest.skip("root darf trotz fehlender Schreibrechte löschen")
    d = _bereich(ci, "agent-gesperrt", 4 * TAG)
    os.chmod(d / "src", 0o500)
    try:
        assert ci.cmd_aufraeumen([]) == 1
        assert "agent-gesperrt" in capsys.readouterr().err
    finally:
        os.chmod(d / "src", 0o700)


def test_verwaiste_marke_geht(ci):
    (ci.GENUTZT / "weg").touch()
    assert ci.cmd_aufraeumen([]) == 0
    assert not (ci.GENUTZT / "weg").exists()


def test_cache_bleibt_vierzehn_tage(ci):
    jung = ci.CACHE / "venv" / "h1"
    alt = ci.CACHE / "venv" / "h2"
    for d, s in ((jung, 10 * TAG), (alt, 15 * TAG)):
        d.mkdir(parents=True)
        _alt(d, s)
    assert ci.cmd_aufraeumen([]) == 0
    assert jung.exists() and not alt.exists()
