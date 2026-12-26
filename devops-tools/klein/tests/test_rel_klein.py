"""rel-klein.sh against a real git remote; gh, ssh and ./devops are stubs. The stub target answers red for the commits
listed in `rot`, so the way back is really driven."""
import os
import subprocess
from pathlib import Path

import pytest

SKRIPT = Path(__file__).resolve().parent.parent / "rel-klein.sh"


def _git(ordner, *a):
    return subprocess.run(["git", "-C", str(ordner), *a], check=True, capture_output=True, text=True).stdout.strip()


def _datei(pfad, text):
    pfad.parent.mkdir(parents=True, exist_ok=True)
    pfad.write_text(text, encoding="utf-8")
    pfad.chmod(0o755)


@pytest.fixture
def welt(tmp_path):
    fern, w, bin_ = tmp_path / "fern.git", tmp_path / "w", tmp_path / "bin"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(fern)], check=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(w)], check=True)
    for k, v in {"user.name": "T", "user.email": "t@example.test"}.items():
        _git(w, "config", k, v)
    _git(w, "remote", "add", "origin", str(fern))
    _datei(w / ".devops/klein.conf", "REPO=x/y\nSSH_ZIEL=ziel\nBASIS=http://x\nHEALTH=/h\nEINHEIT=e\nMIGRATION=alembic\n"
           'VORHER_CMD="${TEST_VORHER:-}"\n')
    _datei(w / "devops", '#!/bin/bash\ngit push -q origin HEAD:main\n')
    (w / "app.txt").write_text("alt\n")
    _git(w, "add", "-A"); _git(w, "commit", "-qm", "alt"); _git(w, "push", "-q", "origin", "main")
    _git(w, "checkout", "-qb", "dev"); _git(w, "push", "-q", "origin", "dev")
    # only the rollout workflow has a run for the commit
    _datei(bin_ / "gh", '#!/bin/bash\n[ "$2" = list ] && [[ " $* " == *" -w deploy.yml "* ]] && echo 1\nexit 0\n')
    # the target: reads H=<sha> from the remote command, red when the content of app.txt at H is listed in $ROT
    _datei(bin_ / "ssh", '#!/bin/bash\n[ "$2" = "date +%s" ] && { echo "${UHR-1797000000}"; exit; }\ncat > /dev/null\nh=$(grep -oE "H=[0-9a-f]+" <<< "$2" | cut -c3-)\n'
           f'i=$(git -C {w} show "$h:app.txt")\necho "$i" >> {tmp_path}/live\n[[ " $ROT " != *" $i "* ]]\n')

    def zweig(inhalt="neu", datei="app.txt", push=True):
        _git(w, "checkout", "-qb", "z")
        (w / datei).parent.mkdir(exist_ok=True)
        (w / datei).write_text(inhalt + "\n")
        _git(w, "add", "-A"); _git(w, "commit", "-qm", "neu")
        sha = _git(w, "rev-parse", "HEAD")
        if push:
            _git(w, "push", "-q", "origin", "z")
        _git(w, "checkout", "-q", "dev")
        return sha

    def lauf(sha, suite="10 passed\nEnde rc=0\n", ordner=None, **umgebung):
        (tmp_path / "suite.log").write_text(suite)
        r = subprocess.run(["bash", str(SKRIPT), sha, "z", str(tmp_path / "suite.log"), str(ordner or w)], capture_output=True,
                           text=True, env={**os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "ROT": "", **umgebung})
        live = (tmp_path / "live").read_text().split() if (tmp_path / "live").exists() else []
        return r.returncode, r.stdout + r.stderr, live
    return type("W", (), {"zweig": staticmethod(zweig), "lauf": staticmethod(lauf), "fern": fern, "w": w})


def _main(welt):
    return _git(welt.fern, "show", "main:app.txt")


def test_gruen_geht_live(welt):
    rc, aus, live = welt.lauf(welt.zweig())
    assert rc == 0 and "fertig" in aus and live == ["neu"] and _main(welt) == "neu"


