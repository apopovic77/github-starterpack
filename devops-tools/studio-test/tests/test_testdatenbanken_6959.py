"""#6959. Nur eigene Wegwerf-Cluster, auch im echten Abbruchtest."""
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

import pytest

ID = "20261216-010203-abcdef"
ZWEI = "20261216-010204-fedcba"


@pytest.fixture
def ci():
    skript = Path(__file__).resolve().parents[1] / "studio-ci"
    loader = importlib.machinery.SourceFileLoader("empfaenger_6959", str(skript))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    modul = importlib.util.module_from_spec(spec)
    loader.exec_module(modul)
    # Der Socket-Pfad darf auch unter macOS nicht zu lang werden.
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        modul.CI = modul.RUNS = Path(tmp)
        modul._PG_ALT = Path(tmp) / "alt"
        modul._PG_ALT.mkdir()
        modul._aktiv_original = getattr(modul, "_pg_aktiv", None)
        modul._frei_original = getattr(modul, "_pg_frei", None)
        modul._pg_aktiv = lambda: True
        modul._pg_frei = lambda: 8
        modul.vorrang_nehmen = lambda out: None
        modul.take_slot = lambda *a, **k: (io.BytesIO(), 1, 0)
        modul.rolle = lambda: "takt"
        modul.mac_rolle = lambda: False
        modul.mit_vorrang = lambda cmd: cmd
        modul.build_git_index = lambda *a: None
        modul.raise_nofile = lambda *a: None
        yield modul


def _lauf(ci, code, out):
    ws = ci.CI / "ws"
    ws.mkdir()
    return ci.execute(ID, {}, ws, ws, "none", [sys.executable, "-c", code], 40, 0, out)


def _bin():
    for pfad in [shutil.which("pg_ctl"), *sorted(Path("/usr/lib/postgresql").glob("*/bin/pg_ctl")),
                 *sorted(Path("/opt/homebrew/opt").glob("postgresql*/bin/pg_ctl"))]:
        if pfad and Path(pfad).is_file():
            return Path(pfad).parent
    pytest.skip("ohne PostgreSQL")


@pytest.mark.parametrize("empfaenger_weg", [False, True])
def test_harter_abbruch_hinterlaesst_keinen_postmaster(ci, empfaenger_weg):
    if os.geteuid() == 0:
        pytest.skip("initdb braucht einen normalen Benutzer")
    b = _bin()
    # Gleicher Aufruf wie wegwerf_pg. Ein Prozess ohne Wächter simuliert,
    # dass der Wächter mit dem Test stirbt. Der alte Empfänger hat keine Vorgabe.
    code = f"""
import os, signal, subprocess, tempfile
from pathlib import Path
b = Path({str(b)!r})
ablage = Path({str(ci.CI)!r})
o = Path(tempfile.mkdtemp(prefix='agpg', dir=os.environ.get('STUDIO_TEST_PG_DIR', str(ablage / 'alt'))))
d = o / 'd'
(ablage / 'ort').write_text(str(d))
subprocess.run([b / 'initdb', '-D', d, '-A', 'trust', '--no-sync', '--locale=C'], check=True)
optionen = f'-p 39876 -k {{o}} -c listen_addresses= -c fsync=off -c synchronous_commit=off -c full_page_writes=off'
subprocess.run([b / 'pg_ctl', '-D', d, '-l', o / 'log', '-w', '-t', '15', '-s', '-o', optionen, 'start'], check=True)
(ablage / 'gestartet').write_text((d / 'postmaster.pid').read_text().splitlines()[0])
os.kill(os.getpid(), signal.SIGKILL)
"""
    out = io.StringIO()
    try:
        if empfaenger_weg:
            # SIGKILL an den Halter selbst. Kein finally kann mehr laufen.
            empfaenger = f"""
import importlib.machinery, io, os
from pathlib import Path
import importlib.util
loader = importlib.machinery.SourceFileLoader('lauf', {ci.__file__!r})
ci = importlib.util.module_from_spec(importlib.util.spec_from_loader('lauf', loader))
loader.exec_module(ci)
ci.CI = Path({str(ci.CI)!r})
ci._PG_ALT = ci.CI / 'alt'
ci._pg_aktiv = lambda: True
with ci.testdatenbanken({ID!r}, False, io.StringIO()):
    os.environ['STUDIO_TEST_PG_DIR'] = str(ci.CI / 'pg' / {ID!r})
    exec({code!r})
"""
            r = subprocess.run([sys.executable, "-I", "-c", empfaenger], capture_output=True, timeout=40)
            assert r.returncode == -signal.SIGKILL, r.stderr
            daten = Path((ci.CI / "ort").read_text())
            assert (daten / "postmaster.pid").exists()
            # Die Platzprüfung kommt erst nach dem Aufräumen.
            ci._pg_frei = lambda: 7 if (daten / "postmaster.pid").exists() else 8
            with ci.testdatenbanken(ZWEI, True, out):
                assert not daten.exists()
        else:
            assert _lauf(ci, code, out) == -signal.SIGKILL, out.getvalue()
        assert int((ci.CI / "gestartet").read_text()) > 1
        daten = Path((ci.CI / "ort").read_text())
        assert not (daten / "postmaster.pid").exists(), out.getvalue()
        assert not daten.parent.exists()
        assert "Testdatenbank des Laufs beendet" in out.getvalue()
    finally:
        if (ci.CI / "ort").exists():
            d = Path((ci.CI / "ort").read_text())
            if (d / "postmaster.pid").exists():
                subprocess.run([b / "pg_ctl", "-D", d, "-m", "immediate", "-w", "stop"], check=True, timeout=30)


