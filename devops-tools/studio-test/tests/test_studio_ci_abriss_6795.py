"""#6795: Abgebrochene Laeufe auf studio beenden.

Reisst die Verbindung eines Laufs ohne --detach ab (der Client schliesst stdout), oder bekommt studio-ci ein SIGTERM,
beendet studio-ci binnen 10 s alle Teile samt Gruppen und gibt Platz und Arbeitsbereich frei. Ein Lauf mit --detach
bleibt beim Abriss unberuehrt. Wer auf einen belegten Arbeitsbereich wartet, sieht im Log die ID des Halters.

Die Laeufe hier sind echte Prozesse (studio-ci `run` direkt, ohne Gate), mit eigenem HOME im tmp_path.
"""
from __future__ import annotations

import fcntl
import importlib.machinery
import importlib.util
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent
STUDIO_CI = HIER / "studio-ci"
FRIST_S = 10.0


def _laden():
    lader = importlib.machinery.SourceFileLoader("studio_ci_6795", str(STUDIO_CI))
    spec = importlib.util.spec_from_loader("studio_ci_6795", lader)
    modul = importlib.util.module_from_spec(spec)
    lader.exec_module(modul)
    return modul


def _lebt(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return False
    try:                                            # Zombie zaehlt als beendet
        zustand = subprocess.run(["/bin/ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
    except OSError:
        return True
    return bool(zustand.strip()) and not zustand.strip().startswith("Z")


def _warten(bedingung, frist=FRIST_S):
    ende = time.time() + frist
    while time.time() < ende:
        if bedingung():
            return True
        time.sleep(0.1)
    return bedingung()


class Umgebung:
    def __init__(self, tmp_path: Path, kurz=False):
        self.art = "kurz" if kurz else "run"
        self.home = tmp_path / "home"
        self.pids = tmp_path / "pids"
        self.pids.mkdir()
        ws = self.home / "ci" / "ws" / "ws1"
        (ws / "tests").mkdir(parents=True)
        for n in ("a", "b"):
            (ws / "tests" / f"test_{n}.py").write_text("def test_x():\n    pass\n")
        self.ws = ws
        self.env = {**os.environ, "HOME": str(self.home), "STUDIO_CI_VORRANG": str(tmp_path / "takt.lock"),
                    "STUDIO_CI_SLOTS": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        self.env.pop("STUDIO_CI_ROLLE", None)
        if kurz:
            self.env["STUDIO_CI_KURZ"] = "1"

    def befehl(self, teile: int, detach: str = "0"):
        """Jeder Teil schreibt seine PID nach pids/, dann schlaeft er 60 s."""
        code = (f"import os, time; open(os.path.join({str(self.pids)!r}, str(os.getpid())), 'w').close(); "
                "time.sleep(60)")
        kopf = [self.art, "ws1", ".", "none", "60", "5", detach] + ([f"teile={teile}"] if teile > 1 else [])
        return [sys.executable, str(STUDIO_CI)] + kopf + ["--", sys.executable, "-c", code]

    def teil_pids(self):
        return sorted(int(p.name) for p in self.pids.iterdir())

    def sperre_frei(self) -> bool:
        pfad = self.home / "ci" / "ws" / "ws1.lock"
        if not pfad.exists():
            return True
        with open(pfad, "a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            fcntl.flock(fh, fcntl.LOCK_UN)
        return True

    def meta(self):
        laeufe = sorted((self.home / "ci" / "runs").glob("*.json"))
        return json.loads(laeufe[-1].read_text()) if laeufe else {}

    def log(self):
        logs = sorted(p for p in (self.home / "ci" / "runs").glob("*.log") if ".teil" not in p.name)
        return logs[-1].read_text(errors="replace") if logs else ""


def _starten(u: Umgebung, teile: int):
    p = subprocess.Popen(u.befehl(teile), env=u.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    assert _warten(lambda: len(u.teil_pids()) == teile), "Teile starten nicht"
    return p


def _aufraeumen(p, pids):
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    if p.poll() is None:
        p.kill()
    p.wait(timeout=10)


@pytest.mark.parametrize("kurz", [False, True])
@pytest.mark.parametrize("teile", [2, 1])
def test_abriss_der_verbindung_beendet_teile_und_gibt_den_arbeitsbereich_frei(tmp_path, teile, kurz):
    u = Umgebung(tmp_path, kurz=kurz)
    p = _starten(u, teile)
    pids = u.teil_pids()
    try:
        assert not u.sperre_frei()
        p.stdout.close()                            # der Client ist weg: niemand liest mehr
        assert _warten(lambda: p.poll() is not None), "studio-ci laeuft nach dem Abriss weiter"
        assert _warten(lambda: not any(_lebt(x) for x in pids)), "Teile laufen nach dem Abriss weiter"
        assert u.sperre_frei()
        assert p.returncode == 143
        assert u.meta()["status"] == "abgebrochen" and u.meta()["rc"] == 143
        assert "Verbindung zum Client weg" in u.log()
        if kurz:
            assert u.meta()["kurz"] is True
            with open(u.home / "ci" / "slots" / "kurz.lock", "r+") as platz:
                fcntl.flock(platz, fcntl.LOCK_EX | fcntl.LOCK_NB)
    finally:
        _aufraeumen(p, pids)


def test_sigterm_auf_studio_ci_beendet_die_teile(tmp_path):
    u = Umgebung(tmp_path)
    p = _starten(u, 2)
    pids = u.teil_pids()
    leser = threading.Thread(target=p.stdout.read, daemon=True)      # Client bleibt verbunden
    leser.start()
    try:
        p.send_signal(signal.SIGTERM)
        assert _warten(lambda: p.poll() is not None)
        assert _warten(lambda: not any(_lebt(x) for x in pids))
        assert u.sperre_frei() and p.returncode == 143
        assert u.meta()["status"] == "abgebrochen"
        assert "Lauf abgebrochen (SIGTERM)" in u.log()
    finally:
        _aufraeumen(p, pids)


def test_detach_ueberlebt_den_abriss_und_raeumt_bei_sigterm_auf(tmp_path):
    u = Umgebung(tmp_path)
    p = subprocess.Popen(u.befehl(2, detach="1"), env=u.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    lauf_id = p.stdout.readline().decode().strip()
    p.stdout.close()                                # Client weg, wie beim Abriss
    p.wait(timeout=10)
    assert _warten(lambda: len(u.teil_pids()) == 2)
    pids = u.teil_pids()
    kind = None
    try:
        time.sleep(2)                               # laenger als ABRISS_INTERVALL: nichts darf enden
        assert all(_lebt(x) for x in pids) and not u.sperre_frei()
        eltern = subprocess.run(["/bin/ps", "-o", "ppid=", "-p", str(pids[0])], capture_output=True, text=True)
        kind = int(eltern.stdout.strip())           # der abgekoppelte studio-ci
        os.kill(kind, signal.SIGTERM)               # ein bewusstes kill beendet auch einen --detach-Lauf sauber
        assert _warten(lambda: not any(_lebt(x) for x in pids))
        assert _warten(u.sperre_frei)
        assert _warten(lambda: u.meta().get("status") == "abgebrochen")
        assert u.meta()["id"] == lauf_id
    finally:
        for pid in pids + ([kind] if kind else []):
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


def test_wer_wartet_sieht_den_halter_des_arbeitsbereichs(tmp_path):
    ci = _laden()
    pfad = tmp_path / "ws1.lock"
    halter, wartender = "20261215-131127-029b69", "20261215-131404-b9f90c"
    gesehen = []
    erster = ci.Lock(pfad, halter)
    erster.__enter__()
    assert pfad.read_text() == halter
    fertig = threading.Event()

    def zweiter():
        with ci.Lock(pfad, wartender, gesehen.append):
            assert pfad.read_text() == wartender
            fertig.set()

    t = threading.Thread(target=zweiter)
    t.start()
    assert _warten(lambda: gesehen == [halter], 5)
    assert not fertig.is_set()
    erster.__exit__(None, None, None)
    t.join(timeout=10)
    assert fertig.is_set() and pfad.read_text() == ""


def test_lock_ohne_kennung_bleibt_wie_bisher(tmp_path):
    ci = _laden()
    pfad = tmp_path / "ws1.lock"
    with ci.Lock(pfad):
        assert pfad.read_text() == ""


# --- Cloud-worker2 31872: M1 Abbruch waehrend des Starts, M2 neu vergebene Nummern ----------------------------------

@pytest.fixture
def ci_signale():
    """Modul mit den Signalzweigen von studio-ci, danach die alten Handler zurueck."""
    ci = _laden()
    alt = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)}
    ci.abbruch_vorbereiten()
    yield ci
    for s, h in alt.items():
        signal.signal(s, h)


@pytest.mark.parametrize("wann", ["vor_dem_zweiten_start", "in_der_startmeldung", "vor_dem_waechter"])
def test_abbruch_waehrend_des_starts_laesst_kein_kind_zurueck(ci_signale, tmp_path, monkeypatch, wann):
    ci = ci_signale
    monkeypatch.setattr(ci, "RUNS", tmp_path)
    echt = subprocess.Popen
    kinder = []

    def popen(*a, **k):
        # Nur die Teile ersetzen. Auch ps_tabelle und _kind_beendet starten ps über Popen.
        if "STUDIO_TEIL" not in (k.get("env") or {}):
            return echt(*a, **k)
        p = echt([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True,
                 stdout=k.get("stdout"), stderr=k.get("stderr"))
        kinder.append(p)
        if wann == "vor_dem_zweiten_start" and len(kinder) == 1:
            os.kill(os.getpid(), signal.SIGTERM)    # kommt mitten im Start an, wird bis zur Uebergabe aufgeschoben
        return p

    monkeypatch.setattr(ci.subprocess, "Popen", popen)
    echt_log = ci.log

    def log(out, msg):
        echt_log(out, msg)
        if wann == "in_der_startmeldung" and "Teile gestartet" in msg:
            os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(ci, "log", log)
    if wann == "vor_dem_waechter":
        def waechter(*a, **k):
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(1)
            raise AssertionError("Abbruch kam nicht an")
        monkeypatch.setattr(ci, "SpeicherWaechter", waechter)
    import io
    out = io.StringIO()
    with pytest.raises(SystemExit) as e:
        ci.run_parts("20261215-150000-abcdef", tmp_path, ["x"], {}, tmp_path, [["a"], ["b"]], 60, out)
    assert e.value.code == 143
    assert kinder and all(p.poll() is not None for p in kinder)
    assert "Abbruch:" in out.getvalue()


def test_belegung_nimmt_keine_neu_vergebene_nummer(ci_signale):
    ci = ci_signale
    ich = os.getpid()
    # Teil 1 (PID 501) ist abgeholt, seine Nummer gehoert jetzt einem fremden Prozess unter anderem Eltern in einer
    # fremden Gruppe 501. Teil 2 (PID 502) laeuft, mit einem Kind in eigener Gruppe 502 und einem Enkel mit Sitzung.
    tabelle = [(501, 77, 501, 10), (777, 501, 501, 10), (502, ich, 502, 10), (503, 502, 502, 10),
               (504, 503, 504, 10), (9000, 1, 9000, 10)]
    lauf, gruppen = ci.lauf_belegen(tabelle, {501, 502})
    assert gruppen == {502} and lauf == {502, 503, 504}


def test_ohne_waitid_raeumt_es_ueber_ps_auf(ci_signale, monkeypatch):
    ci = ci_signale
    monkeypatch.delattr(ci.os, "waitid", raising=False)        # Python von Apple unter /usr/bin hat kein waitid
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    import io
    out = io.StringIO()
    ci.reste_beenden([p], out, "Test")
    assert p.poll() is not None and "Test: 1 Prozesse" in out.getvalue()
