"""#4758 (Cloud ae955d7c, 02.12.2026): Schutz für studio nach dem Hänger vom 02.12.

a) studio-ci prüft vor jedem Befehl, ob die Platten antworten, und lehnt sonst mit rc 255 ab (wie nicht erreichbar).
b) Normale Läufe starten mit Utility-QoS und nice. Der Kurzplatz hat Hintergrund-QoS.
c) studio-test kennt eine Sperrdatei am Kern: Läufe rechnen dann sofort auf arkserver, ping endet mit 255.
"""
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

HIER = Path(__file__).resolve().parent.parent


def _lade(name, datei):
    lo = importlib.machinery.SourceFileLoader(name, str(HIER / datei))
    sp = importlib.util.spec_from_loader(name, lo)
    m = importlib.util.module_from_spec(sp)
    lo.exec_module(m)
    return m


ci = _lade("studio_ci_4758", "studio-ci")
st = _lade("studio_test_4758", "studio-test")


# --------------------------------------------------------------------------- a) Gesundheitsprobe

@pytest.fixture
def gesund(monkeypatch, tmp_path):
    monkeypatch.setattr(ci, "CI", tmp_path)
    monkeypatch.setattr(ci, "GESUND_TIMEOUT_S", 0.5)
    monkeypatch.setattr(ci, "GESUND_PROBEN", [["/usr/bin/true"]])
    monkeypatch.setattr(ci, "PS_U", ["/bin/sh", "-c", "printf '1 S\\n2 R\\n3 S\\n'"])
    monkeypatch.setattr(ci, "U_GRENZE", 2)


def test_alles_gut(gesund):
    assert ci.ungesund() is None


def test_haengende_probe_wird_nach_zeitgrenze_gemeldet(gesund, monkeypatch):
    monkeypatch.setattr(ci, "GESUND_PROBEN", [["/bin/sleep", "10"]])
    t0 = time.time()
    grund = ci.ungesund()
    assert "antwortet nicht" in grund and time.time() - t0 < 3


def test_fehlschlagende_probe(gesund, monkeypatch):
    monkeypatch.setattr(ci, "GESUND_PROBEN", [["/usr/bin/false"]])
    assert "rc=1" in ci.ungesund()


def test_zu_viele_prozesse_in_U(gesund, monkeypatch):
    monkeypatch.setattr(ci, "PS_U", ["/bin/sh", "-c", "printf '1 U\\n2 U+\\n3 S\\n'"])
    monkeypatch.setattr(ci, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda s: None))
    assert "2 Prozesse im Zustand U" in ci.ungesund()


def test_ein_prozess_in_U_unter_der_grenze(gesund, monkeypatch):
    monkeypatch.setattr(ci, "PS_U", ["/bin/sh", "-c", "printf '1 U\\n2 S\\n'"])
    assert ci.ungesund() is None


@pytest.mark.parametrize("folge, gesperrt", [
    (["1 2 3 4 4"], False),                            # PIDs zählen, keine doppelten Zeilen
    (["1 2 3 4 5", "6 7 8 9 10"], False),             # zwei Spitzen, andere Prozesse
    (["1 2 3 4 5 6", "2 3 4 5 6 7", "1 3 4 5 6 7"], False),  # paarweise fünf, gemeinsam vier
    (["1 2 3 4 5", "5 4 3 2 1", "1 2 3 4"], False),
    (["1 2 3 4 5 6", "5 4 3 2 1", "1 2 3 4 5 7"], True),
])
def test_gate_prueft_dieselben_prozesse(monkeypatch, folge, gesperrt, capsys):
    """#8720: die ganze Entscheidung im Gate, mit echten Spalten und wechselnden Zusätzen."""
    messungen, pausen, gestartet = [], [], []

    def probe(cmd, mit_ausgabe=False, **kwargs):
        if cmd != ci.PS_U:
            return True, "", ""
        pids = folge[len(messungen)].split()
        messungen.append(cmd)
        status = ("U", "UNs", "U+")[len(messungen) - 1]
        return True, "   97 Ss\n" + "".join(f" {pid} {status}  \n" for pid in pids), ""

    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "studio-ci ping")
    monkeypatch.setattr(ci, "_probe", probe)
    monkeypatch.setattr(ci, "time", SimpleNamespace(monotonic=time.monotonic, sleep=pausen.append))
    monkeypatch.setattr(ci, "main", lambda *a, **k: gestartet.append(True))
    with pytest.raises(SystemExit) as e:
        ci.gate()
    assert e.value.code == (255 if gesperrt else 0)
    assert gestartet == ([] if gesperrt else [True])
    assert messungen == [["/bin/ps", "-axo", "pid=,stat="]] * len(folge)
    assert pausen == [2] * (len(folge) - 1)
    if gesperrt:
        assert "5 Prozesse im Zustand U" in capsys.readouterr().err


@pytest.mark.parametrize("daten", ["", "  ", "U", "123", "fehlt U", "1 Ss\n2 UNs\n?"])
def test_unlesbare_prozessliste_sperrt(gesund, monkeypatch, daten):
    monkeypatch.setattr(ci, "PS_U", ["/usr/bin/printf", "%s", daten])
    assert "ps" in (ci.ungesund() or "")