@pytest.mark.parametrize("frei", [0, 7, 8, 32])
def test_platz_vor_teststart(ci, frei):
    ci._pg_frei = lambda: frei
    out = io.StringIO()
    rc = _lauf(ci, "open('teststart', 'w').close()", out)
    assert rc == (75 if frei < 8 else 0)
    meta = json.loads((ci.RUNS / f"{ID}.json").read_text())
    assert meta["status"] == ("abgewiesen" if frei < 8 else "fertig")
    assert meta["rc"] == rc
    assert (ci.CI / "ws/teststart").exists() == (frei >= 8)
    assert ("studio: kein Platz für Testdatenbanken" in out.getvalue()) == (frei < 8)


def test_zwei_laeufe_und_verwaister_ordner(ci):
    alt = ci.CI / "pg" / "20261215-010204-fedcba"
    (alt / "agpgabcdefgh").mkdir(parents=True)
    with ci.testdatenbanken(ID, False, io.StringIO()):
        assert not alt.exists()
        data = ci.CI / "pg" / ID / "agpgabcdefgh"
        data.mkdir()
        with ci.testdatenbanken(ZWEI, False, io.StringIO()):
            assert data.is_dir()
    assert not list((ci.CI / "pg").iterdir())


def test_bei_abbruch_aufraeumen(ci):
    with pytest.raises(ci.Abbruch):
        with ci.testdatenbanken(ID, True, io.StringIO()):
            raise ci.Abbruch(143)
    assert not list((ci.CI / "pg").iterdir())


def test_laufende_sperre_schuetzt_vor_abruf(ci, monkeypatch):
    with ci.testdatenbanken(ID, False, io.StringIO()):
        o = ci.CI / "pg" / ID / "agpgabcdefgh"
        o.mkdir()
        with monkeypatch.context() as m:
            m.setattr(ci, "_pg_beenden", lambda *a, **k: pytest.fail("laufender Cluster"))
            with ci.testdatenbanken(ZWEI, True, io.StringIO()):
                assert o.is_dir()


@pytest.mark.parametrize("fall", ["verwaist", "waechter", "start", "vater", "prozess", "pfad", "pid", "link", "port"])
def test_altbestand(ci, fall):
    o = ci._PG_ALT / "agpgabcdefgh"
    d = o / "d"
    d.mkdir(parents=True)
    datei = d / "postmaster.pid"
    start = int(time.time()) - (0 if fall == "start" else 600)
    datei.write_text(f"123\n{d.resolve()}\n{start}\n39876\n{o}\n")
    if fall == "link":
        datei.rename(o / "beleg")
        datei.symlink_to(o / "beleg")
    cmd = ["postgres", "-D", str(d), "-p", "39876", "-k", str(o),
           "-c", "listen_addresses=", "-c", "fsync=off"]
    if fall == "prozess":
        cmd[0] = "/tmp/anderer"
    if fall == "pfad":
        cmd[2] += "-neu"
    if fall == "port":
        cmd[4] = "39877"
    tabelle = {124 if fall == "pid" else 123: (8 if fall == "vater" else 1, cmd)}
    if fall == "waechter":
        tabelle[987] = (1, ["sh", "-c", "...", "waechter", str(o), "pg_ctl"])
    assert bool(ci._pg_beleg(o, tabelle, alt=True)) == (fall == "verwaist")


