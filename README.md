# Private AI Factory

Python 3.12, Git und ein lokaler Docker-Daemon genügen für M0. Alle Befehle im
Repo ausführen. Die CLI schreibt JSON, für `logs` und `diff` optional mit `--json`.
Exit 1 meldet einen CLI-Fehler, Exit 2 falsche Argumente. Bei Statusabfragen
entscheidet das JSON-Feld `state` über den Job.

## Lokaler Durchlauf

```bash
cd ~/Factory
docker pull python:3.12-slim
docker build --network=none --target fixture -t ai-factory-fixture:local -f docker/Dockerfile .
python3 -m factory doctor
python3 -m factory spawn --fixture architecture-ok --provider fake
python3 -m factory list
```

Die zurückgegebene ID als `RUN_ID` einsetzen. Der Worker beendet sich selbst.
Die nächste Abfrage sichert die Artefakte, validiert den gesamten Dateibaum und
entfernt den beendeten Container. Bei laufenden Jobs erneut abfragen.

```bash
python3 -m factory status RUN_ID
python3 -m factory logs RUN_ID
python3 -m factory diff RUN_ID
python3 -m factory stop RUN_ID
python3 -m factory purge RUN_ID
```

`purge` löscht nur den angegebenen abgeschlossenen Lauf samt lokalem Ergebnis.
Private Daten liegen in `${XDG_STATE_HOME:-$HOME/.local/state}/ai-factory/`.
Unter `runs/ID/` liegen Status, Ticket und Original in `source/`, Rückgabe in
`output/`, `logs.txt`, validierter `changes.diff` und ggf. die simulierte Remote.
Separate lokale Issues und Snapshots liegen unter `issues/` und `snapshots/`.
Diffs und Tickets vor Weitergabe sichten.

