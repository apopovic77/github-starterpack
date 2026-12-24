"""#8465: Die Rolle `portal` (Browser-Pruefungen des Portals) ist ein normaler Lauf und nie ein Takt.

Im Programm ist `portal` kein eigener Fall. Der Zwangsbefehl verlaesst sich darauf; dieser Test haelt es fest: keine
Takt-Sperre, kein Start neben einer Takt-Suite (75), Ende bei ihrem Beginn (76), nichts vormerken oder freigeben, und durch
das Gate nur rsync in einen Arbeitsordner und `studio-ci`.
"""
import fcntl
import io
import subprocess
from pathlib import Path

import pytest

from test_studio_ci_abriss_6795 import Umgebung, _lebt, _warten
from test_studio_ci_vorrang_6518 import _execute, _halten, ci  # noqa: F401
from test_takt_vorlauf_6836 import tor  # noqa: F401


@pytest.fixture
def portal(ci, monkeypatch):  # noqa: F811
    monkeypatch.setenv("STUDIO_CI_ROLLE", "portal")
    return ci


def test_portal_ist_kein_takt_und_nimmt_die_sperre_nicht(portal, monkeypatch):
    _halten(portal, fcntl.LOCK_SH).close()              # die Einrichtung legt die Datei an
    monkeypatch.setattr(portal, "vorrang_nehmen", lambda _: pytest.fail("portal nimmt die Takt-Sperre"))
    rc, platz, _ = _execute(portal, monkeypatch)
    assert portal.rolle() == "entwicklung" and rc is None and platz is True
    assert portal.takt_laeuft() is False


def test_portal_startet_nicht_neben_einer_takt_suite(portal, monkeypatch):
    with _halten(portal, fcntl.LOCK_SH):
        rc, platz, aus = _execute(portal, monkeypatch)
    assert rc == 75 and platz is False and "Takt-Suite laeuft" in aus


def test_kurzer_portal_lauf_braucht_den_schalter_und_haelt_den_takt_nicht_auf(portal, monkeypatch):
    """Der Kurzplatz wartet nicht auf den Takt (hoechstens KURZ_TIMEOUT, eigener Platz), wie bei der Entwicklung."""
    monkeypatch.delenv("STUDIO_CI_KURZ", raising=False)
    (portal.WS / "repo").mkdir(parents=True)
    with pytest.raises(SystemExit) as exc:
        portal.cmd_run(["repo", ".", "none", "60", "0", "0", "--", "true"], True, kurz=True)
    assert exc.value.code == 75
    with _halten(portal, fcntl.LOCK_SH):
        fh, platz, _ = portal.take_slot(io.StringIO(), 0, takt_beachten=False, kurz=True)
        assert platz == "kurz"
        # Alle normalen Plaetze sind frei: Der Takt bekommt seinen sofort.
        takt, nummer, _ = portal.take_slot(io.StringIO(), 0)
        assert nummer == 1
        takt.close()
        fh.close()


@pytest.mark.parametrize("befehl", ["vormerken 12 1", "freigeben 12 1"])
def test_portal_darf_weder_vormerken_noch_freigeben(ci, tor, befehl, capsys):  # noqa: F811
    marke = ci.VORRANG_DATEI.parent / "vorlauf" / "12-1"
    if befehl.startswith("freigeben"):
        marke.touch()
    vorher = marke.exists()
    assert tor("portal", "studio-ci " + befehl) == 2
    assert capsys.readouterr().err == "studio-ci: Vorlauf nicht erlaubt\n" and marke.exists() is vorher


@pytest.mark.parametrize("befehl", ["", "bash", "sh -c id", "cat /etc/hosts", "scp -t /tmp/x", "/usr/libexec/sftp-server"])
def test_durch_das_gate_geht_kein_anderer_befehl(tor, befehl):  # noqa: F811
    assert tor("portal", befehl) not in (0, None)


@pytest.mark.parametrize("ziel", ["/tmp/x", "ws/../cache", "cache/venv", "ws/", "ws/.versteckt", "ws/a/b"])
def test_abgleich_nur_in_einen_arbeitsordner(portal, ziel, monkeypatch):
    monkeypatch.setattr(portal.os, "execv", lambda *_: pytest.fail("rsync waere gelaufen"))
    with pytest.raises(SystemExit) as exc:
        portal.gate_rsync(["--server", "-logDtpre.iLsfxCIvu", ".", ziel])
    assert exc.value.code not in (0, None)


@pytest.mark.parametrize("detach", ["0", "1"])
def test_portal_lauf_endet_wenn_eine_takt_suite_beginnt(tmp_path, detach):
    u = Umgebung(tmp_path)
    u.env["STUDIO_CI_ROLLE"] = "portal"
    p = subprocess.Popen(u.befehl(1, detach), env=u.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        assert _warten(lambda: len(u.teil_pids()) == 1)
        with (Path(tmp_path) / "takt.lock").open("a") as fh:
            fcntl.flock(fh, fcntl.LOCK_SH)              # gelingt sofort: Der Portal-Lauf haelt sie nicht
            assert _warten(lambda: u.meta().get("rc") is not None, 10)
            assert u.meta()["status"] == "abgebrochen" and u.meta()["rc"] == 76
            assert "vom Takt verdrängt" in u.log()
            assert _warten(u.sperre_frei)               # der Platz ist fuer den Takt frei
            assert _warten(lambda: not any(_lebt(x) for x in u.teil_pids()))
    finally:
        if p.poll() is None:
            p.kill()
        p.wait(timeout=10)
