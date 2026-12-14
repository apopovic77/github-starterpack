"""#6589: Am Kern laufen höchstens PLAETZE_KERN studio-test-Läufe zugleich (Linux-Rückfall und --local).

Am 14.12. liefen in agent-tests.slice 26 pytest gleichzeitig, io some 92–97 %, der Kapazitäts-Sammler lief in seine
Zeitgrenze. Die Slice drosselt nur CPU. Die Tests nehmen den echten Aufrufpfad run_local mit systemd-run, nur die
Sperrdateien liegen im Temp-Ordner statt unter /run/lock.
"""
import fcntl
import importlib.machinery
import importlib.util
import os
import threading
import time
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent


def _laden(name):
    l = importlib.machinery.SourceFileLoader(name, str(HIER / "studio-test"))
    s = importlib.util.spec_from_loader(name, l)
    m = importlib.util.module_from_spec(s)
    l.exec_module(m)
    return m


st = _laden("studio_test_plaetze_6589")

# Zählt im Testprozess, wie viele Plätze belegt sind, und ob der eigene Prozess einen Platz-Deskriptor hält.
SKRIPT = ('n=0; for f in "$PLATZ"/platz-*; do flock -n "$f" true || n=$((n+1)); done; '
          'erbt=0; ls -l /proc/$$/fd | grep -q "platz-" && erbt=1; '
          'printf "%s %s" "$n" "$erbt" > "$MERK"; exit 0')


@pytest.fixture
def kern(tmp_path, monkeypatch):
    monkeypatch.setattr(st.sys, "platform", "linux")
    plaetze = tmp_path / "plaetze"
    monkeypatch.setattr(st, "PLATZ_DIR", plaetze)
    monkeypatch.setattr(st, "PLAETZE_KERN", 2)
    monkeypatch.setattr(st, "PLATZ_TAKT_S", 0.1)
    merk = tmp_path / "merk.txt"
    monkeypatch.setenv("MERK", str(merk))
    monkeypatch.setenv("PLATZ", str(plaetze))
    wd = tmp_path / "repo"
    wd.mkdir()
    conf = {"sub": "", "setup": "none", "cmd": ["sh", "-c", SKRIPT], "teile": 1}
    return wd, conf, merk, plaetze, monkeypatch


def _belegen(plaetze, k):
    """Einen Platz von außen belegen, wie ein anderer laufender studio-test."""
    plaetze.mkdir(parents=True, exist_ok=True)
    fd = os.open(plaetze / f"platz-{k}", os.O_RDONLY | os.O_CREAT, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def test_lauf_belegt_einen_platz_und_der_test_erbt_ihn(kern):
    wd, conf, merk, plaetze, _ = kern
    assert st.run_local(wd, conf, [], 60) == 0
    belegt, erbt = merk.read_text().split()
    assert belegt == "1"  # genau dieser Lauf
    assert erbt == "1"    # der Testprozess hält den Platz selbst, nicht nur studio-test


def test_nach_dem_lauf_sind_alle_plaetze_frei(kern):
    wd, conf, merk, plaetze, _ = kern
    assert st.run_local(wd, conf, [], 60) == 0
    fds = [_belegen(plaetze, k) for k in (1, 2)]  # wirft, wenn ein Platz noch belegt wäre
    for fd in fds:
        os.close(fd)


def test_alle_belegt_startet_nichts_und_endet_mit_75(kern, capsys):
    wd, conf, merk, plaetze, monkeypatch = kern
    monkeypatch.setattr(st, "LOKAL_WARTEN_MIN", 0)
    fds = [_belegen(plaetze, k) for k in (1, 2)]
    try:
        assert st.run_local(wd, conf, [], 60) == 75
    finally:
        for fd in fds:
            os.close(fd)
    assert not merk.exists()  # der Befehl lief nicht
    assert "--detach" in capsys.readouterr().err


def test_wartet_bis_ein_platz_frei_wird(kern, capsys):
    wd, conf, merk, plaetze, monkeypatch = kern
    monkeypatch.setattr(st, "LOKAL_WARTEN_MIN", 0.5)  # 30 s Höchstwartezeit
    fds = [_belegen(plaetze, k) for k in (1, 2)]
    t = threading.Timer(1.0, os.close, args=(fds[0],))
    t.start()
    t0 = time.monotonic()
    try:
        assert st.run_local(wd, conf, [], 60) == 0
    finally:
        t.join()
        os.close(fds[1])
    assert 0.9 <= time.monotonic() - t0 < 20
    assert merk.read_text().split()[0] == "2"  # der wartende Lauf und der noch belegte Platz
    err = capsys.readouterr().err
    assert "Plätze am Kern belegt" in err and "Platz 1 frei" in err


def test_aufgeteilter_lauf_haelt_den_platz_in_jedem_teil(kern, tmp_path):
    wd, conf, merk, plaetze, monkeypatch = kern
    for i in range(2):
        (wd / f"test_{i}.py").write_text("")
    conf = {**conf, "teile": 2, "dateien": ["test_*.py"], "ohne": [],
            "cmd": ["sh", "-c", SKRIPT.replace('"$MERK"', '"$MERK.$STUDIO_TEIL"'), "sh"]}
    assert st.run_local(wd, conf, [], 60) == 0
    for k in (1, 2):
        belegt, erbt = Path(f"{merk}.{k}").read_text().split()
        assert (belegt, erbt) == ("1", "1")


def test_lauf_der_term_ignoriert_endet_hart_und_gibt_den_platz_frei(kern):
    wd, conf, merk, plaetze, monkeypatch = kern
    monkeypatch.setattr(st, "KILL_NACH_S", 1)
    conf = {**conf, "cmd": ["sh", "-c", 'trap "" TERM; sleep 60']}
    t0 = time.monotonic()
    rc = st.run_local(wd, conf, [], 1)
    assert rc in (124, 137, -9)  # timeout schickt KILL an seine Prozessgruppe und endet dabei selbst mit (-9)
    assert time.monotonic() - t0 < 20
    for fd in [_belegen(plaetze, k) for k in (1, 2)]:
        os.close(fd)


def test_plaetze_nicht_lesbar_startet_nichts(kern, tmp_path, capsys):
    wd, conf, merk, plaetze, monkeypatch = kern
    datei = tmp_path / "keinordner"
    datei.write_text("")
    monkeypatch.setattr(st, "PLATZ_DIR", datei / "plaetze")
    assert st.run_local(wd, conf, [], 60) == 75
    assert not merk.exists()
    assert "nicht lesbar" in capsys.readouterr().err


def test_mac_bleibt_ohne_plaetze(kern, monkeypatch):
    """Unter macOS regelt agentos-schwer den Vorrang; die Plätze am Kern gelten dort nicht."""
    wd, conf, merk, plaetze, _ = kern
    monkeypatch.setattr(st.sys, "platform", "darwin")
    aufrufe = []
    monkeypatch.setattr(st, "run_local_mac", lambda *a: aufrufe.append(a) or 0)
    assert st.run_local(wd, conf, [], 60) == 0
    assert len(aufrufe) == 1 and not plaetze.exists()
