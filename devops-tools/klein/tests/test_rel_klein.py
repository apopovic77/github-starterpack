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
    _datei(bin_ / "gh", '#!/bin/bash\n[ "$2" = list ] && echo 1\nexit 0\n')
    # the target: reads H=<sha> from the remote command, red when the content of app.txt at H is listed in $ROT
    _datei(bin_ / "ssh", '#!/bin/bash\ncat > /dev/null\nh=$(grep -oE "H=[0-9a-f]+" <<< "$2" | cut -c3-)\n'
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


def test_probe_rot_belegt_den_rueckweg(welt):
    rc, _, live = welt.lauf(welt.zweig(), PROBE_ROT="1")
    assert rc == 4 and live == ["neu", "alt"] and _main(welt) == "alt"


def test_auch_zurueck_rot_schlaegt_laut_fehl(welt):
    rc, aus, _ = welt.lauf(welt.zweig(), ROT="neu alt")
    assert rc == 5 and "sofort von Hand" in aus


@pytest.mark.parametrize("suite", ["", "10 passed\n", "Ende rc=1\n", "FAILED tests/x.py\nEnde rc=0\n"])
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