def test_fehler_beim_nachmessen_sperrt(monkeypatch):
    antworten = iter([(True, "1 U\n2 U\n3 U\n4 U\n5 U\n", ""), (False, "", "ps rc=1")])
    monkeypatch.setattr(ci, "_probe", lambda cmd, **kw: next(antworten) if cmd == ci.PS_U else (True, "", ""))
    monkeypatch.setattr(ci, "time", SimpleNamespace(monotonic=time.monotonic, sleep=lambda s: None))
    assert ci.ungesund() == "ps rc=1"


def test_nachmessen_bleibt_in_der_frist(monkeypatch):
    uhr = [0.0]
    pausen = []

    def probe(cmd, **kwargs):
        uhr[0] += 2.5
        return True, "1 U\n2 U\n3 U\n4 U\n5 U\n", ""

    monkeypatch.setattr(ci, "_probe", probe)
    monkeypatch.setattr(ci, "time", SimpleNamespace(monotonic=lambda: uhr[0], sleep=pausen.append))
    assert "Zeitgrenze" in ci.ungesund()
    assert not pausen


def test_letztes_ps_erhaelt_nur_die_restzeit(monkeypatch):
    """Die letzte Antwort kommt genau an der Grenze. Auch ein leerer U-Stand darf dann nicht freigeben."""
    zeiten = []
    uhr = [0.0]

    def weiter(s):
        uhr[0] += s

    def lesen(timeout):
        zeiten.append(timeout)
        weiter(1)
        return (b"1 S" if len(zeiten) == 5 else b"1 U\n2 U\n3 U\n4 U\n5 U"), None

    monkeypatch.setattr(ci, "time", SimpleNamespace(monotonic=lambda: uhr[0], sleep=weiter))
    monkeypatch.setattr(ci.subprocess, "Popen", lambda *a, **k: SimpleNamespace(communicate=lesen, returncode=0))
    assert "Zeitgrenze" in ci.ungesund()
    assert zeiten == [3, 3, 3, 3, 1]


def test_probe_setzt_das_heimverzeichnis_ein(gesund, monkeypatch, tmp_path):
    monkeypatch.setattr(ci, "HOME", tmp_path)
    monkeypatch.setattr(ci, "GESUND_PROBEN", [["/bin/test", "-d", "{HOME}"]])
    assert ci.ungesund() is None
    monkeypatch.setattr(ci, "HOME", tmp_path / "fehlt")
    assert "rc=1" in ci.ungesund()


def test_proben_ohne_bsd_optionen_und_mit_vorhandenem_mount():
    # M1: stat -f "%N" kennt GNU-stat nicht, mount liegt unter Linux in /bin.
    assert ci.GESUND_PROBEN[0] == ["/usr/bin/stat", "{HOME}"]
    assert ci.GESUND_PROBEN[1][0] in ("/sbin/mount", "/bin/mount")


def test_gate_prueft_vor_ensure_dirs(monkeypatch):
    # M2: main(["gate"]) darf nichts anlegen, bevor die Probe gelaufen ist.
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "studio-ci ping")
    reihenfolge = []
    monkeypatch.setattr(ci, "ensure_dirs", lambda: reihenfolge.append("ensure_dirs"))
    monkeypatch.setattr(ci, "ungesund", lambda: reihenfolge.append("ungesund") or "mount antwortet nicht in 3 s")
    with pytest.raises(SystemExit) as e:
        ci.main(["gate"])
    assert e.value.code == 255 and reihenfolge == ["ungesund"]


def test_gate_lehnt_ungesund_mit_255_ab(monkeypatch):
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "studio-ci ping")
    monkeypatch.setattr(ci, "ungesund", lambda: "mount antwortet nicht in 3 s")
    aufgerufen = []
    monkeypatch.setattr(ci, "main", lambda *a, **k: aufgerufen.append(a) or 0)
    with pytest.raises(SystemExit) as e:
        ci.gate()
    assert e.value.code == 255 and aufgerufen == []


def test_gate_gesund_laesst_durch(monkeypatch):
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "studio-ci ping")
    monkeypatch.setattr(ci, "ungesund", lambda: None)
    aufgerufen = []
    monkeypatch.setattr(ci, "main", lambda argv, from_gate=False: aufgerufen.append(argv) or 0)
    with pytest.raises(SystemExit) as e:
        ci.gate()
    assert e.value.code == 0 and aufgerufen == [["ping"]]


# --------------------------------------------------------------------------- b) Vorrang

def test_mit_vorrang_taskpolicy_vorne(monkeypatch, tmp_path):
    tp = tmp_path / "taskpolicy"
    tp.write_text("")
    monkeypatch.setattr(ci, "TASKPOLICY", str(tp))
    assert ci.mit_vorrang(["pytest", "-q"]) == [str(tp), "-c", "utility", "/usr/bin/nice", "-n", str(ci.NICE), "pytest", "-q"]


