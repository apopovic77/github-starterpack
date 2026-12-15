"""#6836: Platzwahl vor dem Abgleich, kein doppelter Start, Mac nur unter der gemeinsamen Bausperre."""
import fcntl
import io
import os
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_kurzlauf_6836 import _befehl, _meta, server  # noqa: F401
from test_studio_ci_vorrang_6518 import _halten
from test_takt_grenze_6781 import client  # noqa: F401


@pytest.fixture
def weg(client, monkeypatch):
    m = client
    monkeypatch.setattr(m.sys, "platform", "linux")
    monkeypatch.setenv("STUDIO_TEST_MAC", "1")
    monkeypatch.delenv("STUDIO_TEST_HOST", raising=False)
    studio = m.HOST
    stand = SimpleNamespace(antwort={studio: "studio-belegt", "mac-ci": "mac-frei"},
                            ziele=[], abgleich=[], lokal=[], rc=0, aufrufe=[])

    def ssh(args, host=studio, **kw):
        stand.aufrufe.append((host, args))
        if args[:2] == ["studio-ci", "angebot"]:
            a = stand.antwort[host]
            return subprocess.CompletedProcess(args, a if type(a) is int else 0, stdout=str(a), stderr="")
        if len(args) == 1:
            stand.ziele.append((host, shlex.split(args[0])))
        return subprocess.CompletedProcess(args, stand.rc, stdout="20261215-121212-abcdef\n", stderr="")

    def sync(root, ws, trocken, extra, host=studio):
        stand.abgleich.append((host, ws))
        return 0, 0.1

    def starten(args, **kw):
        stand.ziele.append((args[-2], shlex.split(args[-1])))
        return SimpleNamespace(stdout=io.BytesIO(b"Testlauf\n"), wait=lambda: stand.rc)

    vorher = m.load_conf

    def konfiguration(root, over):
        return dict(vorher(root, over), kurz=over.get("TEST_KURZ") == "1", streng=over.get("TEST_STRENG") == "1")

    def rufen(*args):
        monkeypatch.setattr(sys, "argv", ["studio-test", *args])
        return m.main()

    monkeypatch.setattr(m, "ssh", ssh)
    monkeypatch.setattr(m, "sync", sync)
    monkeypatch.setattr(m, "load_conf", konfiguration)
    monkeypatch.setattr(m, "run_local", lambda *a: stand.lokal.append(a) or 42)
    monkeypatch.setattr(subprocess, "Popen", starten)
    stand.start = rufen
    stand.studio = studio
    return stand


@pytest.mark.parametrize("kurz", [False, True])
@pytest.mark.parametrize("erste", ["studio-frei", "studio-belegt", 255, "aus", 2, "studio-belegt\nweiter"])
def test_wahl_vor_abgleich(weg, kurz, erste):
    weg.antwort[weg.studio] = erste
    assert weg.start("--kurz" if kurz else "--normal", "--detach") == 0
    mac = erste in ("studio-belegt", 255)
    ziel = "mac-ci" if mac else weg.studio
    assert len(weg.abgleich) == len(weg.ziele) == 1 and not weg.lokal
    assert weg.abgleich[0][0] == weg.ziele[0][0] == ziel
    cmd = weg.ziele[0][1]
    assert cmd[1] == ("mac-" if mac else "") + ("kurz" if kurz else "run")
    assert cmd[2] == weg.abgleich[0][1]
    assert cmd[5] == ("300" if kurz else "1800")
    assert [a[0] for a in weg.aufrufe[:-1]] == [weg.studio] + (["mac-ci"] if mac else [])


@pytest.mark.parametrize("antwort", ["mac-belegt", "frei", "mac-frei\n?", 255])
def test_keine_zusage(weg, antwort):
    weg.antwort["mac-ci"] = antwort
    assert weg.start() == 42
    assert len(weg.lokal) == 1 and not weg.abgleich and not weg.ziele
    assert weg.start("--kurz") == 0 and len(weg.lokal) == 1
    assert weg.ziele[0][0] == weg.studio


