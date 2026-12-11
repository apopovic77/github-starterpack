## Pull-Deploy für statische Seiten aus fremden Repos

Für statische Seiten, deren Repo **nicht** in unserem Konto liegt (Kunde mit eigenem GitHub-Konto). Erstfall: #6291.

### Warum nicht der übliche Weg

- **SSH-Push** (`templates/github/workflows/deploy.yml`) legt einen Schlüssel zu arkserver als Secret ins Repo. In einem fremden Konto hätten wir keine Kontrolle darüber, wer ihn liest.
- **Ein arkserver-Runner** für ein fremdes Repo führt fremden Code auf unserem Server aus.
- **Ein Webhook** statt Timer bräuchte einen öffentlichen Endpunkt mit Geheimnis. Bei einer Verzögerung von höchstens zwei Minuten lohnt sich das nicht.

### Ablauf

1. **Bauen im fremden Konto:** Ein Workflow baut bei jedem Push auf `main` und legt `dist/` als Commit auf den Zweig `deploy`. Es gibt kein Secret und keinen Force-Push.
2. **Abholen:** arkserver holt `deploy` alle zwei Minuten (`pull-deploy-<kurz>.timer`). Dafür nutzt er einen Deploy-Key, der nur lesen darf, als Benutzer `pull-<kurz>` (nologin).
3. **Ablegen:** Jede Fassung landet unter `/var/www/<host>/releases/<sha>/`. `current` zeigt atomar auf die laufende, und `stand.txt` enthält den `deploy`-Commit.
4. **Prüfen:** Nach dem Umschalten wird `https://<host>/stand.txt` geprüft. Stimmt sie nicht, schaltet das Skript auf die vorige Fassung zurück.
5. **Aufbewahren:** Fünf Fassungen bleiben liegen.

### Einrichten

```bash
sudo ./install.sh <kurz> <host> git@github.com:<owner>/<repo>.git
# öffentlichen Schlüssel als Deploy-Key (ohne Schreibrecht) im Repo eintragen lassen
sed -e "s/{{HOST}}/<host>/g" -e "s/{{KURZ}}/<kurz>/g" vhost.conf.template | sudo tee /etc/nginx/sites-available/<host>
sudo ln -s /etc/nginx/sites-available/<host> /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx
sudo certbot --nginx -d <host>
sudo systemctl start pull-deploy-<kurz>.service   # erster Lauf, Ausgabe: journalctl -u pull-deploy-<kurz>
sudo systemctl enable --now pull-deploy-<kurz>.timer
```

### Rückweg

- **Normal:** Im Repo wird das vorige Release-Tag wieder auf `main` gebracht. Der Workflow baut `deploy` neu, und der Timer holt es.
- **Sofort am Server:**
  ```bash
  sudo -u pull-<kurz> ln -sfn releases/<alter-sha> /var/www/<host>/.c
  sudo -u pull-<kurz> mv -T /var/www/<host>/.c /var/www/<host>/current
  sudo -u pull-<kurz> touch /var/www/<host>/gehalten
  ```
  Solange `gehalten` liegt, schaltet der Timer nicht um. Zum Weitermachen die Datei wieder entfernen.
- **Ganz abbauen:** Timer stoppen, vhost entfernen, Deploy-Key im Repo löschen lassen.

### Grenzen

- Nur statische Dateien, kein Bau-Schritt auf dem Server.
- Nur Linux (GNU `mv -T`, `find -printf`). Tests deshalb mit `studio-test --local`.
- Zuletzt geprobt: 11.12.2026 an koflerkali. Halten und Weiterlaufen gingen, Abholen ohne Änderung blieb ohne Umschalten. Ein Rückweg zwischen zwei Fassungen am Server ist noch nicht gefahren.
- Ein Force-Push auf `deploy` wird ebenfalls geholt. Das Repo muss also sauber geführt sein, weil Rulesets bei privaten Free-Repos fehlen.
