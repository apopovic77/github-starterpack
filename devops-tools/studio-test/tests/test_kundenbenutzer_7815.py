"""#7815: Kundenbenutzer (Gruppe agentos-agents) rechnen lokal am Kern, nie auf studio; die Pause gilt auch fuer sie."""
import importlib.machinery
import importlib.util
import sys
from pathlib import Path

import pytest

HIER = Path(__file__).resolve().parent.parent
_l = importlib.machinery.SourceFileLoader("studio_test_7815", str(HIER / "studio-test"))
_s = importlib.util.spec_from_loader("studio_test_7815", _l)
st = importlib.util.module_from_spec(_s)
_l.exec_module(st)


class Weiter(Exception):
    """main() ging am Kundenzweig vorbei in den Weg nach studio."""


@pytest.fixture
def welt(tmp_path, monkeypatch):
    aufrufe = []
    monkeypatch.setattr(st, "PAUSE_DATEI", tmp_path / "studio-test.pause")
    monkeypatch.setattr(st, "SPERR_DATEI", tmp_path / "studio-gesperrt")
    monkeypatch.setattr(st, "ssh", lambda args, *a, **k: aufrufe.append(("ssh", args)) or type("R", (), {"returncode": 0})())
    monkeypatch.setattr(st, "sync", lambda *a, **k: aufrufe.append(("sync",)) or (0, 0.0))
    monkeypatch.setattr(st, "run_local", lambda root, conf, extra, timeout: aufrufe.append(("lokal", conf, extra)) or 0)
    repo = tmp_path / "repo"
    (repo / ".devops").mkdir(parents=True)
    (repo / ".devops" / "studio-test.conf").write_text("TEST_CMD=python -m pytest -q\n")
    monkeypatch.setattr(st, "repo_root", lambda: repo)

    def weiter(*a, **k):
        raise Weiter()
    monkeypatch.setattr(st, "abgleich_dir", weiter)
    monkeypatch.setattr(st, "rechenort", weiter)
    return tmp_path, aufrufe


def _main(monkeypatch, kunde, *args):
    monkeypatch.setattr(st, "kundenbenutzer", lambda: kunde)
    monkeypatch.setattr(sys, "argv", ["studio-test", *args])
    return st.main()


def test_kunde_rechnet_lokal_mit_klarer_zeile(welt, monkeypatch, capsys):
    tmp, aufrufe = welt
    assert _main(monkeypatch, True, "--", "tests/x.py") == 0
    assert [a[0] for a in aufrufe] == ["lokal"] and aufrufe[0][2] == ["tests/x.py"]
    err = capsys.readouterr().err
    assert "Kundenbenutzer (Gruppe agentos-agents): rechnet lokal am Kern, nicht auf studio" in err
    assert "pausiert" not in err


@pytest.mark.parametrize("args,ohne", [(["--kurz"], "--kurz"), (["--detach"], "--detach"),
                                       (["--streng"], "--streng"), (["--kurz", "--detach"], "--kurz --detach")])
def test_kunde_kommt_auch_mit_studio_schaltern_nicht_nach_studio(welt, monkeypatch, capsys, args, ohne):
    tmp, aufrufe = welt
    assert _main(monkeypatch, True, *args) == 0
    assert [a[0] for a in aufrufe] == ["lokal"]
    assert aufrufe[0][1]["kurz"] in (False, True)  # conf bleibt, der lokale Weg kennt keinen Kurzlauf
    assert f"ohne {ohne}" in capsys.readouterr().err


def test_kunde_mit_kurz_als_vorgabe_im_repo_rechnet_lokal(welt, monkeypatch):
    tmp, aufrufe = welt
    (tmp / "repo" / ".devops" / "studio-test.conf").write_text("TEST_CMD=python -m pytest -q\nTEST_KURZ=1\n")
    assert _main(monkeypatch, True) == 0
    assert [a[0] for a in aufrufe] == ["lokal"]