@pytest.mark.parametrize("wegart", ["sperre", "aus", "streng", "ziel", "lokal", "trocken"])
def test_keine_umleitung(weg, wegart, client, monkeypatch):
    if wegart == "sperre":
        monkeypatch.setattr(client, "gesperrt", lambda: "gesperrt")
    if wegart == "aus":
        monkeypatch.setenv("STUDIO_TEST_MAC", "0")
    if wegart == "ziel":
        monkeypatch.setenv("STUDIO_TEST_HOST", "eigen")
    args = {"streng": ["--streng"], "lokal": ["--local"], "trocken": ["--dry-run"]}.get(wegart, [])
    assert weg.start(*args) == (42 if wegart in ("lokal", "sperre") else 0)
    assert not weg.aufrufe and all(z[0] == weg.studio for z in weg.ziele)


@pytest.mark.parametrize("rc", [75, 124, 255])
@pytest.mark.parametrize("erste", ["studio-frei", "studio-belegt"])
def test_nach_start_nie_nochmal(weg, rc, erste):
    weg.rc = rc
    weg.antwort[weg.studio] = erste
    assert weg.start() == rc
    assert len(weg.ziele) == 1 and not weg.lokal


def test_hintergrund_und_status(weg, capsys, monkeypatch):
    for _ in range(2):
        assert weg.start("--detach") == 0
        kennung = capsys.readouterr().out.strip()
        assert kennung == "mac-20261215-121212-abcdef"
    assert weg.abgleich[0] != weg.abgleich[1]
    monkeypatch.setenv("STUDIO_TEST_MAC", "0")
    for art in ("status", "log"):
        assert weg.start(art, kennung) == 0
        assert weg.aufrufe[-1] == ("mac-ci", ["studio-ci", art, kennung[4:]])