Docker-Zugriff über `docker version` prüfen. Bei frisch geänderter
Gruppenzugehörigkeit eine neue WSL-Shell öffnen oder z. B.
`sg docker -c 'python3 -m factory doctor'` verwenden. Die Docker-Gruppe
ermöglicht root-äquivalenten Zugriff. Nur für eine frische Ubuntu-Factory
24.04 mit systemd gibt es nach Absprache `bash docker/install-ubuntu.sh`.
Das Skript richtet die [Docker-APT-Quelle](https://docs.docker.com/engine/install/ubuntu/)
ein und startet den Systemdienst. Bei fehlendem Image den Build wiederholen.
Der Fixture-Start verwendet nur das lokale Image.

## Grenzen und Tests

```bash
python3 -m unittest discover -s tests -v
FACTORY_DOCKER_TESTS=1 python3 -m unittest discover -s tests -v
python3 -m factory spawn --fixture long --provider fake --timeout 2
```

Die zweite Testsuite benötigt das gebaute Fixture-Image.
Mit dem zusätzlichen Präfix `FACTORY_CODEX_TESTS=1` läuft auch der
Protokolltest sowie der lokale M1-Test bis zum PR. Beide verwenden das
Architecture-Image ohne Netzwerk, einen simulierten App-Server und lokale
GitHub-Antworten. Weitere Fixtures
stehen in `python3 -m factory spawn --help`. Die drei aktiven Rollen laufen hier mit
deterministischen Testdaten. Die Investigation simuliert ihr Experiment.
Der Test überprüft keinen Modelloutput. Für Fixtures ist die Basis ein
SHA-256 des Textbaums. Der Vergleich unterstützt normale UTF-8-Dateien,
keine Binärdateien, Links oder ausführbaren Dateien.

Zwei laufende Jobs pro Zustandsverzeichnis, keine doppelten Tickets oder
überlappenden Schreibdateien. Pro Container 2 CPUs, 2 GiB, 256 Prozesse,
maximal 1200 Sekunden. Fake-Worker ohne Netzwerk, keine Host-Mounts, alle Capabilities
entfernt, no-new-privileges, UID 10001. Der beschreibbare Container-Layer
ist flüchtig. Der Host liest ausschließlich die Ausgabe unter /job und
übernimmt nur definierte Logmeldungen. Beide Worker begrenzen die Laufzeit im Container.
Für fremden Code und freien Provider-Egress ist dieser Betrieb ungeeignet.

## Tickets und simulierte Veröffentlichung

```bash
python3 -m factory issue draft --file tests/fixtures/task.md
python3 -m factory issue create --file tests/fixtures/task.md --repo local/fixture --simulate
python3 -m factory spawn --repo OWNER/REPO --issue 42 --role architecture --provider codex --dry-run
python3 -m factory publish RUN_ID --simulate
python3 -m factory publish RUN_ID --simulate --approve HASH
```

Dry-Runs arbeiten offline. Den Hash erst nach Prüfung des Vorschlags übernehmen.
Die Simulation speichert pro Run lokale Referenzen und PRs.
Experiment und Markdown-Bericht verwenden dieselbe Basis. Nur der Bericht erhält
einen simulierten PR. Die Prüfsummen simulieren Commit-IDs. Reine Dokumentanalysen
erzeugen nur einen Ergebnisbranch. Die eigene Review-Rolle ist deaktiviert.
Native Codex-Reviews auf GitHub benötigen eine separate Freigabe. Automatisches
Mergen ist ausgeschlossen.

## GitHub-Snapshot für Architecture vorbereiten

Nach ausdrücklicher Lesefreigabe `config/profiles.example.json` als
`config/profiles.json` lokal kopieren. Eigene GitHub-Repos als
`"owner/repo"` in `repositories` eintragen. Das folgende Beispiel liest
über den angemeldeten Host-Client `gh` echte Daten. Nur für freigegebene
Ziele ausführen. `--source` ist wiederholbar. Einen Markdown-Zielpfad
für den Architecture-Piloten angeben.

```bash
python3 -m factory prepare --repo OWNER/REPO --issue 42 --base main --source docs/spike.md --path docs/adr/example.md
```

Der Snapshot enthält das offene Issue, Basis-SHA, Branch-Schutzindikator,
angeforderte Textquellen, vorhandene Zieldateien und zugehörige AGENTS.md.
Maximal 50 Dateien und 2 MB. Ein geändertes Ticket ergibt einen neuen Hash.
Mit lokalen GitHub-Antworten getestet. Die konkreten Branch-Regeln, Identität
und Berechtigungen müssen vor Veröffentlichung am Ziel geprüft werden.

### Vom freigegebenen Snapshot zum PR

Der folgende Weg ist nur mit Testdaten geprüft. Die Standardkonfiguration
enthält weder erlaubte Repos noch Publisher. Vor einem echten Auftrag das
Ticket, die freigegebenen Texte und deren Übermittlung an Codex prüfen.
`SNAPSHOT_HASH` aus `prepare` bindet den Auftrag an das gelesene Issue,
den Basisbranch und die ausgewählten Quellen. Bei Änderungen erneut vorbereiten.

```bash
python3 -m factory spawn --repo OWNER/REPO --issue 42 --role architecture --provider codex --snapshot SNAPSHOT_HASH
python3 -m factory status RUN_ID
python3 -m factory diff RUN_ID
python3 -m factory publish RUN_ID
```

Der letzte Befehl erzeugt für `ready_for_publish` eine lokale Vorschau.
Die echte Veröffentlichung braucht nach separater Absprache einen Eintrag in
`config/profiles.json` unter `publishers` mit dem kleingeschriebenen
Repo-Namen als Schlüssel und `login`, `name`, `email` als Feldern.
Sie verwendet den angemeldeten GitHub-Login sowie die vereinbarte Git-Identität.
Mit `"auto_publish": true` im freigegebenen Publisher-Eintrag wartet der
produktive Architecture-Aufruf `spawn` bis zum Worker-Ende und veröffentlicht
den geprüften Diff automatisch. Das Terminal bis zum Abschluss offen halten.
Bei Abbruch oder Fehler den gespeicherten Lauf prüfen und manuell fortsetzen.
Ohne diese Option gilt der manuelle Ablauf. Nach Prüfung der Vorschau
schreibt der folgende Befehl die Änderungen auf GitHub.

`python3 -m factory publish RUN_ID --approve PLAN_HASH` erstellt über
`gh api` Git-Objekte, einen neuen Branch und einen PR. Der Plan-Hash
bindet Identität, Diff, Basis, Branch, Prüfungen und PR-Inhalt. Bei Teilfehlern
gleicht derselbe Aufruf Branch und PR ab. Fremde Branches werden nie ersetzt.
Ein automatisch erzeugtes Issue oder ein Merge gehört nicht zu diesem Weg.

## Codex mit dem lokalen Architecture-Fixture

```bash
docker build --target providers --build-arg CODEX_VERSION=0.179.0 --build-arg CLAUDE_VERSION=2.1.353 -f docker/Dockerfile -t ai-factory-providers:local .
docker build --target architecture --build-arg CODEX_VERSION=0.179.0 --build-arg CLAUDE_VERSION=2.1.353 -f docker/Dockerfile -t ai-factory-architecture:local .
python3 -m factory doctor --providers
bash docker/login-codex.sh
python3 -m factory check-profile --fixture
```

Der interaktive Geräte-Login verwendet ausschließlich das Docker-Volume
`ai-factory-codex-home` unter /home/node. Darin können Zugangsdaten im Klartext
liegen. Das Volume gehört ausschließlich dem privaten Codex-Pilotbetrieb.
Abmelden mit `docker run --rm --pull=never --cap-drop=ALL --security-opt=no-new-privileges --mount type=volume,src=ai-factory-codex-home,dst=/home/node ai-factory-providers:local codex logout`.
Der Host übergibt weder sein Home noch API-Schlüssel. Der Codex-Container
läuft als UID 1000 mit Docker-Bridge und freiem ausgehendem Netzwerk.
Das Fixture wird zur Bearbeitung an OpenAI übermittelt.

`check-profile` prüft den ChatGPT-Plus-Login und die angebotenen Modelle
und Denkstufen per Codex-App-Server über stdio. Dieser Aufruf startet keinen
Modell-Turn. Der folgende Aufruf verbraucht bei erfolgreicher Prüfung
Codex-Kontingent und ist ausschließlich für das lokale Pilot-Ticket vorgesehen.

```bash
python3 -m factory spawn --fixture architecture-ok --provider codex
python3 -m factory status RUN_ID
python3 -m factory diff RUN_ID
```

Der Worker prüft das Profil erneut vor dem Turn. Die Rollenregeln werden als
developerInstructions übergeben, der Ticketkontext separat. Der Client bekommt
einen temporären Thread mit read-only Sandbox, deaktiviertem Shell-Tool,
deaktivierter Websuche und deaktivierter Delegation. Der Adapter schreibt den
strukturierten Markdown-Vorschlag an den festen ADR-Pfad. Der Host prüft den
Dateibaum und den Abschlussbericht. Status enthält requested_profile und bei
erfolgreicher Prüfung effective_profile. Die Veröffentlichung bleibt simuliert.

`config/profiles.json` hat Vorrang vor `config/profiles.example.json`.
Das Format verwendet benannte Profile. Die Reihenfolge ist `--profile`,
`roles.ROLE.profile`, dann `default`. Die Rolle muss aktiviert sein und das
Profil in `authorized` stehen. Für Astra ist zusätzlich `--reason` erforderlich.
Standard ist sol-high. Für lokale Architecture-Funktionstests gilt das
sparsamere `roles.architecture.fixture_profile` (sol-low) vor dem Rollenprofil.
`check-profile --fixture` prüft diesen Teststandard. `--profile sol-high`
reproduziert die Profilwahl des ersten echten Laufs. Nur Architecture ist für den echten Fixture-Pilot
freigeschaltet. Astra ist für Jobs noch nicht freigegeben.
Claude bleibt als späterer Provider vorgesehen. Es gibt keinen automatischen
Modellwechsel oder API-Fallback.

Die Geschwindigkeit ist für alle Codex-Profile auf Standard festgelegt.
Fast und Ultrafast sind deaktiviert. Der Adapter setzt `serviceTier` beim
Threadstart und `serviceTierForTurn` für den Auftrag auf `default`.
Codex 0.179.0 meldet Standard beim Threadstart als `null`.
Eine andere Stufe stoppt den Auftrag vor dem Turn. Der Status dokumentiert
`service_tier` unabhängig von `effort`.

Referenzen für [Codex exec](https://developers.openai.com/codex/noninteractive/),
[Login](https://developers.openai.com/codex/auth/),
[OpenAI-Bedingungen](https://openai.com/policies/eu-terms-of-use/),
[Claude Code](https://code.claude.com/docs/en/cli-reference),
[Claude-Login](https://code.claude.com/docs/en/authentication),
[Modellwechsel](https://code.claude.com/docs/en/model-config) und
[Anthropic-Bedingungen](https://www.anthropic.com/legal/consumer-terms).

## Noesis-Board

Die Factory synchronisiert produktive Läufe direkt. Die Konfiguration
`workflows["brockmann2020/noesis"].board` enthält Projekt-ID, Feld-ID und
Options-IDs für alle Tickets. Zusätzlich spiegelt `python3 -B -m factory.board`
ab #20 den nativen GitHub-Issue-Status ins Projekt, auch ohne Factory-Lauf.
Der Benutzer-Timer unter systemd läuft alle fünf Minuten bei aktivem
WSL-Benutzerdienst. Manuelle Spaltenwechsel können überschrieben werden.
Archivierte Karten, Duplikate und als nicht geplant geschlossene Tickets
bleiben unberührt. Nur abgeschlossene Tickets werden nach Done verschoben.
Prüfen mit `systemctl --user status factory-noesis.timer`, abschalten mit
`systemctl --user disable --now factory-noesis.timer`.