def test_kunde_bei_sperre_lokal_ohne_rueckfallzeile(welt, monkeypatch, capsys):
    tmp, aufrufe = welt
    (tmp / "studio-gesperrt").write_text("Wartung")
    assert _main(monkeypatch, True) == 0
    assert [a[0] for a in aufrufe] == ["lokal"]
    assert "studio gesperrt" not in capsys.readouterr().err


@pytest.mark.parametrize("args", [["--"], ["--local"], ["--detach"], ["--kurz"]])
def test_pause_gilt_auch_fuer_kunden(welt, monkeypatch, capsys, args):
    tmp, aufrufe = welt
    (tmp / "studio-test.pause").write_text("bis Takt 7 live ist")
    assert _main(monkeypatch, True, *args) == 75
    assert aufrufe == []
    assert "pausiert: bis Takt 7 live ist" in capsys.readouterr().err


def test_unlesbare_pause_gilt_auch_fuer_kunden(welt, monkeypatch):
    tmp, aufrufe = welt
    (tmp / "studio-test.pause").mkdir()  # da, aber nicht als Datei lesbar
    assert _main(monkeypatch, True, "--local") == 75
    assert aufrufe == []


@pytest.mark.parametrize("args", [["ping"], ["status"], ["status", "20261220-120000-abcdef"],
                                  ["log", "mac-20261220-120000-abcdef"]])
def test_kunde_fragt_studio_nichts(welt, monkeypatch, capsys, args):
    tmp, aufrufe = welt
    assert _main(monkeypatch, True, *args) == 255
    assert aufrufe == []
    assert "nicht auf studio" in capsys.readouterr().err


def test_betrieb_geht_wie_bisher_nach_studio(welt, monkeypatch, capsys):
    tmp, aufrufe = welt
    with pytest.raises(Weiter):
        _main(monkeypatch, False, "--", "tests/x.py")
    assert aufrufe == []
    assert "Kundenbenutzer" not in capsys.readouterr().err


def test_betrieb_ping_geht_nach_studio(welt, monkeypatch):
    tmp, aufrufe = welt
    assert _main(monkeypatch, False, "ping") == 0
    assert aufrufe == [("ssh", ["studio-ci", "ping"])]


def test_betrieb_mit_kurz_und_local_bleibt_abgelehnt(welt, monkeypatch):
    with pytest.raises(SystemExit, match="--kurz braucht studio"):
        _main(monkeypatch, False, "--local", "--kurz")


class _Gruppe:
    gr_gid = 2001


@pytest.mark.parametrize("gid,gruppen,erwartet", [(2001, [2001], True), (1000, [1000, 27, 2001], True),
                                                  (1000, [1000, 27], False)])
def test_erkennung_ueber_primaere_und_zusaetzliche_gruppe(monkeypatch, gid, gruppen, erwartet):
    monkeypatch.setattr(st.sys, "platform", "linux")
    monkeypatch.setattr(st.grp, "getgrnam", lambda name: _Gruppe() if name == "agentos-agents" else None)
    monkeypatch.setattr(st.os, "getgid", lambda: gid)
    monkeypatch.setattr(st.os, "getgroups", lambda: gruppen)
    assert st.kundenbenutzer() is erwartet


def test_ohne_gruppe_auf_dem_rechner_kein_kunde(monkeypatch):
    monkeypatch.setattr(st.sys, "platform", "linux")

    def fehlt(name):
        raise KeyError(name)
    monkeypatch.setattr(st.grp, "getgrnam", fehlt)
    assert st.kundenbenutzer() is False


def test_unter_macos_kein_kunde(monkeypatch):
    monkeypatch.setattr(st.sys, "platform", "darwin")
    monkeypatch.setattr(st.grp, "getgrnam", lambda name: _Gruppe())
    monkeypatch.setattr(st.os, "getgid", lambda: 2001)
    assert st.kundenbenutzer() is False