def test_takt_und_kurzplatz(server, capsys):
    with _halten(server, fcntl.LOCK_SH):
        assert server.main(["angebot", "run"], from_gate=True) == 0
        assert capsys.readouterr().out == "studio-belegt\n"
        assert server.main(["angebot", "kurz"], from_gate=True) == 0
        assert capsys.readouterr().out == "studio-frei\n"
        with open(server.SLOTS / "kurz.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            assert server.main(["angebot", "kurz"], from_gate=True) == 0
            assert capsys.readouterr().out == "studio-belegt\n"


@pytest.fixture
def mac(server, tmp_path, monkeypatch):
    # Nur die Bausperre und die Last sind Ersatz. Sonst echte Aufteilung, Einrichtung und Prozesse.
    schwer = tmp_path / "schwer"
    (tmp_path / "schwer.lock").touch()
    (tmp_path / "status").write_text("frei\n")
    schwer.write_text(f"""#!{sys.executable}
import os, sys
from pathlib import Path
ordner = Path(os.environ["AGENTOS_SCHWER_ORDNER"])
if sys.argv[1:] == ["--status"]:
    print((ordner / "status").read_text(), end="")
    sys.exit(0)
assert sys.argv[1:6] == ["--name", "studio-test:labor", "--warten", "0", "--"]
cmd = sys.argv[6:]
(ordner / "gestartet").write_text(" ".join(cmd))
# Den Lastwert auch im neuen Prozess kontrollieren, unabhängig vom Testrechner.
i = cmd.index("_mac")
cmd[i-1:i] = ["-c", "import os,runpy,sys; os.getloadavg=lambda:(" + (ordner / "last").read_text() + ",0,0); sys.argv.pop(0); runpy.run_path(sys.argv[0],run_name='__main__')", cmd[i-1]]
os.execvp(cmd[0],cmd)
""")
    schwer.chmod(0o700)
    (tmp_path / "last").write_text("6")
    monkeypatch.setenv("STUDIO_CI_ROLLE", "mac")
    monkeypatch.setenv("STUDIO_CI_SCHWER", str(schwer))
    monkeypatch.setenv("AGENTOS_SCHWER_ORDNER", str(tmp_path))
    monkeypatch.setattr(os, "getloadavg", lambda: (6, 4, 3))
    return server


@pytest.mark.parametrize("art", ["run", "kurz"])
def test_unter_bausperre(mac, tmp_path, art):
    code = "import sys; print(' '.join(sys.argv[1:]))"
    assert mac.main(["mac-" + art, *_befehl(8, code)[1:]], from_gate=True) == 0
    assert _meta(mac)["ort"] == "mac" and _meta(mac)["teile"] == 4
    protokoll = (tmp_path / "gestartet").read_text()
    assert "nice -n 19" in protokoll
    if sys.platform == "darwin":
        assert "taskpolicy -b" in protokoll
    assert sorted(x for p in mac.RUNS.glob("*.teil*.log") for x in p.read_text().split()) == [
        f"tests/test_{i}.py" for i in range(9)]


@pytest.mark.parametrize("art,angefordert,frist", [
    ("run", 1800, 600), ("run", 45, 45), ("kurz", 1800, 300),
])
def test_mac_zeitlimit_beim_start(mac, monkeypatch, art, angefordert, frist):
    aufrufe = []

    def erfassen(run_id, meta, root, workdir, setup, command, timeout, wait_max, out, teile):
        aufrufe.append((timeout, wait_max))
        return 0

    monkeypatch.setattr(mac, "execute", erfassen)
    assert mac.main(["mac-" + art, *_befehl(zeit=angefordert)[1:]], from_gate=True) == 0
    assert aufrufe == [(frist, 0)]


def test_mac_zeitlimit_beendet_schon_die_einrichtung(mac, monkeypatch, tmp_path):
    einrichtung = tmp_path / "einrichten.py"
    einrichtung.write_text(f"""import runpy, sys, time
from pathlib import Path
run = runpy.run_path({mac.__file__!r})['main']
def warten(*args, **kwargs):
    Path("eingerichtet").touch()
    time.sleep(20)
    return {{}}
run.__globals__['prepare_python'] = warten
sys.exit(run(sys.argv[1:]))
""")
    monkeypatch.setattr(mac, "__file__", str(einrichtung))
    monkeypatch.setattr(mac, "MAC_TIMEOUT", 2)
    args = _befehl(zeit=1800)
    args[3] = "python"
    assert mac.main(["mac-run", *args[1:]], from_gate=True) == 124
    assert (mac.WS / "labor" / "eingerichtet").exists()
    assert _meta(mac)["timeout"] == 2


@pytest.mark.parametrize("fall", ["last", "fehler", "belegt", "vorrang", "pfad", "sperre"])
def test_mac_nimmt_nichts(mac, tmp_path, monkeypatch, capsys, fall):
    if fall == "last":
        monkeypatch.setattr(os, "getloadavg", lambda: (6.01, 4, 3))
    if fall == "fehler":
        def fehler():
            raise OSError("Last fehlt")
        monkeypatch.setattr(os, "getloadavg", fehler)
    if fall == "belegt":
        (tmp_path / "status").write_text("belegt\n")
    if fall == "vorrang":
        (tmp_path / "status").write_text("frei\nvorrang wartet: bau\n")
    if fall == "pfad":
        monkeypatch.delenv("AGENTOS_SCHWER_ORDNER")
    if fall == "sperre":
        (tmp_path / "schwer.lock").unlink()
    assert mac.main(["angebot", "run"], from_gate=True) == 0
    assert capsys.readouterr().out == "mac-belegt\n"
    with pytest.raises(SystemExit) as exc:
        mac.main(["mac-run", *_befehl()[1:]], from_gate=True)
    assert exc.value.code == 75
    assert not list(mac.RUNS.glob("*.json")) and not (tmp_path / "gestartet").exists()


def test_last_nach_sperre(mac, tmp_path):
    (tmp_path / "last").write_text("7")
    assert mac.main(["mac-kurz", *_befehl()[1:]], from_gate=True) == 75
    assert (tmp_path / "gestartet").exists() and _meta(mac)["rc"] == 75


@pytest.mark.parametrize("rolle,cmd", [("mac", "run"), ("mac", "kurz"), ("entwicklung", "mac-run"), ("takt", "mac-kurz")])
def test_falscher_empfaenger(server, monkeypatch, rolle, cmd):
    monkeypatch.setenv("STUDIO_CI_ROLLE", rolle)
    with pytest.raises(SystemExit) as exc:
        server.main([cmd, *_befehl()[1:]], from_gate=True)
    assert exc.value.code == 75
    assert not list(server.RUNS.glob("*.json"))
