"""#6989 (Fund vom 16.12.2026): Zwei Laeufe, die gleichzeitig nach dem Takt sehen, duerfen sich nicht fuer ihn halten.

`suite_laeuft` prueft mit einer exklusiven Sperre. Traf ein zweiter Lauf genau diesen Augenblick, sah er „belegt“ und gab seinen
Lauf mit rc 76 auf, obwohl keine Suite rechnete. Gemessen am alten Stand: rund 10 % Fehlmeldungen bei drei Pruefern.
"""
import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

STUDIO_CI = Path(__file__).resolve().parent.parent / "studio-ci"
PRUEFER = """
import importlib.machinery as m, importlib.util as u, json, sys, time
l = m.SourceFileLoader("sc", sys.argv[1]); c = u.module_from_spec(u.spec_from_loader("sc", l)); l.exec_module(c)
ende = time.time() + 1.5; n = f = 0
while time.time() < ende:
    n += 1; f += c.suite_laeuft()
print(json.dumps([n, f]))
"""


@pytest.fixture
def ci(tmp_path, monkeypatch):
    lader = importlib.machinery.SourceFileLoader("studio_ci_wettlauf", str(STUDIO_CI))
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader("studio_ci_wettlauf", lader))
    lader.exec_module(m)
    monkeypatch.setattr(m, "SLOTS", tmp_path / "slots")
    monkeypatch.setattr(m, "VORRANG_DATEI", tmp_path / "takt.lock")
    m.VORRANG_DATEI.write_text("")
    return m


def _pruefer(tmp_path, anzahl):
    env = {**os.environ, "HOME": str(tmp_path), "STUDIO_CI_VORRANG": str(tmp_path / "takt.lock"), "PYTHONDONTWRITEBYTECODE": "1"}
    laeufe = [subprocess.Popen([sys.executable, "-c", PRUEFER, str(STUDIO_CI)], env=env, stdout=subprocess.PIPE, text=True)
              for _ in range(anzahl)]
    return [json.loads(p.communicate(timeout=60)[0]) for p in laeufe]


def test_drei_pruefer_sehen_keinen_takt_der_nicht_da_ist(tmp_path):
    (tmp_path / "takt.lock").write_text("")
    zahlen = _pruefer(tmp_path, 3)
    assert all(n > 100 for n, _ in zahlen) and [f for _, f in zahlen] == [0, 0, 0], zahlen


def test_eine_echte_suite_sehen_alle_immer(tmp_path):
    with open(tmp_path / "takt.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_SH)
        zahlen = _pruefer(tmp_path, 3)
    assert all(n == f and n > 100 for n, f in zahlen), zahlen


def test_takt_behaelt_seinen_vorrang_wenn_gerade_jemand_prueft(ci):
    halter = open(ci.VORRANG_DATEI, "r")
    fcntl.flock(halter, fcntl.LOCK_EX)
    threading.Timer(0.3, lambda: fcntl.flock(halter, fcntl.LOCK_UN)).start()
    meldung = io.StringIO()
    fh = ci.vorrang_nehmen(meldung)
    assert fh is not None and meldung.getvalue() == "" and ci.suite_laeuft()
    fh.close()
    halter.close()
    assert not ci.suite_laeuft()


def test_takt_wartet_hoechstens_kurz_und_rechnet_dann_ohne_vorrang(ci, monkeypatch):
    monkeypatch.setattr(ci, "VORRANG_WARTEN_S", 0.2)
    with open(ci.VORRANG_DATEI, "r") as halter:
        fcntl.flock(halter, fcntl.LOCK_EX)
        meldung, t0 = io.StringIO(), time.monotonic()
        assert ci.vorrang_nehmen(meldung) is None and time.monotonic() - t0 < 2
    assert "Vorrang der Takt-Suite nicht gesetzt" in meldung.getvalue()