def test_im_verknuepften_arbeitsordner(welt, tmp_path):
    """Found on the first real run: there `.git` is a file, and a log path below it fails."""
    sha = welt.zweig()
    _git(welt.w, "checkout", "-q", "--detach")
    _git(welt.w, "worktree", "add", "-q", str(tmp_path / "verknuepft"), "dev")
    rc, aus, live = welt.lauf(sha, ordner=tmp_path / "verknuepft")
    assert rc == 0, aus
    assert live == ["neu"] and _main(welt) == "neu"


def test_scheitert_das_ausrollen_selbst_ist_der_naechste_lauf_moeglich(welt):
    """`./devops release` fails both ways: nothing went live, dev carries commits without content. A branch with the
    revert reverted must go out afterwards."""
    sha = welt.zweig()
    (welt.w / "devops").chmod(0o644)
    _git(welt.w, "config", "core.fileMode", "false")
    rc, _, live = welt.lauf(sha)
    assert rc == 5 and live == [] and _main(welt) == "alt"
    (welt.w / "devops").chmod(0o755)
    _git(welt.w, "checkout", "-qb", "z2", "origin/dev")
    _git(welt.w, "revert", "--no-edit", "HEAD")
    neu = _git(welt.w, "rev-parse", "HEAD")
    _git(welt.w, "push", "-q", "origin", "z2:z", "--force")
    _git(welt.w, "checkout", "-q", "dev")
    rc, aus, live = welt.lauf(neu)
    assert rc == 0, aus
    assert live == ["neu"] and _main(welt) == "neu"


def test_rot_stellt_selbst_zurueck(welt):
    rc, aus, live = welt.lauf(welt.zweig(), ROT="neu")
    assert rc == 4 and "zurueckgestellt" in aus and live == ["neu", "alt"] and _main(welt) == "alt"


def test_das_protokoll_des_gescheiterten_versuchs_bleibt(welt):
    """Twice on 18.12.2026 the way back overwrote the only record of why `./devops release` had failed."""
    _datei(welt.w / "devops", '#!/bin/bash\nif [ "$(cat app.txt)" = neu ]; then printf "GRUND\\n1\\n2\\n3\\n"; exit 1; fi\n'
           'echo ZURUECK; git push -q origin HEAD:main\n')
    _git(welt.w, "commit", "-qam", "devops"); _git(welt.w, "push", "-q", "origin", "dev", "dev:main")
    alt = welt.w / ".git/klein-release-20260101T000000Z-1-vor.log"
    alt.write_text("alt"); os.utime(alt, (0, 0))
    rc, aus, _ = welt.lauf(welt.zweig())
    assert rc == 4, aus
    vor, zurueck = (list((welt.w / ".git").glob(f"klein-release-*-{s}.log")) for s in ("vor", "zurueck"))
    assert len(vor) == len(zurueck) == 1 and "GRUND" in vor[0].read_text() and "ZURUECK" in zurueck[0].read_text()
    assert str(vor[0].resolve()) in aus and not alt.exists()


def test_probe_rot_belegt_den_rueckweg(welt):
    rc, _, live = welt.lauf(welt.zweig(), PROBE_ROT="1")
    assert rc == 4 and live == ["neu", "alt"] and _main(welt) == "alt"


def test_auch_zurueck_rot_schlaegt_laut_fehl(welt):
    rc, aus, _ = welt.lauf(welt.zweig(), ROT="neu alt")
    assert rc == 5 and "sofort von Hand" in aus


GRUEN = "221 passed in 191.22s (0:03:11)\nstudio-ci: Speicher höchstens 0.1 GB (Grenze 8 GB)\nstudio-ci: Ende rc=0 nach 202.4 s\n"


@pytest.mark.parametrize("suite", [GRUEN, GRUEN + "studio-test: rc=0 · gesamt 210.1 s · Log /x/y.log\n",
                                   "256 passed, 1 warning in 68.54s\npg rc=0\nEnde rc=0\n584 s, 17:57:48Z\n"])
def test_echte_abschluesse_gelten(welt, suite):
    assert welt.lauf(welt.zweig(), suite=suite)[0] == 0


