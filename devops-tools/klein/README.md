# Kleiner Weg: eine Änderung sofort ausrollen

Anlass: Alex, 15.12.2026 (#6834). Eine kleine Änderung soll in unter 30 Minuten live sein, einzeln, ohne Fenster und ohne Bündel. Gemessen an der auth-api: 19 Minuten, davon 9 Minuten Warten auf einen Testplatz.

## Wann

- keine Migration, mit einem Commit zurückzunehmen;
- bei Rechten, Anmeldung, Geld, Außenwirkung und Daten vorher das Frei eines zweiten Prüfers;
- im Zweifel groß.

## Ablauf

1. Test rot auf dem alten und grün auf dem neuen Stand, Commit mit Issue-Nummer, Zweig pushen.
2. Ganze Suite über genau diesen Commit. Das Log endet mit `Ende rc=<n>`. **Ein übersprungener Test ist nicht grün:** Auf dem mac fehlt PostgreSQL, dort fielen bei der auth-api 50 Tests still weg. Solche Dateien zusätzlich auf einem Rechner mit Datenbank fahren.
3. `rel-klein.sh <sha40> <zweig> <suite-log> <checkout auf dev>`.

Das Skript prüft den Ausgangsstand, rollt aus, prüft Health, den laufenden Commit, feste Antworten und das Journal. Ist etwas rot, stellt es selbst auf den alten Inhalt zurück und prüft den ebenso.

Scheitert `./devops release`, nennt die Ausgabe das ganze Protokoll. Je Lauf und Schritt gibt es eine eigene Datei (`klein-release-<Zeit>-<Prozess>-vor.log` bzw. `-zurueck.log` im git-Ordner des Checkouts), nach 30 Tagen räumt das Skript sie weg.

## Einrichten

1. `klein.conf.beispiel` nach `.devops/klein.conf` kopieren und anpassen. Der Health-Endpunkt muss den laufenden Commit nennen. Viele Repos schließen `.devops/*` in der `.gitignore` aus: dann dort `!.devops/klein.conf` ergänzen und mit `git ls-files .devops/klein.conf` nachsehen, ob die Datei wirklich im Repo ist.
2. Vor dem ersten echten Einsatz den Rückweg belegen: einmal mit `PROBE_ROT=1` ausrollen. Erwartet sind Exit 4 und der alte Inhalt live.

## Neustart ohne Ausfall

`socket/` ist die Vorlage der auth-api: systemd hält den Port, uvicorn übernimmt ihn mit `--fd 3`. Anfragen warten während des Neustarts, statt mit 502 zu scheitern (im Versuch 0 statt 2.391 Fehler bei zwei Neustarts). Namen, Port und Startzeile an den Dienst anpassen.

- Die Anfragen warten so lange, wie der Dienst zum Starten braucht. Aufrufer mit kürzerer Zeitgrenze brechen trotzdem ab.
- Offene Verbindungen (SSE, WebSocket) trennt der Neustart weiterhin.
- Nur bei einem Prozess erprobt, nicht mit `--workers`.
