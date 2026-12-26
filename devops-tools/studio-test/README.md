## studio-test: Agenten-Tests auf studio statt auf arkserver

Issue #3999, Auftrag Alex in Post 6490. Agenten auf arkserver starten Tests mit einem Befehl. Der
Arbeitsbaum geht per rsync an studio, ohne Commit. Die Tests laufen dort, Ausgabe und Rückgabewert
kommen zurück wie bei einem lokalen Lauf. Ist studio nicht erreichbar oder voll, läuft der Test
gedrosselt auf arkserver.

```mermaid
sequenceDiagram
  participant A as Agent (arkserver)
  participant C as studio-test
  participant S as studio-ci (studio, agentos-ci)
  A->>C: ./devops test -- tests/test_x.py
  C->>S: rsync nur Änderungen (ohne .git, node_modules, .venv, .env, Schlüssel)
  S->>S: Platz in der Schlange (höchstens 3), Abhängigkeiten aus dem Cache
  S->>S: Testbefehl mit nice 10 und Zeitlimit
  S-->>C: Ausgabe live, Rückgabewert
  C-->>A: wie lokal, Log unter ~/.cache/studio-test/
```

**Wofür, und wofür nicht:** Ein Lauf, den ein Agent startet (Benutzer `agentos-ci`), ist schnelle
Rückmeldung beim Entwickeln und entscheidet nie über `main` oder ein Release. Grund: Alle Agenten bauen und
testen dort unter demselben Benutzer, ein Test kann die geteilten Caches verändern und einem späteren Lauf
ein falsches Grün liefern. Die Release-Pipeline nimmt deshalb einen eigenen Benutzer (`agentos-release`,
siehe unten), den nur der Runner erreicht. Dessen Exit-Code ist ein Pipeline-Ergebnis.

### Benutzung

```bash
./devops test                         # ganze Suite nach Konfiguration
./devops test -- tests/test_x.py -x   # Argumente gehen an den Testbefehl
./devops test --detach                # Lauf-ID, nicht warten
studio-test status <lauf-id>          # Stand
studio-test log <lauf-id>             # volles Log
studio-test stopp <lauf-id>           # eigenen Lauf auf studio beenden (#8759)
studio-test --local                   # gleich lokal, gedrosselt (arkserver: agent-tests.slice, 3 Plätze; mac: agentos-schwer)
studio-test ping                      # studio erreichbar, Plätze belegt
studio-test --kurz                    # eigener Platz für Tests bis fünf Minuten
studio-test --normal                  # normaler Weg auch bei TEST_KURZ=1
```

Normale Läufe geben den Teststatus zurück, bei Zeitablauf 124. Kann ein Lauf wegen belegter Plätze
oder eines Takts nicht beginnen (75) oder fehlt die Verbindung (255), gelten die Rückfallregeln des Clients.
Ein bereits begonnener Lauf, der dem Takt weichen muss, endet mit 76 und muss nach der Suite neu gestartet werden.
Das betrifft auch abgekoppelte Läufe. Der Grund steht im Status und im Protokoll.

### Konfiguration je Repo

`.devops/studio-test.conf`, alles optional:

```ini
TEST_DIR=backend
TEST_SETUP=python
TEST_CMD=python -m pytest -q -n 8
TEST_PIP=pytest-asyncio==1.3.0 greenlet
TEST_WAIT=600
```

### Browser für Playwright (`TEST_BROWSER`, #7423, #8440)

Ein Repo, dessen Tests einen echten Browser starten, nennt ihn in `.devops/studio-test.conf`, etwa
`TEST_BROWSER=chromium-headless-shell`. Erlaubt sind `chromium`, `chromium-headless-shell`, `firefox` und `webkit`,
mehrere mit Leerzeichen. Ein anderer Wert beendet den Lauf mit rc 2. Gilt bei `TEST_SETUP=python` und, seit #8440, bei
`node`.

- **Für Chrome immer `chromium-headless-shell`, nie das installierte Google Chrome.** Auf studio stürzen Google Chrome und
  der volle `chromium` mit `--headless` bei jedem Schließen eines Kontexts oder Browsers ab (Signal 11 oder 10, gemessen
  am 24.12.2026: 48 von 48, die headless-shell 0 von 16). Google Chrome lässt dabei je Start einen Absturzbericht und
  eine Programmkopie liegen, und ein Test, der danach denselben Browser weiterbenutzt, wird zu Unrecht rot.
- **`CHROME_BIN`:** Mit `chromium-headless-shell` bekommt der Lauf den Pfad des Programms in `CHROME_BIN`. Ein Test startet
  ihn mit `launch({ executablePath: process.env.CHROME_BIN || … })`, ohne `channel: 'chrome'`. Wer `CHROME_BIN` im eigenen
  Befehl selbst auf Google Chrome setzt, hebt das wieder auf. Bei einem Lauf am Kern (`--local`) ist die Variable nicht gesetzt.
- Nach der venv ruft studio-ci `<venv>/bin/python -m playwright install <namen>` auf, bei Node `playwright/cli.js` aus dem
  Paket-Cache. Dafür muss `playwright` in `package.json` stehen, sonst rc 2. Die Browser liegen je Benutzer
  unter `~/ci/cache/ms-playwright`, unter einer Sperre. Playwright lädt nur, was der Version fehlt, sonst kehrt der
  Aufruf sofort zurück. Der Lauf bekommt `PLAYWRIGHT_BROWSERS_PATH` auf diesen Ordner, sein HOME bleibt das leere je Lauf.
- Scheitert die Installation (oder dauert sie über 900 s), endet der Lauf mit „Browser für Playwright nicht installiert“
  und rc 1, mit den letzten Zeilen von Playwright.
- Ohne den Schlüssel ändert sich nichts. Die Takt-Suite der cloud-api startet keinen Browser und setzt ihn nicht.
- Alte Browser-Fassungen räumt Playwright beim nächsten Installieren selbst weg, sobald keine venv mehr auf sie zeigt.
  `studio-ci aufraeumen` lässt den Ordner stehen.
- **Rückweg:** vorige studio-ci einspielen. Der Schlüssel wird dann nicht mehr gelesen, der Cache stört nicht.

### Umgebung für jeden Lauf (`TEST_ENV`, #7325)

```ini
TEST_ENV=CLOUD_API_DATA_DIR=$TMPDIR/daten TEST_ZEITFAKTOR=2
```

- `studio-test` setzt diese Variablen vor **jedem** Lauf: studio, mac, lokal, aufgeteilt und auch mit `--cmd`.
  Anlass: Am 17.12. ersetzte ein eigener Befehl (`--cmd`) den `TEST_CMD` der cloud-api samt
  `CLOUD_API_DATA_DIR`, und die Tests liefen am Kern als `alex` gegen die echte `/var/lib/cloud-api`.
- Als Wert gehen nur einfache Zeichen und `$TMPDIR`. Ein ungültiger Eintrag bricht ab (nichts wird still
  verworfen). Namen, die auf `_DIR` enden, werden als Ordner angelegt. Fehlt `TMPDIR`, bricht der Lauf ab.
- Ohne venv gibt es am Kern nur `python3`. Für `TEST_SETUP=python` legt `studio-test` lokal einen Verweis
  `python -> python3` vorn in den `PATH` (`~/.cache/studio-test/python-shim`), damit der `TEST_CMD` des Repos
  auch dort läuft und niemand auf `--cmd` ausweichen muss.

### Datenordner am Kern verdeckt, nur eigene Prozesse (#7325, #8274)

- **Warum:** Am 17.12. trafen Tests zweimal das Register der laufenden cloud-api: um 11:09Z mit `--cmd` und um 13:53Z mit
  `--cmd` auf einem Zweig ohne `TEST_ENV`. Ein Schutz im Zweig greift bei älteren Zweigen nicht.