@pytest.mark.parametrize("schreibweise", ["aufruf", "aufgeloest", "fremd"])
def test_datenpfad_unter_tmp_alias(ci, schreibweise):
    # macOS: /tmp verweist auf /private/tmp. PostgreSQL schreibt den -D-Pfad
    # dort unverändert in postmaster.pid. Den Alias auch auf Linux nachbilden.
    alias = ci.CI / "tmp"
    alias.symlink_to(ci._PG_ALT, target_is_directory=True)
    o = alias / "agpgabcdefgh"
    d = o / "d"
    d.mkdir(parents=True)
    pfad = {"aufruf": d, "aufgeloest": d.resolve(), "fremd": d.parent / "andere"}[schreibweise]
    (d / "postmaster.pid").write_text(f"123\n{pfad}\n{int(time.time()) - 600}\n39876\n{o}\n")
    cmd = ["postgres", "-D", str(d), "-p", "39876", "-k", str(o),
           "-c", "listen_addresses=", "-c", "fsync=off"]
    assert bool(ci._pg_beleg(o, {123: (1, cmd)}, alt=True)) == (schreibweise != "fremd")


def test_ipcs_zaehlt_alle_benutzer(ci):
    def ausgabe(*cmd):
        if cmd[-1] == "kern.sysv.shmmni":
            return "32\n"
        return "T ID KEY MODE OWNER GROUP\nShared Memory:\nm  12 0x0123 --rw------- a b\nm  98 0x456 --rw------- c d\n"
    ci._pg_ausgabe = ausgabe
    assert ci._frei_original() == 30
    ci._pg_ausgabe = lambda *cmd: "32"
    with pytest.raises(ValueError):
        ci._frei_original()


@pytest.mark.parametrize("name,erlaubt", [("agentos-ci", True), ("agentos-release", True),
                                           ("alex", False), ("root", False), ("mac-ci", False)])
def test_nur_eigener_empfaenger(ci, name, erlaubt):
    konto = SimpleNamespace(pw_name=name, pw_dir=str(ci.CI))
    ci.pwd = SimpleNamespace(getpwuid=lambda uid: konto)
    ci.CI = ci.CI / "ci"
    assert ci._aktiv_original() is erlaubt
    ci.CI = ci.CI / "fremd"
    assert not ci._aktiv_original()


def test_pid_inzwischen_neu_vergeben(ci):
    ci._pg_beleg = lambda o, t, **k: (123, t, 1, 2)
    ci._pg_prozesse = lambda: 2
    ci.os = SimpleNamespace(kill=lambda *a: pytest.fail("neuer Prozess"))
    ci._pg_beenden(None, 1, io.StringIO())


def test_platz_unbekannt(ci):
    ci._pg_frei = lambda: int("ungueltig")
    out = io.StringIO()
    assert _lauf(ci, "open('teststart', 'w').close()", out) == 77
    assert not (ci.CI / "ws/teststart").exists()
    assert "nicht prüfbar" in out.getvalue()


def test_entwicklung_ohne_platzpruefung(ci):
    ci._pg_frei = lambda: pytest.fail("kein Takt")
    with ci.testdatenbanken(ID, False, io.StringIO()):
        assert (ci.CI / "pg" / ID).is_dir()


def test_keine_aktion_fuer_andere_benutzer(ci):
    ci._pg_aktiv = lambda: False
    ci._pg_frei = lambda: pytest.fail("kein Empfänger")
    with ci.testdatenbanken(ID, True, io.StringIO()):
        assert not (ci.CI / "pg").exists()
