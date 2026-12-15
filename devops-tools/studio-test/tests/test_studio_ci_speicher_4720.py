"""Speichergrenze je studio-ci-Lauf (#4720).

Am echten Skript über das Gate (wie der Zwangsbefehl in authorized_keys) mit echten Kindprozessen, die
Speicher belegen. Die Grenze ist klein (0,1 GB), der Wächter misst alle 0,2 s statt alle 2 s.
"""
import importlib.machinery
import importlib.util
import os
import sys
import time
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent

ZIEHEN = """
import sys, time
x = b"\\x01" * (int(sys.argv[1]) * 1024 * 1024)
time.sleep(float(sys.argv[2]))
"""

ENKEL = """
import subprocess, sys, time
k = subprocess.Popen([sys.executable, sys.argv[1], sys.argv[2], "30"], start_new_session=True)
open(sys.argv[3], "w").write(str(k.pid))
time.sleep(30)
"""


def _laden():
    lader = importlib.machinery.SourceFileLoader("studio_ci_4720", str(HIER / "studio-ci"))
    spec = importlib.util.spec_from_loader("studio_ci_4720", lader)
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
    # Die echte Takt-Suite auf studio darf die Speicherprobe nicht verdrängen.
    monkeypatch.setattr(m, "VORRANG_DATEI", tmp_path / "geteilt" / "takt.lock")
    monkeypatch.setattr(m, "SPEICHER_INTERVALL", 0.2, raising=False)
    monkeypatch.setenv("STUDIO_CI_SPEICHER_GB", "0.1")
    m.ensure_dirs()
    tests = m.WS / "probe" / "tests"
    tests.mkdir(parents=True)
    for n in ("a", "b"):
        (tests / f"test_{n}.py").write_text("")
    (tmp_path / "ziehen.py").write_text(ZIEHEN)
    (tmp_path / "enkel.py").write_text(ENKEL)
    return m


def _gate(ci, monkeypatch, befehl):
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", befehl)
    t0 = time.time()
    with pytest.raises(SystemExit) as e:
        ci.gate()
    log = "".join(p.read_text(errors="replace") for p in sorted(ci.RUNS.glob("*.log")))
    return e.value.code, time.time() - t0, log


def test_lauf_ueber_der_grenze_endet_mit_123(ci, tmp_path, monkeypatch):
    rc, dauer, log = _gate(ci, monkeypatch, f"studio-ci run probe . none 60 10 0 -- "
                                           f"{sys.executable} {tmp_path / 'ziehen.py'} 300 20")
    assert rc == 123, log
    assert dauer < 15
    assert "Speichergrenze 0.1 GB überschritten" in log
    assert "Ende rc=123" in log


def test_teile_zaehlen_zusammen(ci, tmp_path, monkeypatch):
    # Je Teil 80 MB liegt unter der Grenze, zusammen nicht: Die Grenze gilt je Lauf.
    rc, dauer, log = _gate(ci, monkeypatch, f"studio-ci run probe . none 60 10 0 teile=2 -- "
                                           f"{sys.executable} {tmp_path / 'ziehen.py'} 80 20")
    assert rc == 123, log
    assert dauer < 15
    assert "Speichergrenze 0.1 GB überschritten" in log