- **Wie:** Jeder lokale Lauf unter Linux (Rückfall am Kern, `--local`) startet mit `unshare` in einem eigenen Benutzer-
  und Einhänge-Namensraum, ohne root.
  - Jedes Verzeichnis direkt unter `/var/lib`, `/srv` und `/mnt`, in das der Aufrufer schreiben darf, ist dort ein
    leeres, nur lesbares tmpfs. Dasselbe gilt für `~/.cloud-api-bots`.
  - Ein zweiter Namensraum sperrt die Einhängungen (`umount` scheitert) und gibt dem Lauf wieder die Kennung des
    Aufrufers.
  - Liegt das Repo selbst in einem dieser Ordner, bleibt dieser sichtbar, mit Hinweis. Dasselbe gilt für das Ziel von
    `.venv`, `venv` und `node_modules` im Repo bzw. in `TEST_DIR`: In Worktrees sind das oft Verweise, und ohne sie fiele
    Python im Lauf auf das System zurück.
  - Ohne venv im Repo rechnet der Rückfall am Kern mit dem System-Python. Die Pakete wie in Produktion gibt es nur auf
    studio und mac. Das sagt die Ausgabe vorn („kein venv im Repo“), nicht erst der `ModuleNotFoundError` (AuthAPI,
    17.12.).
  - **Nur eigene Prozesse (#8274):** Der Lauf hat auch einen eigenen Prozess-Namensraum. `ps`, `/proc` und `kill` kennen
    nur seine Prozesse. Anlass: Am 23.12.2026 beendete ein Test, direkt mit `pytest` am Kern gestartet, mit der echten
    Prozessliste den tmux-Server aller Agenten und mehrere Dienste. Prozess 1 des Laufs ist ein kleines Python, das
    verwaiste Kinder wegräumt und den Exit weitergibt (Signal: 128+n, Befehl fehlt: 127). Endet `studio-test`, endet der
    ganze Lauf.
  - Die Ausgabe nennt „N Datenordner verdeckt (#7325), nur eigene Prozesse sichtbar (#8274)“.
- **Fail-closed:** Geht das Abschotten nicht, startet der Lauf nicht (rc 97). Einen Schalter zum Abschalten gibt es nicht.
- **`CLOUD_API_DATA_DIR`:** zeigt immer auf `$TMPDIR/daten` des Laufs, wenn er nicht gesetzt ist, auch auf mac.
- **Im Namensraum:** Zusatzgruppen erscheinen als `nogroup`, `sudo` geht nicht. Ein Test, der in einen verdeckten Ordner
  schreiben will, scheitert mit `PermissionError`. Das ist ein Befund für den Test, kein Fehler des Werkzeugs.
- **Grenzen:** `pytest` direkt ohne studio-test und Läufe als root sind nicht geschützt. **Tests deshalb nie direkt am
  Kern starten.** Über Sockets erreicht ein Lauf weiter Dienste außerhalb, etwa den tmux-Server unter `/tmp/tmux-<uid>`
  (`tmux kill-server`) oder `systemctl --user`. Auf studio und mac gibt es kein
  Verdecken, dort wirkt nur der Datenordner.
- **Prüfen:** `tests/test_datenordner_schutz_7325.py`, `tests/test_eigene_prozesse_8274.py`. Am Kern:
  `studio-test --local --cmd "python3 -c 'import os; print(len(os.listdir(\"/var/lib/cloud-api\")))'"` muss 0 zeigen.
- **Eingespielt am 17.12.2026 14:04:39Z** (`ff12d8b7…`, vorher `9c48df1e…`). Rückweg: Client aus
  `/root/backups/studio-test/studio-test.vor-7325b-20261217T140439Z`.
- **Eigene Prozesse eingespielt am 23.12.2026 09:31:42Z** (`77765610…`, vorher `1c529f37…`). Rückweg geprobt: zurück
  09:33:27Z (ein Lauf sah 1687 Prozesse), wieder vor 09:34:43Z (3 Prozesse). Sicherung:
  `/root/backups/studio-test/studio-test.vor-8274-20261223T093142Z`.
- **Einspielen am Kern nur aus `dev`** (oder einem Zweig, der darauf aufbaut). Ein älterer Zweig bringt den Client ohne
  diesen Schutz zurück. Danach prüfen, dass er wirkt: In einem Repo ergibt
  `studio-test --local --cmd "python3 -c 'import os; print(len(os.listdir(\"/var/lib/cloud-api\")))'"` die Zahl 0, und die
  Ausgabe nennt „N Datenordner verdeckt“. Zeigt sie eine andere Zahl, den alten Client aus der Sicherung zurückspielen.

### Aufteilen (große Suiten)

```ini
TEST_TEILE=6
TEST_DATEIEN=tests/test_*.py
```

- Die Dateien aus `TEST_DATEIEN` (Muster relativ zu `TEST_DIR`, mehrere durch Leerzeichen) gehen auf
  `TEST_TEILE` Prozesse. Je Teil bleiben sie sortiert (#3718).
- **Nach Dauer (#7638):** Nach jedem grünen aufgeteilten pytest-Lauf merkt sich studio-ci je Arbeitsbereich, wie lange
  jede Testdatei gerechnet hat und in welchem Teil sie lag (`~/ci/dauer/<arbeitsbereich>.json`, gemessen mit
  `--junitxml`). Beim nächsten Lauf bleibt jede Datei in ihrem Teil, solange der längste Teil voraussichtlich höchstens
  10 % länger rechnet als der kürzeste. Neue Dateien kommen in den kürzesten Teil. Sonst wird neu verteilt: die längsten
  zuerst, immer in den Teil mit der kleinsten Summe. Dateien ohne Messwert zählen mit dem Mittel.
  - Das Protokoll nennt die erwarteten Sekunden je Teil. Fehlt die Messung oder ist sie unlesbar, wird sortiert reihum
    verteilt wie früher. Eine gescheiterte Messung ändert das Ergebnis des Laufs nie.
  - **Neu messen:** die Datei des Arbeitsbereichs löschen. **Rückweg:** vorige studio-ci einspielen, die Dateien stören nicht.
  - **Grenze:** Rechnet eine einzelne Datei länger als ein Teil im Mittel, bleibt ihr Teil der längste. Der lokale
    Rückfall auf arkserver misst nicht und verteilt weiter reihum.
- Jeder Teil bekommt ein eigenes `TMPDIR` und `STUDIO_TEIL=<n>`. Wer Daten nach `$TMPDIR` schreibt (wie
  cloud-api mit `CLOUD_API_DATA_DIR`), ist damit je Teil getrennt.
- Rückgabewert 0 nur, wenn alle Teile 0 liefern. Die Ausgabe zeigt je Teil `FAILED`/`ERROR` und die letzte
  Zeile, `studio-test log <id>` die vollen Logs aller Teile.
- `TEST_OHNE` bzw. `--ohne MUSTER` (mehrfach) lässt Dateien beim Aufteilen aus, etwa solche, die Linux
  oder Git-Verlauf brauchen. Die Ausgabe nennt die Zahl.
- Für einen Lauf: `--teile N`. Steht unter den Testargumenten ein Pfad (`-- tests/test_x.py`), wird nicht
  aufgeteilt.
- Beim Rückfall auf arkserver wird genauso aufgeteilt, die CPU-Quote je Teil entsprechend kleiner.
- Auch ohne Aufteilen bekommt der Rückfall auf arkserver ein eigenes `TMPDIR` je Lauf (`studio-test-lokal-…`),
  danach ist es wieder weg (#5396). Agenten-Panes haben oft keins, sonst würde aus `$TMPDIR/daten` `/daten`.
- `pytest -n` (xdist) ist kein Ersatz: Bei cloud-api sammeln die Worker verschiedene Testlisten und
  brechen ab.

`TEST_PIP` sind zusätzliche Pakete für die Python-Umgebung auf studio. Erlaubt sind nur Paketnamen,
optional mit Extras und Versionsangabe, keine Optionen, URLs oder Pfade. Sie fließen in den
Cache-Schlüssel ein.

Ohne Datei: `requirements.txt` ergibt Python mit `python -m pytest -q`, eine `package.json` mit
`test`-Skript ergibt Node mit `npm test --`.

### Abgleich mit Produktion (Python)

`studio-test` schickt Python-Version und Paketversionen der Produktion als `.studio-test/` mit. Quelle,
in dieser Reihenfolge (#4064):

1. `TEST_PROD_VENV` bzw. `--prod-venv`, wenn gesetzt.
2. `/var/lib/agentos/prod-pakete/<repo>.json` (Ordner änderbar über `STUDIO_PROD_PAKETE`). Diese Datei
   schreibt ein Sammler (Cloud-Operator) aus dem **laufenden** venv des Dienstes auf dem Rechner, auf dem er
   in Produktion läuft; die Zuordnung kommt aus `cloud-api/.devops/tenant/kern.json`. Läuft ein Dienst auf
   mehreren Rechnern, steht der älteste Stand in `pakete`, die anderen unter `abweichung`.
   ```json
   {"dienst": "auth-api", "stand": "2026-11-26T07:30:00Z",
    "quelle": {"host": "arkturian", "unit": "auth-api.service", "venv": "/var/www/auth-api/.venv"},
    "python": "3.11", "pakete": ["fastapi==0.136.1", "starlette==1.0.0"],
    "abweichung": [{"host": "arkserver", "venv": "…", "python": "3.11", "anders": ["fastapi==0.141.1"]}]}
   ```
   Die Ausgabe nennt Rechner, Pfad und Stand, jede Abweichung als eigene Zeile.

   **Sammler** (`prod-pakete-sammler`, root auf arkserver, Timer alle 6 h um :20): Je Dienst aus `kern.json`
   liest er auf dem Zielrechner den laufenden Prozess der Unit (MainPID). Das venv kommt aus argv,
   `VIRTUAL_ENV` oder den geladenen site-packages, die Pakete aus `importlib.metadata` dieses venv. Den
   eigenen Rechner (kurzer Hostname, `--lokal`) fragt er ohne ssh ab. Der Dateiname ist der Basisname von
   `origin` im Dienstverzeichnis, sonst der Dienstname. Ein Dienst ohne Python-venv wird übersprungen.
   Scheitert eine Abfrage, bleibt die alte Datei stehen und veraltet. `--trocken` gibt nur aus.
   Einrichten: `install -m 0755 prod-pakete-sammler /usr/local/sbin/`, die `.service`- und `.timer`-Datei
   nach `/etc/systemd/system/`, dann `systemctl enable --now prod-pakete-sammler.timer`.
3. Rückfall: die venv auf arkserver (`/var/www/<repo>/venv`, `.venv` oder `/var/www/<repo>.arkturian.com/venv`;
   der Name kommt aus der Adresse von `origin`). Die Ausgabe sagt dann „Rückfall arkserver-venv“.

Ist die Datei aus 2. unlesbar, enthält ungültige Zeilen oder ist älter als 48 h, gilt ohne `--streng`
der Rückfall mit Hinweis, mit `--streng` endet der Lauf mit rc 3. Fehlt die Datei, ist das kein Fehler.

studio-ci baut die
Umgebung dann mit derselben Python-Version (falls auf studio vorhanden) und den Versionen als
`pip -c`-Vorgabe. Braucht der Arbeitsstand neuere Pakete als Produktion, löst pip die Vorgabe nicht
auf. Dann baut studio-ci ohne Vorgabe und schreibt einen Hinweis in die Ausgabe.

- **Fassungen des Repos** (#5310): Liegt `constraints.txt` im Testordner neben den requirements (cloud-api:
  `backend/constraints.txt`, #5282), installiert studio-ci jede Test-venv zusätzlich mit `-c` auf diese Datei,
  wie die Deploys. Das gilt auch ohne Paketstände aus Produktion (Läufe von mac) und im Rückfall „ohne Vorgabe“:
  Dann entfallen nur die Stände aus Produktion, die des Repos bleiben. Widersprechen sich beide, endet `--streng`
  mit rc 3. Die Datei gehört zum Cache-Schlüssel, eine Änderung baut also neu. Die Kopie liegt in der venv als
  `constraints-repo.txt`. Die Ausgabe sagt „constraints.txt des Repos: N Zeilen“. Repos ohne die Datei behalten
  ihren Schlüssel und bauen ohne Vorgabe wie bisher.
- `TEST_PROD_VENV=/pfad/zur/venv` (oder `--prod-venv`) nimmt eine bestimmte venv, `aus` schaltet den
  Abgleich ab.
- **Testwerkzeuge** aus `requirements-test.txt`, `requirements-dev.txt` und `TEST_PIP` (dazu `pytest-xdist`)
  nehmen die Version des Repos, nicht die der Produktion. Die Ausgabe nennt sie. Steht ein Paket auch in
  `requirements.txt` bzw. `requirements.lock`, gilt für es weiter die Version der Produktion.
- **Streng** (`--streng` bzw. `TEST_STRENG=1`, für das Release-Tor): Alle übrigen Pakete in genau der
  Version der Produktion, Python wie in Produktion. Geht das nicht, endet der Lauf mit rc 3 statt ohne
  Vorgabe weiterzubauen. Ein Rückfall auf arkserver findet nicht statt: Bei rc 255 oder 75 rechnet der
  Aufrufer selbst mit seiner Umgebung.
- Liegt die Produktion nicht auf arkserver und gibt es noch keine Datei aus 2., gehören die Versionen als
  `requirements.lock` ins Repo. Das ist ohnehin der gründlichere Weg.

### Testabhängigkeiten

- **Python:** `pytest` und `pytest-xdist` sind immer dabei. Was die Tests sonst brauchen, etwa
  `pytest-asyncio`, gehört in `requirements-test.txt` oder `requirements-dev.txt` neben
  `requirements.txt` oder in `TEST_PIP`. Alles fließt in den Cache-Schlüssel ein.
- **Offene Dateien:** macOS erlaubt einem Prozess standardmäßig 256. studio-ci hebt das je Lauf an
  (bis 65536), sonst brechen größere Suiten mit `Errno 24` ab.
- **Tests, die kein pytest sind** (eigenständige Skripte wie bei issue-api): `TEST_CMD` setzen.
- **Node:** Private Pakete aus GitHub Packages (z. B. `@arkturian/…`) brauchen auf studio einen
  Lese-Token. `.npmrc` geht nie mit. Ohne Token bricht `npm ci` mit 401 ab.

### Grenzen je Lauf

- **Zeit:** Vorgabe und Grenze 30 min, danach endet der Lauf mit rc 124 („Zeitlimit … überschritten“).
  Für die Rolle `takt` aus dem Zwangsbefehl nimmt der Server bis zu 45 min an (#6781). Der Client reicht dafür
  `--timeout 2700` weiter. Ältere Clients oder Server, Entwicklungsläufe und lokale Ersatzläufe begrenzen weiter
  auf 30 min. Die Wartezeit auf einen Platz bleibt getrennt. Rückweg durch Zurücksetzen der Anforderung auf
  1800 Sekunden und der beiden Programme auf die vorige Fassung.
- **Speicher (#4720):** Alle Prozesse eines Laufs zusammen dürfen höchstens `STUDIO_CI_SPEICHER_GB`
  belegen, Vorgabe 8 GB, gekappt auf 16. Gezählt wird die RSS jedes Prozesses in der Gruppe eines
  Startprozesses und jedes Nachkommen, auch mit eigener Sitzung. Bei `teile=N` gilt die Grenze für alle
  Teile zusammen. Ein Wächter misst alle 2 s. Über der Grenze beendet er den Lauf (TERM, nach 5 s KILL),
  Meldung „Speichergrenze 8 GB überschritten (gemessen M GB), abgebrochen“, **rc 123**. Am Ende jedes
  Laufs steht „Speicher höchstens X GB“.
- Den Wert setzt nur die Umgebung des Zwangsbefehls in `authorized_keys`, etwa
  `command="STUDIO_CI_SPEICHER_GB=8 /Users/agentos-ci/bin/studio-ci gate"`, nicht der Aufrufer.
  Anlass: Am 26.11. und 02.12.2026 wuchs je ein Lauf auf über 19 GB, auf einem Rechner, den wir mit P3 teilen.
- **Grenzen des Wächters:** Prozessgruppen, die er einmal bei einem Prozess des Laufs gesehen hat, zählen
  weiter, auch wenn der Elternteil endet (Doppel-Fork). Ein Doppel-Fork, dessen Elternteil schon vor der
  ersten Messung (unter 2 s) endet, bleibt unsichtbar. macOS hat für normale Benutzer weder cgroups noch
  einen Subreaper. Vor dem KILL misst er neu und trifft nur, was dann noch zum Lauf zählt.
- **Rückweg:** die vorige `studio-ci` zurück an ihren Ort (Punkt 2 unten). Es gibt keine Daten.
  Zuletzt geprobt am 02.12.2026: zurück auf ab324258 um 11:26:03Z, `studio-ci ping` ok. Wieder vor auf
  d61b1676 um 11:26:03Z, `ping` ok. Die Sicherung liegt unter `/var/root/studio-ci.vor-4720-*`.
- **Auf studio heute:** agentos-ci und agentos-release je mit `STUDIO_CI_SPEICHER_GB=8`.
  - agentos-release lief bis 02.12.2026 16:02Z mit 16. Die Release-Suite brauchte höchstens 2,8, 3,1 und 3,1 GB (6 Teile).
  - Sicherung des alten Schlüssels: `/var/root/agentos-release-authorized_keys.vor-4720c-*`.

### Kurze Tests vorziehen (#6836)

`studio-test --kurz` oder `TEST_KURZ=1` in `.devops/studio-test.conf` wählt den Kurzplatz.
Ohne Angabe bleibt der normale Weg. `--normal` überstimmt die Vorgabe. Ein ausdrücklich lokaler Lauf
bleibt lokal. Die Kombination `--kurz --local` ist ungültig.

- Auf studio gibt es für die Entwicklung einen zusätzlichen Platz (`kurz.lock`). Er bleibt auch bei
  drei belegten Plätzen und während der Takt-Suite verfügbar. Ein zweiter Kurzlauf wartet bis
  `TEST_WAIT`. Die Arbeitsbereiche tragen den Vorsatz `kurz-`.
  Für alle Plätze öffnet `take_slot` die Sperrdatei ohne Kürzen und ohne symbolischen Verweisen zu folgen.
  Bei Verbindungsabbruch gilt die Aufräumregel aus #6795. Nach 300 Sekunden entfallen die
  Schonfrist vor KILL und der erste TERM. Das Abholen hat eine eigene Frist und meldet hängende Prozesse.
- Der Server begrenzt auf vier Teile und verteilt darauf alle ausgewählten Dateien. Eine kürzere
  Frist bleibt erhalten. Die 300 Sekunden beginnen nach Erhalt des Platzes und der Arbeitsbereichssperre.
  Einrichtung und alle Teile teilen sich diese Frist. Die Übertragung und das Warten kommen hinzu.
  Auf macOS erben Einrichtung und Tests `taskpolicy -b` und nice 19. Die Speichergrenze gilt gemeinsam.
- Ablauf beendet die Prozessgruppe und erkennbare Nachkommen mit eigener Sitzung. Der Lauf meldet 124
  und verweist auf `--normal`. Kein automatischer Neustart am Kern. Wie bei normalen Läufen gilt das
  für die vom Werkzeug gestarteten Prozesse. Schon abgekoppelte, verwaiste Prozesse mit eigener
  Sitzung lassen sich über die Abstammung allein nicht sicher zuordnen.
- Aktivierung ausschließlich im Zwangsbefehl für die Entwicklung mit `STUDIO_CI_KURZ=1`.
  Vorgabe aus. Ein alter Empfänger kennt den Befehl `kurz` nicht und startet keinen längeren Lauf.
  Der Benutzer der Takt-Suite darf ihn auch bei gesetztem Schalter nicht verwenden.
- Auf studio die Dauer je bestandenem Test pro Teil mit und ohne parallele auth-api messen.
  Grenze laut Cloud-release vom 15.12.2026 je Teil +10 %. Überlappende lange Entwicklungsläufe
  machen den Vergleich unbrauchbar. Die Wiederholung steht aus.
  Zurück mit `STUDIO_CI_KURZ=0` für neue Aufrufe, für den vollständigen Rückweg beide Programme
  aus der Sicherung herstellen. Zuletzt geprobt im Labor mit `tests/test_kurzlauf_6836.py`.

### Testdatenbanken beenden (#6959)

- Auf studio verwaltet jeder Empfänger nur die eigenen Cluster unter seinem echten Home
  (`agentos-ci` oder `agentos-release`). `studio-ci` legt `~/ci/pg/<Lauf-ID>` mit 0700 an,
  sperrt es bis zum Laufende und übergibt den kurzen Pfad als `STUDIO_TEST_PG_DIR` an alle Teile.
  `cloud-api/backend/tests/wegwerf_pg.py` legt je Cluster darin ein eigenes Verzeichnis an.
  Der Pfad bleibt kurz genug für die Unix-Sockets. Es ist keine Einrichtung von Hand nötig.
- Beim Ende, auch bei Abbruch, prüft der Empfänger Prozess, Benutzer, Ordner und
  `postmaster.pid` vor dem schnellen Herunterfahren mit SIGINT. Vor dem nächsten Start
  prüft er verwaiste Laufordner, z. B. nach SIGKILL am Empfänger. Eine bestehende Sperre
  schützt laufende Tests. Ein Postmaster mit Elternprozess 1 allein belegt keinen Abbruch.
- Für alte Helfer unter `/tmp/agpg…` gilt zusätzlich Elternprozess 1, mindestens 90 Sekunden
  seit dem Start und kein anderer eigener Prozess mit diesem Ordner als Argument.
  Ohne eindeutige Zuordnung bleibt der Server unangetastet. Es gibt keinen Wechsel
  des Benutzers und keine Eingriffe an fremden Datenbanken.
- Vor der Takt-Suite werden nach dem Aufräumen alle belegten System-V-Segmente aus
  `ipcs -m` gegen `kern.sysv.shmmni` gezählt. Bei weniger als acht freien Segmenten
  endet der Lauf vor der Einrichtung mit „studio: kein Platz für Testdatenbanken“
  und rc 75 (abgewiesen). Die Takt-Suite nutzt dann wie bei vollen Plätzen den
  Runner und meldet die dort ausgelassenen Postgres- und pwsh-Tests. Eine
  fehlgeschlagene Messung liefert rc 77 mit eigener Meldung. Die Prüfung ist
  eine Momentaufnahme. Die Systemgrenzen bleiben unverändert.
- Prüfen mit `tests/test_testdatenbanken_6959.py` einschließlich Wegwerf-PostgreSQL.
  Rückweg durch Wiederherstellen des vorigen Empfängers in einer Laufpause.
  Ohne Vorgabe nutzt der Helfer weiter /tmp. Noch kein Rückweg im Betrieb geprobt.

### Abbruch und Abriss (#6795, 15.12.2026)

- **Abriss der Verbindung:** Ohne `--detach` hängt ein Lauf am ssh-Kanal (ohne pty, sshd schickt beim Abriss kein
  Signal). Ein Wächter prüft alle 0,5 s, ob stdout aufgelegt ist (`poll()` meldet `POLLHUP`, unter Linux `POLLERR`)
  oder der Elternprozess 1 geworden ist. Dann gehen stdout und stderr nach `/dev/null` (das Lauf-Log schreibt weiter),
  ins Log kommt „Verbindung zum Client weg, Lauf wird beendet (#6795)“, und der Lauf beendet sich wie bei einem SIGTERM.
  Ein Schreibfehler auf stdout löst dasselbe aus. Gemessen auf studio am 15.12.: binnen 0,5 s nach dem Abriss.
- **Signale:** SIGTERM, SIGHUP und SIGINT beenden einen Lauf über `Abbruch` (rc 143): alle Teile samt Gruppen und
  Nachkommen, wie der Speicherwächter sie kennt (TERM, nach 5 s KILL), dann Platz, Arbeitsbereich, `tmp` und Meta
  frei, Status `abgebrochen`. Auch ein Lauf, der noch auf Platz oder Arbeitsbereich wartet, endet so. Gilt auch für
  `--detach`, dort aber nur bei einem bewussten `kill`: Ein `--detach`-Lauf hängt nicht am Kanal.
- **Halter des Arbeitsbereichs:** Wer `ws/<bereich>.lock` hält, schreibt seine Lauf-ID hinein. Ein Lauf, der wartet,
  schreibt einmal „Arbeitsbereich <bereich> belegt von Lauf <id>, warte …“ ins Log.
- **Grenze:** SIGKILL auf `studio-ci` selbst lässt sich nicht abfangen; dann bleiben die Teile wie vor #6795.
- **Anlass:** Am 15.12. lief eine in GitHub abgebrochene Takt-Suite auf studio 17 min weiter, hielt den Arbeitsbereich
  `release-cloud-api` und ließ fünf Teile als Waisen zurück (Cloud-release, #6795).
- **Eingespielt am 15.12.2026** (dev 537bf9f4, mit #40): `studio-ci` `ff8f610d…` auf studio um 15:52:17Z (Sicherung
  `/Users/agentos-ci/bin/studio-ci.vor-6795-20261215T155217Z`), Client `/usr/local/bin/studio-test` `cb7a0624…` am Kern um
  15:52:23Z (Sicherung `/root/backups/studio-test/studio-test.vor-6795-20261215T155223Z`). Proben am echten Weg: Client
  um 15:53:41Z getötet, Lauf 1 s später `abgebrochen` (rc 143), keine Teile mehr, Sperre frei; SIGTERM auf `studio-ci`
  15:54:21Z, nach 2 s beendet, Client rc 143; `--detach` lief nach dem Trennen weiter (Halter-ID in der Sperrdatei) und
  räumte bei SIGTERM in 2 s auf.
- **Rückweg:** die vorige `studio-ci` zurück an ihren Ort (Punkt 2 unter „Einrichtung auf studio“), Client am Kern aus der
  Sicherung. Zuletzt geprobt am 15.12.2026: zurück 16:27:01Z (studio `bacda57f`) und 16:27:03Z (Client `7eb5e712`),
  `studio-test ping` ok; wieder vor 16:27:05Z (`ff8f610d`) und 16:27:06Z (`cb7a0624`), `ping` ok.

### Bei belegtem Platz ausweichen (#6836)

Der Client am Kern fragt vor der Übertragung, ob auf studio ein Platz für die gewählte Laufart frei
ist. Für normale Läufe zählt auch der Vorrang der Takt-Suite. Erst bei Belegung oder SSH-Fehler 255
fragt er den zweiten Empfänger `mac-ci`. Allein dessen Antwort `mac-frei` mit Status 0 wählt ihn aus.
Bei einem alten Empfänger auf studio bleibt der bisherige Zielrechner erhalten.

- Die Verteilung ist am Kern mit `STUDIO_TEST_MAC=1` einzuschalten. Ohne Schalter und mit
  `STUDIO_TEST_MAC=0` bleibt sie aus. Bei `--streng`, festem `STUDIO_TEST_HOST`, `--local`, im
  Trockenlauf oder während einer Pause greift sie ebenfalls nicht. Eine vorhandene Sperre für
  studio gilt vor der Ortswahl.
- Auf mac braucht es einen eigenen SSH-Zugang mit Zwangsbefehl `studio-ci gate`, isoliertem
  Benutzer und denselben Ausschlüssen wie auf studio. Der Zwangsbefehl setzt `STUDIO_CI_ROLLE=mac`,
  `STUDIO_CI_SCHWER` auf das vorhandene Programm `agentos-schwer` und `AGENTOS_SCHWER_ORDNER` auf
  das Verzeichnis der gemeinsamen Bausperre. Beide Pfade müssen absolut sein. Der Benutzer braucht
  Zugriff auf die bestehende Sperre und die Halter- und Vorrangvermerke. Ein eigener leerer
  Sperrordner würde den Kundenlauf nicht schützen. Vor dem Einschalten die gegenseitige Sperrwirkung
  mit einem harmlosen Auftrag nachweisen. Der Kurzplatz braucht auch hier `STUDIO_CI_KURZ=1`.
- Die Ein-Minuten-Last darf höchstens 6 sein. Der Empfänger prüft sie vor dem Abgleich, vor dem
  Start und erneut unter der Bausperre. Unbekannte Last, belegte Sperre oder wartender Vorrang
  zählen als belegt. Ein Lauf bekommt die Sperre mit `--warten 0`, höchstens vier Teile,
  `taskpolicy -b` und nice 19. Der Mac-Empfänger begrenzt die Laufzeit ab Einrichtung auf
  höchstens 600 Sekunden, bei Kurzläufen auf 300 Sekunden. Eine kürzere Vorgabe bleibt erhalten.
  Bei Fristablauf endet der Lauf mit 124. Abbruch und Freigabe der Sperre können noch Zeit brauchen.
  Die Übertragung hat je Versuch einen eigenen Arbeitsbereich. Auf mac vor dem Einschalten
  `studio-ci aufraeumen` regelmäßig über launchd mit kleinem `STUDIO_CI_WS_GB` einrichten.
  Das erfasst auch abgebrochene Übertragungen. Die Schonfrist von zwei Stunden gilt weiterhin.
  Für abgelöste Läufe wählt die Kennung mit `mac-` bei `status` und `log` den Mac.
- Sind beide Rechner schon bei der Abfrage belegt, rechnet ein normaler Vordergrundlauf am Kern.
  Kurzläufe und Hintergrundläufe bleiben dann bei studio. Die Abfrage reserviert keinen Platz.
  Gewinnt zwischen Abfrage und Start ein Bau die Sperre, kann der Lauf noch mit 75 enden. Ab dem
  SSH-Startauftrag wird im verteilten Betrieb kein zweiter Test gestartet, auch bei 75 oder
  Verbindungsabbruch. Erst den Stand prüfen.
- Tests in `tests/test_mac_6836.py` mit Ersatz für SSH, Last und Bausperre. Rückweg mit
  `STUDIO_TEST_MAC=0` am Kern, laufende Aufträge bis zum Ende belassen, danach die gesicherten
  Programme wiederherstellen. Der gemeinsame Rückweg im Betrieb steht noch aus.

### Losgelöst rechnen und trotzdem nie verwaisen (#6989, 16.12.2026)

`studio-test --detach --halten S` (60 bis 1800) startet einen Lauf, der einen Netzaussetzer übersteht und doch endet, wenn ihn niemand mehr abholt.

- **Lebenszeichen:** Jeder Aufruf von `studio-test status <id>` oder `log <id>` verlängert die Frist. Fragt `S` Sekunden lang niemand, endet der Lauf wie bei einem Abriss: Status `abgebrochen`, rc 143, im Log „niemand fragt mehr nach diesem Lauf“. Platz, Arbeitsbereich und Vorrang sind dann frei.
- **Bis zur ersten Nachfrage** gelten höchstens 90 s (`HALTEN_ANFANG_S`). Ging die Antwort auf den Start verloren, kennt niemand die Lauf-ID, und ein zweiter Versuch muss nicht lange auf den Arbeitsbereich warten.
- **`status`** nennt einen losgelösten Lauf `verloren`, wenn sein Prozess weg ist, ohne ein Ergebnis zu hinterlassen, etwa nach einem Neustart von studio.
- Ohne `--halten` bleibt `--detach` wie bisher.
- **Reihenfolge beim Einspielen:** zuerst `studio-ci` auf studio, dann `studio-test` am Kern. Ein altes `studio-ci` lehnt `halten=` ab („run: Argumente“), es startet dann nichts.
- **Rückweg:** die vorige Fassung beider Programme aus der Sicherung. Vorher muss `suite.yml` der cloud-api wieder ohne `--halten` laufen.
- **Grenze:** Ein SIGKILL auf `studio-ci` lässt die Teile stehen, wie bei #6795.
- **Anlass:** Am 16.12. riss um 03:44Z die Verbindung der Takt-Suite nach 10 min, der ganze Lauf war verloren.
- Tests: `tests/test_halten_6989.py`.

### Eigenen Lauf beenden (#8759, 26.12.2026)

`studio-test stopp <lauf-id>` beendet einen hängenden Lauf auf studio (oder mac), mit und ohne `--detach`. Die Lauf-ID
steht in der ersten Zeile der Ausgabe („Lauf <id> · Platz …“).

| Ausgang | rc |
|---|---|
| beendet, Platz, Arbeitsbereich und `tmp` sind frei | 0 |
| war schon zu Ende, oder sein Prozess ist ohne Ergebnis weg | 0 |
| fremder Lauf, Lauf ohne Starter, Rolle `takt` | 4 |
| unbekannte Lauf-ID | 3 |
| nach 40 s noch nicht beendet | 1 |

- **Starter:** Der Client schickt `von=<agent>` mit, es steht im Laufstand (`status`, Feld `von`). Der Name kommt aus dem
  Bot-Home (`CLAUDE_CONFIG_DIR`, `CODEX_HOME`), sonst aus `CLOUD_SESSION_NAME`, `AGENT_NAME` oder tmux, nie aus dem
  Benutzernamen. Ohne Namen läuft der Test wie bisher, lässt sich so aber nicht beenden.
- **Grenze:** Alle Agenten eines Rechners nutzen denselben Schlüssel. Die Prüfung schützt vor Versehen, sie ist keine
  Anmeldung.
- **Weg:** derselbe wie beim Abriss (#6795), SIGTERM an die `pid` des Laufs. Status danach `abgebrochen`, rc 143.
- **Richtige `pid`:** Der Laufprozess sperrt sein Log (`flock`) und schreibt erst danach die `pid`. Ist die Sperre frei,
  gibt es ihn nicht mehr, und es geht kein Signal hinaus, auch wenn die `pid` neu vergeben ist. Seither steht die `pid`
  auch bei Läufen ohne `--detach` im Stand, und `status` nennt auch sie `verloren`, wenn ihr Prozess weg ist.
- **Takt-Suite:** läuft unter einem eigenen Benutzer, den Agenten nicht erreichen, und `stopp` lehnt in der Rolle `takt` ab.
- **Grenze:** Meldet studio sich als ungesund (rc 255), geht auch `stopp` nicht.
- **Reihenfolge beim Einspielen:** zuerst `studio-ci` auf studio, dann die Clients (Kern, mac). Ein altes `studio-ci` lehnt
  `von=` ab („run: Argumente“), es startet dann nichts. **Rückweg** umgekehrt: zuerst die Clients, dann `studio-ci`.
- Tests: `tests/test_stopp_8759.py`.

### Vorrang der Takt-Suite (#6518, 13.12.2026)

Jeder Benutzer hat eigene Plätze. Ohne Abstimmung verdrängten Entwicklungsläufe (`agentos-ci`) die Takt-Suite (`agentos-release`), Teile liefen in die Grenze von 1800 s.
- Ein Lauf mit `STUDIO_CI_ROLLE=takt` hält eine geteilte Sperre auf `/Users/Shared/agentos-ci/takt.lock` (`STUDIO_CI_VORRANG`). Ein normaler Entwicklungslauf prüft sie vor der Lauf-ID (auch mit `--detach`), während er auf einen Platz wartet, mit dem Platz und noch einmal nach der Sperre seines Arbeitsbereichs, vor dem Setup: Ist sie gehalten, endet er mit rc 75 und „Takt-Suite laeuft auf studio …“. Ohne `--detach` rechnet der Client ihn wie bei vollen Plätzen auf arkserver, mit `--detach` bekommt der Aufrufer rc 75 und den Grund. Ein Lauf, der so oder wegen voller Plätze nie begann, steht im Status als `abgewiesen` mit rc.
- Die Rolle setzt nur der Zwangsbefehl in der root-eigenen `authorized_keys` von agentos-release: `command="STUDIO_CI_ROLLE=takt STUDIO_CI_SPEICHER_GB=8 /Users/agentos-ci/bin/studio-ci gate",…`.
- Aufhalten kann ein Entwicklungslauf die Suite nicht: Sie versucht die Sperre höchstens 5 s lang (`VORRANG_WARTEN_S`) und läuft notfalls ohne Vorrang weiter (Hinweis „Vorrang der Takt-Suite nicht gesetzt“).
- **Nacheinander prüfen (seit 16.12.2026):** Entwicklungsläufe prüfen mit einer kurzen exklusiven Sperre. Prüften zwei im selben Augenblick, hielt einer den anderen für den Takt und gab mit rc 76 auf. Gemessen: rund 10 % Fehlmeldungen bei drei Prüfern, und ein Takt verlor in 3 von 32 Versuchen seinen Vorrang. Jetzt stehen Prüfer an `~/ci/slots/vorrang-pruefung.lock` an. Tests: `tests/test_vorrang_wettlauf_6989.py`.
- **Einrichten:** `install -d -o root -g wheel -m 0755 /Users/Shared/agentos-ci` und `install -o agentos-release -g staff -m 0644 /dev/null /Users/Shared/agentos-ci/takt.lock`, dann den Zwangsbefehl von agentos-release um `STUDIO_CI_ROLLE=takt` ergänzen.
- **Rückweg:** `STUDIO_CI_ROLLE=takt` aus dem Zwangsbefehl nehmen; ohne gehaltene Sperre ändert sich nichts.
- **Auf studio seit 13.12.2026 15:16Z** (Gate 1ef5bc7c, Sicherungen `/var/root/studio-ci.vor-6518-20261213T151649Z` und `/var/root/agentos-release-authorized_keys.vor-6518-20261213T151649Z`). Rückweg des Gates zuletzt geprobt am 13.12.2026: zurück auf afdd786a um 15:17:01Z, `ping` ok; wieder vor auf 1ef5bc7c um 15:17:03Z, `ping` ok.
- **Live-Probe 13.12.2026:** Sperre als agentos-release gehalten. Entwicklungslauf ohne `--detach`: Grund, Rückfall auf arkserver, rc 0. Mit `--detach`: Grund, rc 75. Ohne Sperre lief derselbe Lauf auf studio.
- Tests in `tests/test_studio_ci_vorrang_6518.py` und `tests/test_takt_vorlauf_6836.py`.

### Takt vormerken (#6836)

Der Sammler meldet den Takt bereits vor dem Sammeln über den Alias `studio-vorlauf` an.
Sein eigener Schlüssel bei agentos-release bekommt den Zwangsbefehl
`restrict,command="STUDIO_CI_ROLLE=vorlauf STUDIO_CI_SPEICHER_GB=8 /Users/agentos-ci/bin/studio-ci gate"`.
Diese Rolle kennt ausschließlich `studio-ci ping` und `studio-ci vormerken RUN_ID RUN_ATTEMPT`.
Beide Kennungen stammen aus GitHub und bestehen aus 1 bis 19 Dezimalstellen ohne führende Null.
Die Rolle `takt` erneuert die Vormerkung beim Vorbereiten über `studio-release` und löscht sie mit
`studio-ci freigeben RUN_ID RUN_ATTEMPT` nach dem Lauf oder beim Halt. Bei Fehler läuft der Takt mit Warnung weiter.

Cloud-Operator legt vor dem Einschalten neben `takt.lock` den Ordner
`/Users/Shared/agentos-ci/vorlauf` an (agentos-release, Modus 0755, Elternordner weiter root).
Jeder Versuch hat eine leere Datei `RUN_ID-RUN_ATTEMPT`. Ihre Änderungszeit auf studio zählt.
Nach 35 Minuten verfällt sie, beim nächsten Vormerken wird sie entfernt. Die Benutzer benötigen
keine gemeinsame Schreibberechtigung. Zuerst beide Empfänger aktualisieren, dann den Schlüssel einrichten
und `ping` über eine frische Verbindung prüfen. Erst danach den Release-Workflow einschalten.

Eine Vormerkung wirkt auf die Vergabe normaler Plätze und den Start vor der Einrichtung.
Erst wenn die Suite die gemeinsame Sperre bei zwei aufeinanderfolgenden Prüfungen hält,
beendet der Empfänger laufende normale Tests geordnet wie bei einem Abbruch (#6795).
Eine eigene Prozessgruppe umfasst die Einrichtung und alle Teile. Damit zählt auch die Einrichtung
zur Zeitgrenze. Der Empfänger gibt Platz und Arbeitsbereich frei und meldet den Abbruch mit 76.
Kurzläufe und der Mac bleiben unabhängig. Bereits vor dem Einspielen gestartete Empfänger
kennen die Regel noch nicht.

Für den Rückweg zuerst die Workflow-Schritte zurücknehmen, dann beide Empfänger aus der Sicherung
wiederherstellen und den Vorlauf-Schlüssel entfernen. Auf beiden Wegen `ping` prüfen.
Der Rückweg für den Vorlauf steht im Betrieb noch aus.

### Plätze am Kern (#6589, 14.12.2026)

Am Kern rechnen höchstens **3** Läufe zugleich lokal. Das gilt für den Rückfall und für `--local`; mac (agentos-schwer) und studio sind davon unberührt.

- **Anlass:** Am 14.12. war studio durch die Takt-Suite belegt, und 26 pytest liefen gleichzeitig in `agent-tests.slice`. Die Platte stand bei io some 92–97 %, der Kapazitäts-Sammler lief in seine Zeitgrenze, und ein Neustart von project-gate hing 25 s. Die Slice drosselt nur CPU, IO lässt sich dort nicht begrenzen (der Benutzer-Manager delegiert kein io, der Kern hat mq-deadline).
- **So geht es:**
  - Je Platz gibt es eine Sperrdatei `/run/lock/studio-test/platz-1` … `platz-3` mit `flock`. Der Ordner ist 1777 wie `/run/lock`, die Dateien sind für alle lesbar.
  - Der Lauf nimmt den ersten freien Platz. Der Dateideskriptor geht an den Testprozess (bei `--teile` an jeden Teil) mit. Der Platz bleibt also belegt, bis der Test wirklich endet, auch wenn studio-test vorher abbricht.
  - Sind alle Plätze belegt, meldet der Lauf „alle 3 Plätze am Kern belegt“ und prüft alle 2 s erneut, höchstens 30 min lang. Danach startet nichts, und der Aufrufer bekommt rc 75 mit dem Hinweis auf `--detach`.
  - Ist der Ordner nicht nutzbar, startet ebenfalls nichts (rc 75, „Plätze am Kern nicht lesbar“). Ungebremst läuft nichts.
  - `timeout -k 60` wie auf mac (#6575): Ein Lauf, der TERM ignoriert, endet 60 s nach dem Zeitlimit hart und gibt seinen Platz frei.
- **Prüfen:** `for f in /run/lock/studio-test/platz-*; do flock -n "$f" true && echo "$f frei" || echo "$f belegt"; done`. Wer einen Platz hält, zeigt `fuser -v /run/lock/studio-test/platz-*` (nur eigene Prozesse ohne root).
- **Grenze:** Ein Lauf mit `--teile k` zählt als ein Platz, seine Teile teilen sich die CPU-Quote des Laufs.
- **Rückweg:** die vorige Fassung von `studio-test` installieren. Die Sperrdateien sind flüchtig und stören die alte Fassung nicht.
- Tests: `tests/test_studio_test_plaetze_6589.py`.

### Nicht als root (#6012, 10.12.2026)

`studio-test` bricht als root (effektive UID 0) sofort ab: rc 1, Meldung „läuft nicht als root (#6012)“. Das gilt für jeden Weg, also `--local`, den Rückfall auf arkserver bzw. mac, studio und `status`/`log`/`ping`. Es gibt keinen Schalter zum Umgehen.

Anlass: Am 10.12. lief die cloud-api-Suite per `studio-test --local` als root am Kern. Ein `rm -f /dev/null` in einem Test löschte das Gerät, Agenten, git und Forgejo waren gestört (#6001). Als normaler Benutzer scheitert so ein `rm` folgenlos. Aufrufen deshalb immer als alex bzw. als Agent, nie unter `sudo` oder in einer root-Sitzung.

### Pause am Kern (02.12.2026)

Der Betrieb kann alle `studio-test`-Läufe am Kern anhalten, etwa bei hoher Last oder während einer Release-Suite.
- **Schalten:** Datei `/etc/studio-test/studio-test.pause` (root, 0644) mit einer Zeile Grund, z. B. „bis Takt 23 live ist“.
  Der Ordner gehört root (0755). Bis 20.12.2026 lag die Datei in `/var/lib/agentos`, kurz in `/var/lib/studio-test`, siehe #7815 unten.
- **Wirkung:** Jeder Lauf endet sofort mit rc 75 und der Meldung `studio-test: pausiert: <Grund>. Bitte später erneut versuchen.`
  - Das gilt auch für `--local`, `--detach` und `-n`.
  - Es gibt keinen Abgleich und keinen Rückfall auf arkserver.
  - `status`, `log` und `ping` gehen weiter.
- **Freigeben:** Datei löschen. Ist sie da, aber nicht lesbar, gilt der Lauf als pausiert.
- **Nicht während `RELEASE_SUITE_ORT=studio` setzen:** `ping` geht durch, aber `studio-test --streng` in `release.yml` bekäme rc 75 und lenkte die Takt-Suite selbst auf `lokal` um. Für studio als Ganzes ist die Sperre (c) der richtige Schalter.
- **Die Release-Suite** ruft `studio-test` nur mit `RELEASE_SUITE_ORT=studio` auf. Bei `lokal` berührt die Pause sie nicht.
- **Test:** `tests/test_studio_test_pause.py`.

### Schutz für studio (#4758, 02.12.2026)

Anlass: Am 02.12. hing auf studio das Dateisystem rechnerweit (auch `mount`, `top`, `launchctl`), bis der Watchdog den Rechner neu startete. Unsere Läufe waren Opfer, nicht Ursache. Sie sollen aber nicht mithängen und nichts nachschieben.
- **a) Gesundheitsprobe im Gate** (`studio-ci`):
  - Vor dem Anlegen der Arbeitsordner prüft das Gate das Heimverzeichnis mit `stat`, die eingehängten Laufwerke mit `mount` und die Prozessliste mit `ps`. Vormerken und Freigeben bleiben ausgenommen.
  - Ab fünf verschiedenen Prozessen im Zustand U prüft das Gate zweimal im Abstand von je zwei Sekunden nach (#8720). Sobald weniger als fünf der ursprünglichen PIDs in allen bisherigen Messungen in U waren, ist die Probe bestanden. Nur fünf oder mehr gemeinsame PIDs in allen drei Messungen sperren den Lauf. Kurze Spitzen beim Start mehrerer Programme haben vorher schon beim ersten Treffer die Ausweichrechnung ausgelöst.
  - Jeder Befehl hat höchstens 3 s Wartezeit. Für die gesamte Probe einschließlich der Pausen gilt ein Zeitbudget von 9 s. Fehler und eine leere oder unlesbare Prozessliste sperren den Lauf. Gezählt werden Stichproben, die Zustände dazwischen sieht das Gate nicht.
  - Schlägt eins davon an, endet das Gate mit rc 255 und `studio-ci: ungesund, kein Lauf: <Grund>`.
  - Für studio-test und `suite.yml` heißt das „nicht erreichbar“: Sie rechnen selbst auf arkserver.
  - Ein Prüfprozess, der im Dateisystem hängt, wird nicht abgewartet.
- **b) Vorrang:** Läufe starten mit `taskpolicy -c utility` und `nice`. Jaschas Arbeit geht vor, die Läufe nutzen aber alle Kerne.
  - Erst war es `-b`. Das legt die Läufe unter macOS auf die Effizienzkerne und drosselt die Platte. Die Takt-Suite von Takt 23 brauchte damit über 30 min statt 9 min (rc 124 bei 71–82 %), deshalb seit 02.12. 17:0xZ `utility`.
- **c) Sperre am Kern** (`studio-test`):
  - Liegt `/etc/studio-test/studio-gesperrt` (eine Zeile Grund) vor, rechnen Läufe sofort gedrosselt auf arkserver. Mit `--streng` bekommt der Aufrufer rc 255.
  - `ping` endet mit 255, also rechnet auch die Release-Suite auf dem Runner.
  - `status` und `log` gehen weiter.
  - Freigeben: Datei löschen. Die Pause (siehe oben) geht der Sperre vor.
- **Test:** `tests/test_studio_schutz_4758.py` prüft auch wechselnde PIDs, dauerhaft gleiche PIDs und Zeitgrenzen. Rückweg für #8720 über die gesicherte Fassung von `studio-ci` (SHA-256 beginnt mit `2a1db064`) und `studio-test ping`. Der Client bleibt unverändert.

### Kundenbenutzer rechnen lokal (#7815, 20.12.2026)

Kundenagenten am Kern (Gruppe `agentos-agents`) rechnen ihre Tests nie auf studio, sondern immer gedrosselt am Kern.
studio ist ein fremder Knoten mit geteilten Caches, Kundencode gehört nicht dorthin (Entscheidung Cloud-Operator,
Kern-Sperre P62).
- **Erkennung:** Der Aufrufer ist primär oder zusätzlich in der Gruppe `agentos-agents` (gid aus der Gruppendatenbank).
  Der Schlüssel für studio zählt nicht als Merkmal. Ein Konto des Betriebs ohne Schlüssel behält mit `--streng` sein rc 255.
- **Wirkung:** Jeder Lauf geht wie `--local`. `--kurz`, `--detach` und `--streng` entfallen mit Hinweis. Es gibt keinen
  Abgleich und keinen ssh-Aufruf nach studio. Die erste Zeile lautet
  `studio-test: Kundenbenutzer (Gruppe agentos-agents): rechnet lokal am Kern, nicht auf studio (#7815)`.
- `ping`, `status` und `log` enden für Kunden mit rc 255 und derselben Zeile.
- **Die Pause gilt auch für Kunden** (rc 75), auch wenn sie da, aber nicht lesbar ist. Die Sperre betrifft sie nicht.
- **Anlass:** Pause und Sperre lagen in `/var/lib/agentos`. Den Ordner sperrt die Kern-Sperre für `agentos-agents`
  (`group:agentos-agents:---`). Jeder Lauf eines Kunden endete deshalb mit „pausiert“, auch `--local`. Seitdem liegen
  beide in `/etc/studio-test`.
- **Nicht unter `/var/lib`:** `kern-agenten-sperre` sperrt stündlich jeden Ordner `/var/lib/*`, der keinem Paket gehört,
  für `agentos-agents`. Der erste Ort `/var/lib/studio-test` war deshalb eine Stunde nach dem Einspielen wieder zu
  (20.12., 21:04Z), und Kunden waren wieder „pausiert“. `/etc` sperrt sie nicht, und die Pause übersteht einen Neustart.
- **Einrichten am Kern:** `install -d -o root -g root -m 0755 /etc/studio-test`. Liegt noch eine Datei in
  `/var/lib/studio-test` (`studio-test.pause`, `studio-gesperrt`), wird sie dorthin verschoben, danach der alte
  Ordner entfernt.
- `prod-pakete` bleibt in `/var/lib/agentos` und ist für Kunden nicht lesbar. Der lokale Weg braucht es nicht.
- **Test:** `tests/test_kundenbenutzer_7815.py`, dazu eine Probe am Kern mit einem Wegwerf-Benutzer in der Gruppe.

### Auf mac (#4942, 03.12.2026)

Auch auf mac (Alex' Mac, 16 GB) schicken die Agenten ihre Tests mit `studio-test` nach studio. Anlass war mehrfaches
Auslagern auf mac, wenn zwei Suiten gleichzeitig liefen.
- **Verbindung:** eigener Schlüssel `~/.ssh/studio_ci_mac_ed25519` und ssh-Block `studio-ci` wie am Kern
  (`localhost:3342` über den Hub, Benutzer `agentos-ci`). Auf studio hat der mac-Schlüssel eine eigene Zeile in
  `authorized_keys`, mit demselben Zwangsbefehl und `from="127.0.0.1,::1"`. So lässt sich jeder Rechner einzeln sperren.
- **Client:** `~/.local/bin/studio-test` (dieselbe Datei wie am Kern).
- **Rückfall unter macOS** (rc 255, Sperre, `--local`): Es gibt kein systemd und kein ionice. Deshalb läuft der Rückfall so:
  `agentos-schwer --name studio-test:<repo> --warten 30 -- nice -n 15 taskpolicy -b timeout -k 60 <s> <befehl>`.
  `-k 60` (#6575): Ein Lauf, der TERM ignoriert, endet 60 s nach dem Zeitlimit hart und gibt die Sperre frei. Mit
  der Vorrangklasse von `agentos-schwer` (agentos-betrieb) bringt die Abnahme einen laufenden Entwicklerlauf zur
  Abgabe (Name `studio-test:*`).
  - `agentos-schwer` lässt höchstens einen schweren Job zugleich laufen (#3924). Ist die Sperre nach 30 min noch belegt,
    startet nichts, und der Aufrufer bekommt rc 75 (später erneut).
  - `taskpolicy -b` legt den Lauf auf Hintergrund-QoS, das drosselt CPU und I/O.
  - Lokal wird nicht in Teile aufgeteilt.
  - Fehlt `agentos-schwer`, nur `nice` und `taskpolicy` mit Hinweis.
- **Pause und Sperre** liegen unter macOS in `~/Library/Application Support/arkturian/studio-test/`
  (`studio-test.pause`, `studio-gesperrt`), weil es dort kein `/etc/studio-test` gibt. Gesetzt werden sie wie am Kern.
  Für eine Sperre von studio gilt also: am Kern und auf mac je die Datei anlegen.
- **Grenze:** Die Paketstände der Produktion (`/var/lib/agentos/prod-pakete`) gibt es nur am Kern. Auf mac rechnet
  studio-test ohne Vorgabe aus Produktion, mit Hinweis. Die `constraints.txt` des Repos gilt trotzdem (#5310).
- **Test:** `tests/test_studio_test_mac_4942.py`. Linux bleibt unverändert, das prüft ein eigener Fall.

### Was nie mitgeht

`.git` (auch als Datei in einem git worktree), `node_modules`, `.venv`, `venv`, `.env*`, `*.key`, `*.pem`, `*.p12`, `secrets/`,
`.secrets/`, `.npmrc`, `.pypirc`, `*.db`, `*.sqlite*`, `dist/`, `build/` sowie alles aus
`.gitignore`. Dateien über 50 MB werden nicht übertragen. Tests müssen ohne Zugangsdaten laufen.

### Caches auf studio

- **Python:** venv je Hash von `requirements.lock`, `requirements*.txt`, `TEST_PIP` und der Python-Version
  unter `~/ci/cache/venv/`. Gibt es eine `requirements.lock`, wird sie statt `requirements.txt` installiert.
  `pytest` und `pytest-xdist` sind immer dabei.
- **Browser (#7423):** nur mit `TEST_BROWSER`, unter `~/ci/cache/ms-playwright/`, siehe oben.
- **Node:** `npm ci` je Hash von `package.json` und `package-lock.json` unter `~/ci/cache/node/`.
  Der Arbeitsbereich bekommt einen APFS-Klon (`cp -c`), sofort und ohne Platzbedarf. Lokale
  `file:`-Abhängigkeiten (etwa `vendor/*.tgz`) kommen mit und zählen zum Cache-Schlüssel.
- `studio-ci aufraeumen` löscht Läufe und Arbeitsbereiche nach 3 Tagen ohne Nutzung, Caches nach
  7 Tagen ohne Nutzung. Er wartet zuerst bis zu 60 Minuten auf das Ende einer Takt-Suite; rechnet sie dann noch, räumt
  erst der nächste Lauf auf. Jeder Lauf, der eine venv oder `node_modules` nimmt, setzt die Zeit an ihrem Ordner und
  sperrt ihn geteilt bis zu seinem Ende; gelöscht wird nur unter der exklusiven Sperre und nach neuer Prüfung der Zeit.
  Bis 24.12.2026 zählte nur die Bauzeit, und der Aufräumer nahm einer laufenden Takt-Suite die Umgebung weg (#8184).
  Die Nutzung eines Arbeitsbereichs (Sync oder Lauf) steht als Marke unter `~/ci/ws-genutzt/`,
  außerhalb des Arbeitsbereichs, weil rsync `--delete` darin aufräumt. Liegen die übrigen Arbeitsbereiche
  zusammen über `STUDIO_CI_WS_GB` (Vorgabe 40), gehen die am längsten ungenutzten, bis die Grenze hält,
  nie einer aus den letzten 2 Stunden. Ein Fehler beim Löschen endet mit rc 1 und steht auf stderr.
- **Reste (#6698):** Danach gehen verwaiste Sperrdateien `~/ci/ws/<name>.lock`. Verwaist heißt: Der
  Arbeitsbereich fehlt nachweislich (jeder andere Lesefehler wird gemeldet, gelöscht wird dann nichts), und
  die Datei ist älter als 3 Tage. Gelöscht wird unter der exklusiven Marke. Außerdem geht alles direkt unter
  `~/ci/tmp`, das älter als 3 Tage ist: Lauf-Ordner abgebrochener Läufe und lose Testreste.
  - `tmp` ist dabei über einen Deskriptor gebunden.
  - Jeder Eintrag wird zuerst unter einen Zufallsnamen `.studio-ci-weg-…` beiseitegelegt und dort noch einmal
    geprüft. Eine frische Datei unter dem alten Namen kommt per `link` zurück und ersetzt dabei nichts. Ein
    frischer Ordner oder ein inzwischen belegter Name: Der Eintrag bleibt beiseite, gemeldet mit Ablageort (rc 1).
  - Gelöscht wird über Deskriptoren, nie über einen Link. Rechte ändert der Aufräumer nur per `fchmod` am
    gebundenen Ordner. Ein eigener Ordner ohne Leserecht (Modus 000 oder 300, Tests legen solche an) bekommt vorher
    u+rwx, nie über einen Link (#8184). Ein fremder bleibt stehen und wird gemeldet.
  - `kein-xdg` bleibt. Ist `~/ci/tmp` kein Ordner, wird dort nichts gelöscht (rc 1).
- **Chrome-Kopien (#8184, nur macOS):** Google Chrome legt bei jedem Start eine Kopie von sich unter
  `…/X/com.google.Chrome.code_sign_clone` ab. Endet Chrome hart, bleibt sie liegen (am 23.12.2026 rund 5.600). Kopien
  älter als 24 Stunden gehen, höchstens 400 je Lauf und höchstens 10 Minuten, damit `fseventsd` nicht anwächst. Gezählt
  werden Versuche, die Frist gilt vor jedem einzelnen Löschen. Eine angefangene Kopie geht im nächsten Lauf weiter; war
  ihre oberste Ebene schon berührt, ist ihre mtime neu, und sie geht erst nach 24 Stunden.
- **Absturzberichte von Chrome (#8184):** Jeder Lauf setzt `BREAKPAD_DUMP_LOCATION` auf seinen Ordner
  `~/ci/tmp/<lauf>/absturz`. Stürzt der Test-Browser ab, liegt der Bericht dort und geht am Ende mit dem Lauf. Ohne die
  Variable schreibt Chrome nach `~/Library/Application Support/Google/Chrome/Crashpad` (bis 24.12.2026 rund 7.300 mit
  11,4 GB). Der Aufräumer kann dort nichts löschen: Als LaunchDaemon bekommt er dort `PermissionError`, über SSH
  nicht (geprobt 24.12.2026, vermutlich der Datenschutz von macOS). Startet ein
  Test Chrome mit einer eigenen Umgebung ohne diese Variable, landen die Berichte wieder dort.
- **Sperrdatei je Lauf:** `Lock` öffnet ohne Linkfolge, ohne Kürzen und ohne Warten an einer FIFO. Es nimmt
  nur eine eigene reguläre Datei an. Ein Link, eine FIFO oder ein Hardlink bricht ab. Hat der Aufräumer die
  Datei entfernt, während ein Lauf wartet, sperrt der Lauf nach dem `flock` die neue Datei.
- **Sperre je Arbeitsbereich:** Die Marke ist zugleich die Sperre. Sync (Gate, über `execv` bis rsync endet)
  und Lauf (bis zum Ende, mit `--detach` im Kindprozess) halten sie geteilt. Der Aufräumer nimmt sie
  exklusiv ohne Warten, misst darunter neu und überspringt einen belegten Bereich. Marken und ihr Ordner
  werden ohne Linkfolge geöffnet. Sind `ci`, `ws` oder `ws-genutzt` ein Link, bricht `studio-ci` ab.
- **Ein Arbeitsbereich je Worktree:** Der Client benennt ihn `<agent>-<ordnername>`. Jeder neue Worktree
  ist also ein eigener voller Arbeitsbereich (am 14.12.2026 kamen so 326 an einem Tag dazu, rund 22 GB).
  Einen gemeinsamen je Agent und Repo gibt es bewusst nicht: Gegenproben laufen aus zwei Worktrees
  gleichzeitig (alt gegen neu) und würden sich überschreiben. Die Obergrenze hält den Platz trotzdem fest.

### Einrichtung auf studio (Cloud-Operator)

1. Benutzer `agentos-ci`: kein Admin, kein Zugriff auf fremde Bereiche. Homebrew-`python3.13`,
   `node`/`npm` und `rsync` 3.x müssen für ihn ausführbar sein.
2. `studio-ci` nach `/Users/agentos-ci/bin/studio-ci`, Besitzer `root:wheel`, Modus `0755`.
3. `~agentos-ci/.ssh/authorized_keys`, Besitzer `root`, für agentos-ci nicht schreibbar:

   ```
   command="/Users/agentos-ci/bin/studio-ci gate",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIABRw8x5FsuDypgDzOwWBJoWHYeaxp9QE8Ys8crtkLa2 studio-test@arkserver (#3999)
   ```

   Warum root-eigen: Tests führen Code des Repos als agentos-ci aus. Gehören `authorized_keys` oder
   das Gate dem Benutzer, könnte ein Test den Zwangsbefehl entfernen.
4. Aufräumen per launchd: die zwei Dateien aus `launchd/` nach `/Library/LaunchDaemons/` (`root:wheel`, 0644), dann
   `launchctl bootstrap system <datei>`. Seit 23.12.2026 alle drei Stunden (#8184), `agentos-ci` um :17, `agentos-release`
   um :47 (01, 04 … 22 Uhr Ortszeit), vorher einmal täglich um 04:17 und 04:27. Ein Lauf für `agentos-ci` dauerte bisher rund elf
   Minuten. `launchctl bootout` bricht einen laufenden Lauf ab, also vorher nachsehen. **Rückweg:** Sicherungen
   `/Users/alex/agentos-backups/com.arkturian.studio-ci-aufraeumen*.plist.vor-8184-20261223`.

### Einrichtung auf arkserver (GitHub)

```bash
sudo install -o root -g root -m 755 devops-tools/studio-test/studio-test /usr/local/bin/studio-test
```

`~/.ssh/config` von alex:

```
Host studio-ci
  HostName localhost
  Port 3342
  User agentos-ci
  ProxyJump arkturian
  IdentityFile ~/.ssh/studio_ci_ed25519
  IdentitiesOnly yes
```

### Pipeline-Benutzer `agentos-release` (Release-Suite)

Für Ergebnisse, die über `main` entscheiden, gilt `agentos-ci` nicht (gemeinsame Caches der Agenten). Die
Pipeline nimmt einen eigenen Benutzer auf studio mit demselben `studio-ci`:

- **studio:** Benutzer `agentos-release`, eingerichtet wie `agentos-ci` (Punkte 1 bis 4 oben), eigene
  `authorized_keys` mit dem Schlüssel des Runners. `studio-ci` rechnet mit `Path.home()`, Caches und
  Arbeitsbereiche liegen getrennt unter `~agentos-release/ci`. Kein gegenseitiger Lesezugriff.
- **Runner auf arkserver** (`github-runner`): Schlüssel `~/.ssh/studio_release`. Der Sprung über arkturian
  nimmt das vorhandene Konto `studio-deploy` (darf nur nach `127.0.0.1:3342`), nie einen Schlüssel von alex.
  `~github-runner/.ssh/config`:

  ```
  Host studio-release
    HostName localhost
    Port 3342
    User agentos-release
    IdentityFile ~/.ssh/studio_release
    IdentitiesOnly yes
    HostKeyAlias studio
    ProxyCommand ssh -i ~/.ssh/studio_deploy -o IdentitiesOnly=yes -o BatchMode=yes -W 127.0.0.1:3342 studio-deploy@arkturian.com
  ```

- **Im Workflow:** derselbe Client, nur Host und Name des Arbeitsbereichs gesetzt:

  ```yaml
  - name: Suite auf studio
    env:
      STUDIO_TEST_HOST: studio-release
      AGENT_NAME: release
    run: studio-test --streng --teile 6 -- --tb=no -rfE
  ```

  Der Exit-Code ist das Ergebnis. Mit `--streng` gibt studio-test bei rc 255 (nicht erreichbar) oder 75
  (voll) diesen Wert zurück, die Pipeline rechnet dann selbst. rc 3: Umgebung nicht wie in Produktion.

### Portal-Benutzer `agentos-portal` (Browser-Prüfungen, #8465)

Die Browser-Prüfungen des Portals rechnen auf studio unter einem dritten Konto. Ihr Ergebnis zählt für ein
Portal-Release (#8317), für kein anderes.

- **Warum ein eigenes Konto:** `studio-ci` trennt Läufe desselben Benutzers nicht. Unter `agentos-release` könnte ein
  Portal-Zweig, der noch nicht auf `main` steht, Arbeitsordner und Python-Umgebung der Takt-Suite ändern. Unter
  `agentos-ci` testen alle Agenten.
- **Rolle `portal`:** im Programm kein eigener Fall, also ein normaler Lauf. Er nimmt keine Takt-Sperre, weicht dem Takt (75
  vor dem Start, 76 im Lauf) und darf nichts vormerken oder freigeben. Ein kurzer Lauf (`--kurz`, höchstens 300 s, eigener
  Platz) rechnet auch neben einer Takt-Suite. Festgehalten in `tests/test_rolle_portal_8465.py`.
- **Grenzen:** ein normaler Platz und der Kurzplatz, 8 GB je Lauf, 10 GB für Arbeitsbereiche. Einen zweiten Platz gibt es
  erst nach einer Messung unter Last: studio hat 64 GB, dort läuft P3.
- **Einrichten, prüfen, Rückweg** (als root auf studio, Ordner `devops-tools/studio-test`):
  `portal-konto.sh einrichten < studio_portal_ed25519.pub`, `portal-konto.sh pruefen`, `portal-konto.sh entfernen`.
  `pruefen` probiert die Sperren auch als das Konto selbst. `entfernen` lässt das Home liegen und zeigt, was darin ist.
  Es wartet auf laufende Prüfungen (75) und beendet leere SSH-Sitzungen: `studio-test` hält seine Verbindung 15 min offen,
  und darüber ginge sonst auch ohne Schlüssel noch ein Aufruf. Eingerichtet und Rückweg zuletzt geprobt am 24.12.2026, 18:04Z.
- **Zugang am Kern:** Schlüssel `~/.ssh/studio_portal_ed25519` von alex, 0600, `~/.ssh/config`:

  ```
  Host studio-portal
    HostName localhost
    Port 3342
    User agentos-portal
    ProxyJump arkturian
    IdentityFile ~/.ssh/studio_portal_ed25519
    IdentitiesOnly yes
    UpdateHostKeys no
  ```

- **Benutzen:** nur das Release-Programm des Portals, mit `STUDIO_TEST_HOST=studio-portal studio-test --streng`. Unter alex
  laufen auch die Agenten, das ist also eine Absprache und keine Sperre. Der Schlüssel erreicht nur dieses Konto.

### Git im Arbeitsbereich

`.git` geht nie mit. Damit Tests mit `git ls-files` trotzdem laufen, schickt `studio-test` die Liste
der versionierten Dateien mit (`.studio-test/tracked`). studio-ci baut daraus vor jedem Lauf einen
Git-Index ohne Verlauf. Dateien, die nicht übertragen wurden (etwa `.env`), fehlen darin. `git log`,
`git diff` und `git blame` liefern dort nichts. `HEAD` ist ein einzelner Ersatz-Commit ohne Eltern, damit
`git rev-parse HEAD` antwortet; sein Hash ist nicht der des Repos; Tests, die den Verlauf brauchen, gehören auf
`--local`.

### Grenzen

- **Gate:** Es erlaubt nur rsync als Empfänger in `~/ci/ws/<name>/` sowie `studio-ci run|status|log|stopp|ping`.
  Es verhindert Shell, Portweiterleitung und Pfade außerhalb von `~/ci`. Ein Test ist trotzdem
  beliebiger Code. Die Trennung zum Rest von studio leistet allein der Benutzer `agentos-ci`.
- **Plattform:** studio ist macOS auf arm64. Tests, die Linux brauchen (systemd, `/proc`, native
  Linux-Pakete), laufen mit `--local` auf arkserver.
- **Mehrere Läufe:** Ein Agent und ein Repo teilen sich einen Arbeitsbereich. Zwei gleichzeitige
  Läufe desselben Agenten im selben Repo warten aufeinander.
