"""#6836: eigener Kurzplatz, echte Sperren und Prozesse, ohne SSH oder Dienst."""
import fcntl
import io
import json
import os
import runpy
import shlex
import signal
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path

import pytest

from test_studio_ci_vorrang_6518 import _halten, _laden
from test_takt_grenze_6781 import client  # noqa: F401


@pytest.fixture
def server(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("STUDIO_CI_KURZ", "1")
    monkeypatch.delenv("STUDIO_CI_ROLLE", raising=False)
    ci = _laden()
    ci.VORRANG_DATEI = tmp_path / "geteilt" / "takt.lock"
    ci.MAX_SLOTS = 3
    ci.ensure_dirs()
    (ci.WS / "labor" / "tests").mkdir(parents=True)
    for i in range(9):
        (ci.WS / "labor" / "tests" / f"test_{i}.py").touch()
    return ci


def _befehl(teile=1, code="print('ok')", zeit=999):
    return ["kurz", "labor", ".", "none", str(zeit), "3", "0", f"teile={teile}",
            "--", sys.executable, "-c", code]


def _meta(ci):
    datei, = ci.RUNS.glob("*.json")
    return json.loads(datei.read_text())


def test_takt_und_drei_volle_plaetze(server):
    ci = server
    with ExitStack() as stack:
        stack.enter_context(_halten(ci, fcntl.LOCK_SH))
        for i in range(1, 4):
            fh = stack.enter_context(open(ci.SLOTS / f"{i}.lock", "w"))
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        start = time.monotonic()
        assert ci.main(_befehl(), from_gate=True) == 0
        assert time.monotonic() - start < 10
        with pytest.raises(SystemExit) as exc:
            ci.main(["run", *_befehl()[1:]], from_gate=True)
        assert exc.value.code == 75
        assert _meta(ci)["timeout"] == 300
        assert _meta(ci)["rc"] == 0


def test_vier_teile_alle_dateien(server):
    assert server.main(_befehl(8, "import sys; print(' '.join(sys.argv[1:]))")) == 0
    logs = list(server.RUNS.glob("*.teil*.log"))
    assert _meta(server)["teile"] == len(logs) == 4
    assert sorted(x for p in logs for x in p.read_text().split()) == [f"tests/test_{i}.py" for i in range(9)]


def test_teilfehler(server):
    assert server.main(_befehl(4, "import os; exit(17 if os.environ['STUDIO_TEIL']=='2' else 0)")) == 17
    assert _meta(server)["rc"] == 17


def test_zweiter_kurzlauf_wartet_nur_auf_kurzplatz(server, monkeypatch):
    ci = server
    with open(ci.SLOTS / "kurz.lock", "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        gewartet = []
        def frei(_):
            gewartet.append(True)
            fcntl.flock(fh, fcntl.LOCK_UN)
        monkeypatch.setattr(ci.time, "sleep", frei)
        aus = sys.stdout
        normal, platz, _ = ci.take_slot(aus, 0)
        normal.close()
        assert platz == 1 and not gewartet
        kurz, platz, _ = ci.take_slot(aus, 3, kurz=True)
        kurz.close()
        assert platz == "kurz" and gewartet == [True]


@pytest.mark.parametrize("fall", ["vorgabe", "aus", "takt"])
def test_kein_zugriff(server, monkeypatch, fall):
    if fall == "vorgabe":
        monkeypatch.delenv("STUDIO_CI_KURZ")
    elif fall == "aus":
        monkeypatch.setenv("STUDIO_CI_KURZ", "0")
    else:
        monkeypatch.setenv("STUDIO_CI_ROLLE", "takt")
    with pytest.raises(SystemExit) as exc:
        server.main(_befehl(), from_gate=True)
    assert exc.value.code == 75 and not list(server.RUNS.glob("*.json"))


def test_privater_aufruf_ist_kein_gate_befehl(server, monkeypatch, capsys):
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "studio-ci _kurz lauf")
    monkeypatch.setattr(server, "ungesund", lambda: None)
    with pytest.raises(SystemExit) as exc:
        server.main(["gate"])
    assert exc.value.code == 2 and "unbekannt: _kurz" in capsys.readouterr().err


@pytest.mark.parametrize("grund", ["abbruch", "zeitgrenze", "haengt"])
def test_belegen_vor_dem_abholen(server, monkeypatch, grund):
    """Sowohl ein Signal mitten in Popen als auch der Fristablauf erreichen das noch eigene Kind."""
    ci = server
    ereignisse = []
    pid = 314159
    tabelle = [(pid, os.getpid(), pid, 1), (pid + 1, pid, pid + 1, 1),
               (pid + 2, 1, pid + 2, 1)]
    belegen = getattr(ci, "lauf_belegen", None)

    def zuordnung(zeilen, wurzeln):
        assert kind.returncode is None and wurzeln == {pid}
        ereignisse.append("belegt")
        return belegen(zeilen, wurzeln)

    class Kind:
        returncode = None
        stdout = io.BytesIO()

        def wait(self, timeout=None):
            assert timeout is not None
            if "belegt" not in ereignisse:
                raise subprocess.TimeoutExpired("kurz", timeout)
            ereignisse.append("abholen")
            if grund == "haengt":
                raise subprocess.TimeoutExpired("kurz", timeout)
            self.returncode = -9
            return self.returncode

        def poll(self):
            return self.returncode

    kind = Kind()
    kind.pid = pid

    def starten(cmd, **kw):
        assert "_kurz" in cmd and kw["start_new_session"]
        if grund == "abbruch":
            ci._abbruch_signal(signal.SIGTERM, None)
        return kind

    monkeypatch.setattr(ci.subprocess, "Popen", starten)
    monkeypatch.setattr(ci, "ps_tabelle", lambda: tabelle)
    monkeypatch.setattr(ci, "lauf_belegen", zuordnung, raising=False)
    monkeypatch.setattr(ci.os, "killpg", lambda p, sig: ereignisse.append(("gruppe", p, sig)))
    monkeypatch.setattr(ci.os, "kill", lambda p, sig: ereignisse.append(("kind", p, sig)))
    monkeypatch.setattr(ci, "TERM_WARTEN_S", 0.1, raising=False)
    monkeypatch.setattr(ci, "_kind_beendet", lambda p: True, raising=False)
    monkeypatch.setattr(ci, "_lebt", lambda p: False)
    monkeypatch.setattr(ci.SpeicherWaechter, "start", lambda self: self)
    monkeypatch.setattr(ci.SpeicherWaechter, "stop", lambda self: None)
    root = ci.WS / "labor"
    lauf = "20261215-110000-aabbcc"
    ausgabe = io.StringIO()

    def ausfuehren():
        return ci.execute(lauf, {"kurz": True}, root, root, "none", ["test"], 1, 0, ausgabe)

    if grund == "abbruch":
        assert ausfuehren() == 143
        assert _meta(ci)["status"] == "abgebrochen"
        signale = [signal.SIGTERM, signal.SIGKILL]
    else:
        assert ausfuehren() == 124
        assert _meta(ci)["rc"] == 124
        assert ("endet nicht" in ausgabe.getvalue()) == (grund == "haengt")
        signale = [signal.SIGKILL]
    erwartet = []
    for sig in signale:
        erwartet.extend(["belegt", ("gruppe", pid, sig), ("kind", pid + 1, sig)])
    assert ereignisse == erwartet + ["abholen"]
    platz, _, _ = ci.take_slot(ausgabe, 0, kurz=True)
    platz.close()


def test_hintergrund(server, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    assert server.mit_vorrang(["cmd"], kurz=True) == [
        "/usr/sbin/taskpolicy", "-b", "/usr/bin/nice", "-n", "19", "cmd"]


@pytest.mark.parametrize("teile", [1, 4])
def test_zeit_abgelaufen(server, teile):
    ci = server
    ci.KURZ_TIMEOUT = 2
    code = """import os, signal, subprocess, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'], start_new_session=True)
Path('pid-' + str(os.getpid())).write_text(str(p.pid))
time.sleep(20)
"""
    assert ci.main(_befehl(teile, code)) == 124
    meta = _meta(ci)
    assert meta["rc"] == 124 and meta["status"] == "fertig"
    assert "--normal" in (ci.RUNS / (meta["id"] + ".log")).read_text()
    assert not (ci.CI / "tmp" / meta["id"]).exists()
    pids = list((ci.WS / "labor").glob("pid-*"))
    assert len(pids) == teile
    for pfad in pids:
        for pid in (pfad.name[4:], pfad.read_text()):
            status = subprocess.run(["ps", "-o", "stat=", "-p", pid], capture_output=True, text=True)
            assert not status.stdout.strip() or status.stdout.strip().startswith("Z")
    fh, _, _ = ci.take_slot(sys.stdout, 0, kurz=True)
    fh.close()


@pytest.mark.parametrize("option,konfig,art,frist,teile", [
    (["--kurz"], "0", "kurz", "300", 4),
    ([], "1", "kurz", "300", 4),
    (["--kurz", "--timeout", "45", "--teile", "2"], "0", "kurz", "45", 2),
    (["--normal"], "1", "run", "1800", 8),
    ([], "0", "run", "1800", 8),
])
def test_client_kurz(client, tmp_path, monkeypatch, option, konfig, art, frist, teile):
    conf = tmp_path / ".devops" / "studio-test.conf"
    conf.parent.mkdir()
    conf.write_text(f"TEST_CMD=python\nTEST_TEILE=8\nTEST_KURZ={konfig}\n")
    monkeypatch.setattr(client, "load_conf", runpy.run_path(client.__file__)["load_conf"])
    sent = []
    def ssh(args, **kwargs):
        sent.append(shlex.split(args[0]))
        return subprocess.CompletedProcess(args, 0, stdout="test")
    monkeypatch.setattr(client, "ssh", ssh)
    monkeypatch.setattr(sys, "argv", ["studio-test", "--detach", *option])
    assert client.main() == 0
    assert sent[0][1] == art
    assert sent[0][5:9] == [frist, "600", "1", f"teile={teile}"]


@pytest.mark.parametrize("rc", [75, 255])
def test_kein_lokaler_ersatz(client, monkeypatch, rc):
    monkeypatch.setattr(client, "run_local", lambda *_: pytest.fail("lokaler Lauf"))
    assert client.fallback(None, {"kurz": True}, [], 60, rc, "Labor") == rc



def test_einrichtung_zaehlt_mit(server, monkeypatch, tmp_path):
    """Echte Prozessgrenze, nur die Einrichtung durch eine blockierende Attrappe ersetzt."""
    wrapper = tmp_path / "einrichtung.py"
    wrapper.write_text(f"""import runpy, sys, time
from pathlib import Path
run = runpy.run_path({server.__file__!r})['main']
def warten(*args, **kwargs):
    Path("eingerichtet").touch()
    time.sleep(20)
    return {{}}
run.__globals__['prepare_python'] = warten
sys.exit(run(sys.argv[1:]))
""")
    monkeypatch.setattr(server, "__file__", str(wrapper))
    args = _befehl(zeit=2)
    args[3] = "python"
    assert server.main(args) == 124
    assert (server.WS / "labor" / "eingerichtet").exists()
    assert _meta(server)["timeout"] == 2


def test_keine_zeit_keine_anlage(server):
    with pytest.raises(SystemExit) as exc:
        server.main(_befehl(zeit=0))
    assert exc.value.code == 2 and not list(server.RUNS.glob("*.json"))


def test_kurz_und_lokal(client, monkeypatch):
    monkeypatch.setattr(client, "run_local", lambda *_: pytest.fail("lokaler Lauf"))
    monkeypatch.setattr(sys, "argv", ["studio-test", "--local", "--kurz"])
    with pytest.raises(SystemExit, match="--local"):
        client.main()
