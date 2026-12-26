"""#6989: Ein losgeloester Lauf mit `halten` ueberlebt einen Netzaussetzer und endet trotzdem, wenn ihn niemand mehr abholt.

Am 16.12.2026 riss die ssh-Verbindung der Takt-Suite nach 10 min, der Lauf war verloren. Losgeloest haette er ueberlebt, haelt
aber nach einem abgebrochenen Takt Platz und Vorrang bis zum Zeitlimit. Gefahren wird das echte Programm; nur die Fristen sind
im Testprozess kuerzer.
"""
import importlib.machinery
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_studio_ci_abriss_6795 import STUDIO_CI, Umgebung, _lebt, _warten  # noqa: E402

KURZ = ("import importlib.machinery as m, importlib.util as u, sys; l = m.SourceFileLoader('sc', sys.argv[1]); "
        "c = u.module_from_spec(u.spec_from_loader('sc', l)); l.exec_module(c); "
        "c.HALTEN_VON, c.HALTEN_ANFANG_S, c.HALTEN_INTERVALL = 1, {anfang}, 0.1; sys.exit(c.main(sys.argv[2:]) or 0)")


def _ruf(u, *args, anfang=2.0):
    return subprocess.run([sys.executable, "-c", KURZ.format(anfang=anfang), str(STUDIO_CI), *args], env=u.env,
                          capture_output=True, text=True, timeout=60)


def _start(u, *zusatz, schlaf=60, detach="1", anfang=2.0):
    code = (f"import os, time; open(os.path.join({str(u.pids)!r}, str(os.getpid())), 'w').close(); time.sleep({schlaf})")
    r = _ruf(u, "run", "ws1", ".", "none", "60", "5", detach, *zusatz, "--", sys.executable, "-c", code, anfang=anfang)
    return r, r.stdout.strip()


def _stand(u, lauf):
    r = _ruf(u, "status", lauf)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.fixture
def u(tmp_path):
    u = Umgebung(tmp_path)
    yield u
    pid = u.meta().get("pid")
    for x in u.teil_pids() + ([pid] if pid else []):
        try:
            os.kill(x, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def test_wer_nachfragt_haelt_den_lauf_am_leben(u):
    """Doppelt so lang wie die Frist, mit Nachfragen dazwischen."""
    _, lauf = _start(u, "halten=3")
    assert _warten(lambda: len(u.teil_pids()) == 1)
    ende = time.time() + 6
    while time.time() < ende:
        assert _stand(u, lauf)["status"] == "läuft"
        time.sleep(0.5)
    assert all(_lebt(x) for x in u.teil_pids()) and not u.sperre_frei()


@pytest.mark.parametrize("gefragt", [False, True])
def test_ohne_nachfrage_endet_er_und_gibt_den_platz_frei(u, gefragt):
    """Nie gefragt (die Lauf-ID kam nicht an) oder nicht mehr gefragt (Takt abgebrochen)."""
    _, lauf = _start(u, "halten=3")
    assert _warten(lambda: len(u.teil_pids()) == 1)
    if gefragt:
        assert _stand(u, lauf)["status"] == "läuft"
    assert _warten(lambda: u.meta().get("status") == "abgebrochen"), u.log()
    assert _warten(lambda: not any(_lebt(x) for x in u.teil_pids())) and _warten(u.sperre_frei)
    assert u.meta()["rc"] == 143 and "niemand fragt mehr nach diesem Lauf" in u.log() and "Lauf abgebrochen (keine Nachfrage)" in u.log()
    assert not list((u.home / "ci" / "runs").glob("*.halten"))


def test_vor_der_ersten_nachfrage_gilt_die_kurze_frist(u):
    """Sonst hielte ein Start, dessen Antwort verloren ging, den Arbeitsbereich fuer den zweiten Versuch besetzt."""
    _start(u, "halten=600", anfang=1.0)
    assert _warten(lambda: u.meta().get("status") == "abgebrochen"), u.log()


def test_ohne_halten_bleibt_detach_wie_bisher(u):
    _, lauf = _start(u)
    assert _warten(lambda: len(u.teil_pids()) == 1)
    time.sleep(4)
    assert _stand(u, lauf)["status"] == "läuft" and not list((u.home / "ci" / "runs").glob("*.halten"))


def test_fertiger_lauf_nennt_seinen_rc_und_raeumt_die_marke(u):
    _, lauf = _start(u, "halten=30", schlaf=0.2)
    assert _warten(lambda: _stand(u, lauf)["status"] == "fertig")
    assert _stand(u, lauf)["rc"] == 0 and not list((u.home / "ci" / "runs").glob("*.halten"))
    r = _ruf(u, "log", lauf)
    assert r.returncode == 0 and "Ende rc=0" in r.stdout


def test_verschwundener_prozess_gilt_als_verloren(u):
    """Nach einem Neustart von studio stuende der Lauf sonst fuer immer auf „läuft“."""
    _, lauf = _start(u, "halten=600", anfang=600)
    assert _warten(lambda: len(u.teil_pids()) == 1 and u.meta().get("pid"))
    os.kill(u.meta()["pid"], signal.SIGKILL)
    assert _warten(lambda: _stand(u, lauf)["status"] == "verloren")


@pytest.mark.parametrize("zusatz,detach,grund", [
    (["halten=0"], "1", "halten="), (["halten=1801"], "1", "halten="), (["halten=abc"], "1", "halten="),
    (["halten=60"], "0", "nur mit --detach"), (["halten=60", "teile=2"], "1", "Argumente"), (["teile=99", "halten=60"], "1", "teile=")])
def test_ungueltige_angaben_starten_nichts(u, zusatz, detach, grund):
    r, _ = _start(u, *zusatz, detach=detach)
    assert r.returncode == 2 and grund in r.stderr + r.stdout and not u.meta() and not u.teil_pids()


def test_client_reicht_halten_weiter(tmp_path, monkeypatch):
    lader = importlib.machinery.SourceFileLoader("studio_test_6989", str(STUDIO_CI.parent / "studio-test"))
    st = importlib.util.module_from_spec(importlib.util.spec_from_loader("studio_test_6989", lader))
    lader.exec_module(st)
    gesehen = []
    monkeypatch.setattr(st, "pausiert", lambda: None)
    monkeypatch.setattr(st, "gesperrt", lambda: None)
    monkeypatch.setattr(st, "LOGDIR", tmp_path / "log")
    monkeypatch.setattr(st, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(st, "abgleich_dir", lambda *a: None)
    monkeypatch.setattr(st, "sync", lambda *a, **k: (0, 0.1))
    monkeypatch.setattr(st, "ssh", lambda args, **k: gesehen.append(args) or subprocess.CompletedProcess(args, 0, "20261216-010203-abcdef\n", ""))
    (tmp_path / ".devops").mkdir()
    (tmp_path / ".devops" / "studio-test.conf").write_text("TEST_CMD=true\nTEST_SETUP=none\nTEST_DIR=.\n")
    monkeypatch.setattr(sys, "argv", ["studio-test", "--detach", "--halten", "900", "--teile", "6", "--", "-q"])
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/home/alex/.cloud-api-bots/Storage")
    assert st.main() == 0
    assert " 1 teile=6 halten=900 von=Storage -- true -q" in gesehen[-1][0]      # von: #8759
    monkeypatch.setattr(sys, "argv", ["studio-test", "--halten", "900"])
    with pytest.raises(SystemExit) as e:
        st.main()
    assert "nur mit --detach" in str(e.value)
