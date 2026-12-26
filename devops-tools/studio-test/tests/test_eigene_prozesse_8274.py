"""#8274: Lokale Läufe am Kern sehen und treffen nur ihre eigenen Prozesse.

Am 23.12.2026 beendete ein Test mit der echten Prozessliste den tmux-Server aller Agenten und die älteren Dienste von
alex. Ziel jedes Signals hier ist eine Attrappe, die der Test selbst startet. Kein `kill -1` und kein `pkill`, auch nicht
"zum Beweis": Wäre die Abschottung kaputt, träfe es den Rechner.
"""
import importlib.machinery
import importlib.util
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent


def _laden(name, pfad):
    l = importlib.machinery.SourceFileLoader(name, str(pfad))
    s = importlib.util.spec_from_loader(name, l)
    m = importlib.util.module_from_spec(s)
    l.exec_module(m)
    return m


st = _laden("studio_test_prozesse_8274", HIER / "studio-test")
_7325 = _laden("schutz_7325", Path(__file__).with_name("test_datenordner_schutz_7325.py"))
pytestmark = _7325.linux_ns


def _lauf(*befehl, **kw):
    return subprocess.run(st.abschotten(list(befehl), []), capture_output=True, text=True, timeout=60, **kw)


@pytest.fixture
def fremd():
    p = subprocess.Popen(["sleep", "60"])
    yield p
    p.kill()
    p.wait()


def test_fremder_prozess_ist_unsichtbar_und_nicht_zu_treffen(fremd):
    skript = ('import os, sys; p = int(sys.argv[1]); print(os.path.exists(f"/proc/{p}"));'
              'print(sum(n.isdigit() for n in os.listdir("/proc")) < 10)\n'
              'try:\n  os.kill(p, 0); print("getroffen")\nexcept ProcessLookupError:\n  print("fehlt")')
    r = _lauf(sys.executable, "-c", skript, str(fremd.pid))
    assert r.stdout.split() == ["False", "True", "fehlt"], r.stderr
    assert fremd.poll() is None


@pytest.mark.parametrize("befehl, rc", [(["true"], 0), (["sh", "-c", "exit 7"], 7), (["sh", "-c", "kill -9 $$"], 137),
                                        (["gibt-es-nicht-8274"], 127)])
def test_exit_wird_weitergegeben(befehl, rc):
    assert _lauf(*befehl).returncode == rc


def test_verwaistes_kind_wird_weggeraeumt():
    """Ohne Prozess 1, der wartet, bliebe es als Zombie stehen, und os.kill(pid, 0) hielte es für lebend."""
    skript = ('import os, subprocess, sys, time\n'
              'p = int(subprocess.run(["sh", "-c", "sleep 0.3 & echo $!"], stdout=subprocess.PIPE).stdout)\n'
              'ende = time.monotonic() + 10\n'
              'while time.monotonic() < ende:\n'
              '    try:\n        os.kill(p, 0)\n    except ProcessLookupError:\n        print("weg"); sys.exit(0)\n'
              '    time.sleep(0.05)\n'
              'print("steht noch")')
    assert _lauf(sys.executable, "-c", skript.replace('sleep 0.3 &', 'sleep 0.3 >/dev/null &')).stdout.strip() == "weg"


def test_signale_wie_gewohnt_und_eingabe_geht_durch():
    skript = ('import signal, sys; print(signal.getsignal(signal.SIGINT) is signal.default_int_handler);'
              'print(open("/proc/self/status").read().split("SigIgn:")[1].split()[0]); print(sys.stdin.read())')
    r = _lauf(sys.executable, "-c", skript, input="hallo")
    ignoriert = int(r.stdout.split()[1], 16)
    assert r.stdout.split()[0] == "True" and r.stdout.split()[2] == "hallo", r.stderr
    direkt = subprocess.run([sys.executable, "-c", skript], capture_output=True, text=True, input="x").stdout.split()
    assert ignoriert == int(direkt[1], 16)


def test_abbruch_von_aussen_beendet_den_ganzen_lauf(tmp_path):
    """Endet studio-test, bleibt kein Test verwaist weiterlaufen."""
    merk = tmp_path / "schlag"
    p = subprocess.Popen(st.abschotten(["sh", "-c", f'while :; do date +%s%N > "{merk}"; sleep 0.05; done'], []))
    ende = time.monotonic() + 10
    while not merk.exists() and time.monotonic() < ende:
        time.sleep(0.05)
    assert merk.exists()
    p.send_signal(signal.SIGKILL)
    p.wait()
    time.sleep(0.5)
    stand = merk.read_text()
    time.sleep(0.5)
    assert merk.read_text() == stand
