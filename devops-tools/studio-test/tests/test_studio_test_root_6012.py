"""#6012: studio-test läuft nicht als root.

Am 10.12.2026 lief die cloud-api-Suite per `studio-test --local` als root am Kern. Ein `rm -f /dev/null` in einem Test
löschte das Gerät, alle Agenten, git und Forgejo waren gestört (#6001). Als root bricht studio-test deshalb ab, bevor
es Argumente auswertet, ssh, rsync oder einen Testprozess startet, auf jedem Weg (lokal, Rückfall, studio, ping).
"""
import importlib.machinery
import importlib.util
import subprocess
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent


def _laden(name):
    l = importlib.machinery.SourceFileLoader(name, str(HIER / "studio-test"))
    s = importlib.util.spec_from_loader(name, l)
    m = importlib.util.module_from_spec(s)
    l.exec_module(m)
    return m


st = _laden("studio_test_root_6012")


@pytest.fixture
def nichts_starten(monkeypatch):
    """Jeder Versuch, einen Prozess zu starten, lässt den Test scheitern."""
    gestartet = []

    def verboten(*a, **kw):
        gestartet.append(a[0] if a else kw.get("args"))
        raise AssertionError(f"Prozess gestartet: {gestartet[-1]!r}")

    for name in ("run", "Popen", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, verboten)
        if hasattr(st, "subprocess"):
            monkeypatch.setattr(st.subprocess, name, verboten)
    monkeypatch.setattr(st.os, "execvp", verboten, raising=False)
    monkeypatch.setattr(st.os, "system", verboten, raising=False)
    return gestartet


@pytest.mark.parametrize(
    "argv",
    [
        ["--local", "--", "-q"],
        ["--local", "--teile", "4", "--dir", "backend"],
        [],
        ["--detach"],
        ["ping"],
        ["status", "abc"],
        ["--help"],
    ],
)
def test_als_root_abgelehnt_ohne_prozess(monkeypatch, capsys, nichts_starten, argv):
    monkeypatch.setattr(st.os, "geteuid", lambda: 0)
    monkeypatch.setattr(st.sys, "argv", ["studio-test", *argv])
    rc = st.main()
    assert rc != 0
    assert "root" in capsys.readouterr().err
    assert nichts_starten == []


def test_als_normaler_benutzer_wie_bisher(monkeypatch, capsys, nichts_starten):
    monkeypatch.setattr(st.os, "geteuid", lambda: 1000)
    monkeypatch.setattr(st.sys, "argv", ["studio-test", "--help"])
    assert st.main() == 0
    aus = capsys.readouterr()
    assert "studio-test [optionen]" in aus.out
    assert "root" not in aus.err