# Cloud-worker2 32500 M1: an outdated or malformed success line, or anything after it, is no success
@pytest.mark.parametrize("suite", ["", "10 passed\n", "Ende rc=1\n", "FAILED tests/x.py\nEnde rc=0\n",
                                   "Ende rc=0\nEnde rc=1\n", "Ende rc=0\nabgebrochen\n", "Ende rc=00\n", "Ende rc=0x\n",
                                   "Ende rc=0\nEnde rc=0\n", "nicht Ende rc=0 erreicht\n", "3 failed, 9 passed in 2s\nEnde rc=0\n",
                                   "studio-ci: Teil 5/8 rc=4 nach 2 s\nstudio-ci: Ende rc=0 nach 3.1 s\n",
                                   GRUEN + "studio-test: rc=4 · gesamt 410.1 s · Log /x\n", GRUEN + "studio-ci: abgebrochen\n"])
def test_ohne_gruene_suite_geschieht_nichts(welt, suite):
    rc, _, live = welt.lauf(welt.zweig(), suite=suite)
    assert rc == 9 and live == [] and _main(welt) == "alt"


def test_migration_geht_nicht_diesen_weg(welt):
    rc, aus, live = welt.lauf(welt.zweig(datei="alembic/v1.py"))
    assert rc == 1 and "Migration" in aus and live == [] and _main(welt) == "alt"


def test_schlechter_moment_wartet(welt):
    rc, _, live = welt.lauf(welt.zweig(), TEST_VORHER="false")
    assert rc == 75 and live == [] and _main(welt) == "alt"


def test_main_mit_fremdem_inhalt_haelt_an(welt):
    """The suite ran over the branch alone; content main gained since is not covered by it."""
    sha = welt.zweig()
    (welt.w / "anderes.txt").write_text("x\n")
    _git(welt.w, "add", "-A"); _git(welt.w, "commit", "-qm", "fremd")
    _git(welt.w, "push", "-q", "origin", "dev", "dev:main")
    vorher = _git(welt.w, "rev-parse", "HEAD")
    rc, aus, live = welt.lauf(sha)
    assert rc == 1 and "nicht kennt" in aus and live == [] and _git(welt.w, "rev-parse", "HEAD") == vorher


def test_schmutziger_checkout_und_nicht_gepushter_zweig(welt):
    sha = welt.zweig()
    (welt.w / "rest.txt").write_text("x")
    assert welt.lauf(sha)[0] == 1
    (welt.w / "rest.txt").unlink()
    assert welt.lauf("0" * 40)[0] == 1 and _main(welt) == "alt"


def _attrappe_git(welt, tmp_path, muster):
    """git, but the call matching `muster` fails; everything else is the real one."""
    echt = subprocess.run(["bash", "-c", "command -v git"], capture_output=True, text=True).stdout.strip()
    _datei(tmp_path / "bin/git", f'#!/bin/bash\n[[ "$*" == {muster} ]] && exit 1\nexec {echt} "$@"\n')


@pytest.mark.parametrize("muster", ['"fetch "*', '"diff --name-only "*', '"rev-parse --verify "*', '"status "*',
                                    '"branch --show-current"', '"rev-parse --verify -q origin/dev"', '"merge-base "*', '"diff --quiet "*'])
def test_git_lesefehler_haelt_vor_dem_ersten_push_an(welt, tmp_path, muster):
    """32500 M2: the local refs may look right although the server could not be read."""
    sha = welt.zweig()
    _attrappe_git(welt, tmp_path, muster)
    rc, _, live = welt.lauf(sha)
    (tmp_path / "bin/git").unlink()
    assert rc == 1 and live == [] and _main(welt) == "alt" and _git(welt.fern, "show", "dev:app.txt") == "alt"


def test_schmutziger_checkout_bei_unlesbarem_status(welt, tmp_path):
    """32535: a failed `git status` prints nothing, which must not read as clean."""
    sha = welt.zweig()
    (welt.w / "rest.txt").write_text("x")
    _attrappe_git(welt, tmp_path, '"status "*')
    rc, aus, live = welt.lauf(sha)
    (tmp_path / "bin/git").unlink()
    assert rc == 1 and "nicht lesbar" in aus and live == [] and _main(welt) == "alt"