def test_enkel_mit_eigener_sitzung_zaehlt_mit_und_wird_beendet(ci, tmp_path, monkeypatch):
    pidfile = tmp_path / "enkel.pid"
    rc, dauer, log = _gate(ci, monkeypatch, f"studio-ci run probe . none 60 10 0 -- {sys.executable} "
                                           f"{tmp_path / 'enkel.py'} {tmp_path / 'ziehen.py'} 300 {pidfile}")
    assert rc == 123, log
    enkel = int(pidfile.read_text())
    ende = time.time() + 5
    while time.time() < ende:
        try:
            os.kill(enkel, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail(f"Enkel {enkel} lebt noch")


def test_lauf_unter_der_grenze_bleibt_unberuehrt(ci, tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_CI_SPEICHER_GB", "1")
    rc, _dauer, log = _gate(ci, monkeypatch, f"studio-ci run probe . none 60 10 0 -- "
                                            f"{sys.executable} {tmp_path / 'ziehen.py'} 30 1")
    assert rc == 0, log
    assert "überschritten" not in log
    assert "Speicher höchstens" in log


@pytest.mark.parametrize("wert,erwartet", [("100", 16.0), ("16", 16.0), ("abc", 8.0), ("", 8.0),
                                           ("nan", 8.0), ("0", 0.05), ("-3", 0.05), ("12", 12.0)])
def test_grenze_ist_gekappt(ci, monkeypatch, wert, erwartet):
    monkeypatch.setenv("STUDIO_CI_SPEICHER_GB", wert)
    assert ci.speicher_grenze_gb() == erwartet


def test_messen_nimmt_gruppe_und_nachkommen_aber_nichts_fremdes(ci):
    # pid, ppid, pgid, rss(KB): 100 Wurzel; 101 in der Gruppe; 102 eigene Sitzung als Kind von 101; 200 fremd
    tabelle = [(100, 1, 100, 1000), (101, 100, 100, 2000), (102, 101, 102, 4000), (200, 1, 200, 8000)]
    w = ci.SpeicherWaechter([100], 1.0, out=None, intervall=1)
    lauf, kb = w.messen(tabelle)
    assert lauf == {100, 101, 102}
    assert kb == 7000


# --- Haertung nach Cloud-Security (5cafbead) --------------------------------------------------------

DOPPELFORK = """
import os, subprocess, sys, time
# p1 mit eigener Sitzung; p1 forkt p2 (gleiche Gruppe) und endet nach 1 s. p2 haengt dann an launchd,
# wartet, bis p1 weg ist, und zieht erst dann Speicher.
code = (
    "import os, sys, time\\n"
    "pid = os.fork()\\n"
    "if pid == 0:\\n"
    "    open(sys.argv[2], 'w').write(str(os.getpid()))\\n"
    "    time.sleep(1.6)\\n"
    "    x = b'\\\\x01' * (300 * 1024 * 1024)\\n"
    "    time.sleep(30)\\n"
    "else:\\n"
    "    time.sleep(1.0)\\n"
)
subprocess.Popen([sys.executable, "-c", code, "x", sys.argv[1]], start_new_session=True)
time.sleep(20)
"""


def test_doppelfork_bleibt_ueber_die_gruppe_im_lauf(ci, tmp_path, monkeypatch):
    (tmp_path / "doppelfork.py").write_text(DOPPELFORK)
    pidfile = tmp_path / "enkel2.pid"
    rc, dauer, log = _gate(ci, monkeypatch, f"studio-ci run probe . none 60 10 0 -- {sys.executable} "
                                           f"{tmp_path / 'doppelfork.py'} {pidfile}")
    assert rc == 123, log
    assert dauer < 15
    enkel = int(pidfile.read_text())
    ende = time.time() + 5
    while time.time() < ende:
        try:
            os.kill(enkel, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        pytest.fail(f"Enkel {enkel} aus dem Doppel-Fork lebt noch")


def test_kill_trifft_keine_neu_vergebene_pid(ci, monkeypatch):
    # Lauf {100 (Wurzel), 200}; 200 stirbt auf TERM, seine PID geht an einen fremden Prozess
    # (ppid 1, eigene Gruppe). 100 ignoriert TERM. KILL darf nur 100 bzw. Gruppe 100 treffen.
    vorher = [(100, 1, 100, 1000), (200, 100, 100, 1000)]
    nachher = [(100, 1, 100, 1000), (200, 1, 900, 10)]
    tabellen = iter([nachher])
    gesendet = []
    monkeypatch.setattr(ci, "TERM_WARTEN_S", 0.2, raising=False)
    monkeypatch.setattr(ci.os, "kill", lambda pid, sig: gesendet.append(("kill", pid, sig)))
    monkeypatch.setattr(ci.os, "killpg", lambda g, sig: gesendet.append(("killpg", g, sig)))
    monkeypatch.setattr(ci, "_lebt", lambda pid: True)
    monkeypatch.setattr(ci.os, "getpgid", lambda _p: 4242)
    w = ci.SpeicherWaechter([100], 0.001, out=open(os.devnull, "w"), intervall=1, ps=lambda: next(tabellen))
    lauf, _kb = w.messen(vorher)
    w._beenden(lauf)
    kill = [(art, z) for art, z, sig in gesendet if sig == ci.signal.SIGKILL]
    assert ("kill", 200) not in kill and ("killpg", 900) not in kill, gesendet
    assert ("killpg", 100) in kill and ("kill", 100) in kill, gesendet