def test_kein_hintergrund_qos():
    # -b legt die Läufe auf die Effizienzkerne (Takt 23, 02.12.: über 30 min statt 9 min).
    assert "-b" not in ci.TASKPOLICY_ARGS


def test_mit_vorrang_ohne_taskpolicy_nur_nice(monkeypatch, tmp_path):
    monkeypatch.setattr(ci, "TASKPOLICY", str(tmp_path / "fehlt"))
    assert ci.mit_vorrang(["pytest"]) == ["/usr/bin/nice", "-n", str(ci.NICE), "pytest"]


@pytest.mark.parametrize("teile", [1, 2])
def test_laeufe_nutzen_mit_vorrang(tmp_path, monkeypatch, teile):
    """Den Startbefehl am Übergang zum Betriebssystem prüfen, auch bei Aufteilung."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("STUDIO_CI_ROLLE", raising=False)
    m = _lade("studio_ci_start", "studio-ci")
    m.VORRANG_DATEI = tmp_path / "takt.lock"
    m.ensure_dirs()
    ordner = m.WS / "labor" / "tests"
    ordner.mkdir(parents=True)
    (ordner / "test_a.py").touch()
    (ordner / "test_b.py").touch()
    tp = tmp_path / "taskpolicy"
    tp.touch()
    m.TASKPOLICY = str(tp)
    befehle = []

    def start(cmd, **kwargs):
        befehle.append(cmd)
        raise Weiter()

    monkeypatch.setattr(m.subprocess, "Popen", start)
    with pytest.raises(Weiter):
        m.main(["run", "labor", ".", "none", "60", "1", "0", f"teile={teile}", "--", "pytest"])
    [cmd] = befehle
    assert cmd[:6] == [str(tp), "-c", "utility", "/usr/bin/nice", "-n", str(m.NICE)]
    assert cmd[6:11] == [sys.executable, "-I", "-u", str(Path(m.__file__).resolve()), "_normal"]
    assert cmd[12:] == [str(ordner.parent), str(ordner.parent.resolve()), "none", str(teile), "pytest"]


# --------------------------------------------------------------------------- c) Sperre am Kern

class Weiter(Exception):
    pass


@pytest.fixture
def kern(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    monkeypatch.setattr(st, "PAUSE_DATEI", tmp_path / "studio-test.pause")
    monkeypatch.setattr(st, "SPERR_DATEI", tmp_path / "studio-gesperrt")
    aufrufe = []
    monkeypatch.setattr(st, "ssh", lambda args, *a, **k: aufrufe.append(("ssh", args)) or type("R", (), {"returncode": 0})())
    monkeypatch.setattr(st, "run_local", lambda *a, **k: aufrufe.append(("lokal",)) or 0)

    def _sync(*a, **k):
        aufrufe.append(("sync",))
        raise Weiter()
    monkeypatch.setattr(st, "sync", _sync)
    monkeypatch.setattr(st, "abgleich_dir", lambda *a, **k: None)
    return tmp_path, aufrufe


def _main(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["studio-test", *args])
    return st.main()


def test_gesperrt_rechnet_sofort_lokal(kern, monkeypatch, capsys):
    tmp, aufrufe = kern
    (tmp / "studio-gesperrt").write_text("Hänger 02.12., #4758\n")
    assert _main(monkeypatch, "--setup", "none", "--cmd", "true") == 0
    assert aufrufe == [("lokal",)]
    assert "studio gesperrt (Hänger 02.12., #4758)" in capsys.readouterr().err


def test_gesperrt_streng_gibt_255_ohne_lokal(kern, monkeypatch):
    tmp, aufrufe = kern
    (tmp / "studio-gesperrt").write_text("Wartung")
    assert _main(monkeypatch, "--setup", "none", "--cmd", "true", "--streng") == 255
    assert aufrufe == []


def test_gesperrt_ping_255_ohne_ssh(kern, monkeypatch, capsys):
    tmp, aufrufe = kern
    (tmp / "studio-gesperrt").write_text("Wartung")
    assert _main(monkeypatch, "ping") == 255
    assert aufrufe == [] and "studio gesperrt: Wartung" in capsys.readouterr().err


def test_gesperrt_status_geht_weiter(kern, monkeypatch):
    tmp, aufrufe = kern
    (tmp / "studio-gesperrt").write_text("Wartung")
    assert _main(monkeypatch, "status", "20261202-000000-abcdef") == 0
    assert aufrufe == [("ssh", ["studio-ci", "status", "20261202-000000-abcdef"])]


def test_ohne_sperre_wird_abgeglichen(kern, monkeypatch):
    tmp, aufrufe = kern
    with pytest.raises(Weiter):
        _main(monkeypatch, "--setup", "none", "--cmd", "true")
    assert aufrufe == [("sync",)]


def test_pause_geht_der_sperre_vor(kern, monkeypatch):
    tmp, aufrufe = kern
    (tmp / "studio-gesperrt").write_text("Wartung")
    (tmp / "studio-test.pause").write_text("Release")
    assert _main(monkeypatch, "--setup", "none", "--cmd", "true") == 75
    assert aufrufe == []