def test_uhr_des_ziels_unlesbar(welt):
    rc, _, live = welt.lauf(welt.zweig(), UHR="")
    assert rc == 5 and live == [] and _main(welt) == "alt"


def test_nur_der_ausroll_workflow_zaehlt(welt, tmp_path):
    """Another workflow on the same commit is green at once; it says nothing about the rollout."""
    _datei(tmp_path / "bin/gh", '#!/bin/bash\n[ "$2" = list ] && [[ " $* " != *" -w "* ]] && echo 1\nexit 0\n')
    assert welt.lauf(welt.zweig(), KLEIN_TAKT_S="0")[0] == 5 and _main(welt) == "alt"


# ---------------------------------------------------------------- the real check at the target, with stubs there

@pytest.fixture
def ziel(tmp_path):
    b = tmp_path / "zielbin"
    _datei(b / "curl", '#!/bin/bash\n[ "$1" = -q ] || exit 99\n[ -n "${CURL_RC:-}" ] && { printf "\\n200"; exit $CURL_RC; }\n'
           'case "${*: -1}" in */h) printf \'{"status": "ok", "commit": "%s"}\\n%s\' "${COMMIT:-abcdef1}" "${STATUS:-200}" ;;\n'
           '  */me) printf "{}\\n%s" "${ME:-401}" ;; esac\n')
    _datei(b / "journalctl", '#!/bin/bash\necho "$*" > "$PROTO"\n[ -n "${J_RC:-}" ] && exit $J_RC\nprintf "%s\\n" "${JOURNAL-Started e}"\n')
    _datei(b / "sleep", "#!/bin/bash\n")
    t = SKRIPT.read_text(encoding="utf-8")
    prog = t[t.index("<<'ZIEL'\n") + 8:t.index("\nZIEL\n")]

    def lauf(**umgebung):
        r = subprocess.run(["bash", "-s"], input=prog, capture_output=True, text=True, env={
            "PATH": f"{b}:/usr/bin:/bin", "PROTO": str(tmp_path / "proto"), "H": "abcdef1" + "0" * 33, "SEIT": "1797000000",
            "B": "http://x", "P": "/h", "E": "e", "A": "/me=401", **umgebung})
        return r.returncode, r.stdout
    lauf.proto = tmp_path / "proto"
    return lauf


def test_pruefung_am_ziel_gruen_und_bezug_auf_diesen_start(ziel):
    rc, aus = ziel()
    assert rc == 0 and "health=200 commit=abcdef1 tracebacks=0" in aus
    assert "--since @1797000000" in ziel.proto.read_text()          # not a fixed window: the way back saw the first error


@pytest.mark.parametrize("env", [{"J_RC": "1"}, {"JOURNAL": ""}, {"JOURNAL": "Started e\nTraceback (most recent call last):"},
                                 {"CURL_RC": "28"}, {"STATUS": "503"}, {"COMMIT": "1234567"}, {"ME": "200"}])
def test_pruefung_am_ziel_rot(ziel, env):
    """32500 M3: an unreadable journal or a broken answer is not "no errors"."""
    rc, aus = ziel(**env)
    assert rc == 1, aus


# ---------------------------------------------------------------- socket/einrichten.sh

@pytest.fixture
def hub(tmp_path):
    q, u, b = tmp_path / "q", tmp_path / "u", tmp_path / "hubbin"
    q.mkdir(); u.mkdir()
    for n in ("einrichten.sh", "auth-api.socket", "zzz-socket-6834.conf"):
        (q / n).write_text((SKRIPT.parent / "socket" / n).read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "an-auth-api").touch()
    _datei(b / "id", "#!/bin/bash\necho 0\n"); _datei(b / "sleep", "#!/bin/bash\n")
    _datei(b / "curl", f'#!/bin/bash\n[ -f {tmp_path}/an-auth-api ] || {{ echo 000; exit 7; }}\n'
           f'[ -n "${{KRANK_MIT_SOCKET:-}}" ] && [ -f {u}/auth-api.socket ] && {{ echo 503; exit; }}\necho "${{STATUS:-200}}"; exit "${{CURL_RC:-0}}"\n')
    _datei(b / "systemctl", f'#!/bin/bash\necho "$*" >> {tmp_path}/log\n[ "${{SCHEITERT:-}}" = "$*" ] && exit 1\nt=$1; shift\n'
           f'for e in "$@"; do case "$e" in -*) continue ;; esac; case "$t" in start) touch {tmp_path}/an-$e ;; stop) rm -f {tmp_path}/an-$e ;;\n'
           f'  is-active) [ -f {tmp_path}/an-$e ] && echo active || echo inactive ;; esac; done; exit 0\n')

    def lauf(*a, **umgebung):
        r = subprocess.run(["bash", str(q / "einrichten.sh"), *a], capture_output=True, text=True, env={
            "PATH": f"{b}:/usr/bin:/bin", "SYSTEMD_ORDNER": str(u), "GESUND_VERSUCHE": "2", **umgebung})
        return r.returncode, r.stdout

    def alt():
        return not (u / "auth-api.socket").exists() and not (u / "auth-api.service.d/zzz-socket-6834.conf").exists() \
            and (tmp_path / "an-auth-api").exists() and not (tmp_path / "an-auth-api.socket").exists()
    return type("H", (), {"lauf": staticmethod(lauf), "alt": staticmethod(alt), "u": u,
                         "an": staticmethod(lambda n: (tmp_path / f"an-{n}").exists())})


def test_socket_einrichten_nochmal_und_zurueck(hub):
    assert hub.lauf()[0] == 0 and (hub.u / "auth-api.socket").exists()
    rc, aus = hub.lauf()
    assert rc == 0 and "schon eingerichtet" in aus
    assert hub.lauf("--zurueck")[0] == 0 and hub.alt()


@pytest.mark.parametrize("env", [{"SCHEITERT": "start auth-api.socket"}, {"SCHEITERT": "enable -q auth-api.socket"},
                                 {"KRANK_MIT_SOCKET": "1"}])
def test_socket_zwischenfehler_stellt_den_dienst_wieder_her(hub, env):
    """32500 M4: before, a failed socket start left the service stopped and both files in place."""
    rc, aus = hub.lauf(**env)
    assert rc == 1 and "alter Aufbau, gesund" in aus and hub.alt(), aus


def test_socket_zurueckstellen_bestaetigt_nur_belegtes(hub):
    assert hub.lauf()[0] == 0
    rc, aus = hub.lauf("--zurueck", SCHEITERT="daemon-reload")
    assert rc == 5 and "sofort von Hand" in aus


@pytest.mark.parametrize("datei", ["auth-api.socket", "auth-api.service.d/zzz-socket-6834.conf"])
def test_socket_rueckweg_fasst_veraendertes_nicht_an(hub, datei):
    """32535: somebody changed the file after the setup; the explicit way back must not throw that away."""
    assert hub.lauf()[0] == 0
    (hub.u / datei).write_text((hub.u / datei).read_text() + "# von Hand\n")
    vorher = {d: (hub.u / d).read_text() for d in ("auth-api.socket", "auth-api.service.d/zzz-socket-6834.conf")}
    for a in (("--zurueck",), ()):
        rc, aus = hub.lauf(*a)
        assert rc == 2 and "nichts geaendert" in aus, aus
    assert all((hub.u / d).read_text() == t for d, t in vorher.items())
    assert hub.an("auth-api") and hub.an("auth-api.socket")


def test_socket_halbe_antwort_ist_nicht_gesund(hub):
    """32535: status 200, but curl ends with 18 (transfer cut off)."""
    assert hub.lauf(CURL_RC="18")[0] == 2 and hub.alt()
    assert hub.lauf()[0] == 0
    assert hub.lauf("--zurueck", CURL_RC="18")[0] == 5


def test_socket_fremdes_und_kranker_dienst_bleiben_unberuehrt(hub):
    (hub.u / "auth-api.socket").write_text("fremd")
    assert hub.lauf()[0] == 2 and (hub.u / "auth-api.socket").read_text() == "fremd"
    (hub.u / "auth-api.socket").unlink()
    assert hub.lauf(STATUS="503")[0] == 2 and hub.alt()
