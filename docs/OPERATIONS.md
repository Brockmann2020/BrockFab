# Betriebsanleitung

Einzelheiten zu Befehlen, Freigaben, Providern und Wiederaufnahme. Überblick und
Einstieg stehen in der [README](../README.md).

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

## Isolierte Coding-Worker

Feature und Bug benötigen einen bestätigten Todo-Auftrag, eine separat
geprüfte lokale Docker Sandbox und einen freigegebenen Codex- oder Claude-Client. Der
Ausführungsweg ist standardmäßig gesperrt. `python3 -B -m factory doctor --sbx`
zeigt fehlende Voraussetzungen. Der normale Docker-Test verwendet nur
synthetische Tickets. Die [Anleitung für Coding](CODING-SANDBOX.md)
beschreibt Einrichtung, Grenzen, VM-Tests und Wiederaufnahme.

Für Coding enthält der Snapshot den gesamten bereinigten Git-Baum. Die
`sources` im Ticket benennen darin die Pflichtbelege. Als Schreibziele gelten
nur konkrete `paths` innerhalb des freigegebenen Repo-Profils. Der manuelle
Start über `spawn --repo` ist für diese Rolle gesperrt.

## Aufträge und Veröffentlichung

Die Ausführung richtet sich nach dem echten GitHub Issue Type. Für ein
freigegebenes privates Repo wird ein vorhandenes Ticket verwendet. Die
Factory legt weder Issues noch Projektfelder an. Die lokale Konfiguration
config/profiles.json ist ignoriert. Als Vorlage dient config/profiles.example.json.

| Typ | Rolle | Branch mit Issue I und Run R |
|---|---|---|
| Documentation | Architecture | docs/issue-I-R, bei Noesis docs/I-R |
| Architecture | Architecture | adr/A-I-R mit vierstelliger ADR ID |
| Feature | Coding | feat/I-R |
| Bug | Coding | bug/I-R |
| Investigation | Investigative | Kommentar ohne Branch als Standard |

Dokumente entstehen normalerweise in einem einzigen Modellzug ohne Werkzeuge.
Mit einer Richtlinie `documentation` für das Repo laufen sie in der
[Sandbox](CODING-SANDBOX.md#documentation-in-the-vm). Der Worker kann dort
Prüftools des Repos ausführen und Funde vor dem PR beheben. Scheitert eine
Pflichtprüfung des Hosts, bekommt er die Ausgabe zurück und darf dreimal nachbessern.

Eine ADR benötigt eine eigene Zeile `ADR ID: 0006` sowie einen freigegebenen
Zielpfad mit passendem Dateinamen. Untersuchungen verwenden optional
`Result mode: report` für einen versionierten Markdown-Bericht.
`experiment` und `both` benötigen isolierte Codeausführung und bleiben
offline. Experiment und Bericht haben dieselbe Basis, getrennte Diffs und
die Namen spike/experiment/I-R und spike/result/I-R. Nur der Bericht bekommt
einen PR. Die Simulation ist über `publish RUN_ID --simulate` prüfbar.
Mit `--approve HASH` schreibt sie ausschließlich in die lokale Testablage.

Der manuelle Sonderweg über `prepare --repo OWNER/REPO --issue I --base main
--source DATEI --path ZIEL` erfordert eine getrennte Freigabe. Für reine
Recherche entfällt --path. `spawn --repo OWNER/REPO --issue I --role architecture
--provider codex --snapshot HASH --dry-run` kontrolliert lokal die Zuweisung.
Ohne --dry-run entstehen Modellkosten im Kontingent. Manuelle Starts sind
bei aktivem Scheduler gesperrt. Manuelles `publish RUN_ID` liefert die Vorschau,
`publish RUN_ID --approve HASH` veröffentlicht. Keine Freigabe zum Merge.
Ein erfolgreich gespeicherter Altauftrag erteilt keine neue Schreibberechtigung.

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
Claude Code ist als zweiter Provider integriert und standardmäßig gesperrt.
Es gibt keinen automatischen Modellwechsel oder API-Fallback.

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

## Claude Code als zweiter Provider

Claude läuft in einem eigenen Image mit eigenem Login-Volume. Codex-Worker
sehen den Claude-Login nicht und umgekehrt. Beide Adapter teilen sich
`docker/task.mjs` für Auftragskontext, Pfadprüfung und Ergebnisformat.

```bash
docker build --target claude --build-arg CODEX_VERSION=0.179.0 --build-arg CLAUDE_VERSION=2.1.353 -f docker/Dockerfile -t ai-factory-claude:local .
bash docker/login-claude.sh
```

Der Login zeigt einen Link für den Browser und fragt den Code im Terminal ab.
Zugangsdaten liegen im Klartext im Docker-Volume `ai-factory-claude-home`.
Abmelden mit `docker run --rm --pull=never --cap-drop=ALL --security-opt=no-new-privileges --mount type=volume,src=ai-factory-claude-home,dst=/home/node ai-factory-providers:local claude auth logout`.
Vor dem Betrieb die [Nutzungsbedingungen](https://code.claude.com/docs/en/legal-and-compliance)
prüfen. Sie beschreiben gewöhnliche, individuelle Nutzung des Abos und äußern
sich nicht ausdrücklich zu unbeaufsichtigter eigener Automatisierung.

Danach in `config/profiles.json` die gewünschten `sonnet-*`- und `opus-*`-Profile aus der
Vorlage übernehmen und unter `roles.ROLE.authorized` freigeben. Das Profil ist
bei manuellen Starts immer anzugeben. Der erste Befehl startet keinen
Modell-Turn, der zweite verbraucht Claude-Kontingent.

```bash
python3 -m factory check-profile --fixture --profile sonnet-medium
python3 -m factory spawn --fixture architecture-ok --provider claude --profile sonnet-medium
```

Der Adapter verlangt ein Pro-, Max- oder Ultra-Abo und reicht keine
API-Schlüssel oder anderen Umgebungsvariablen weiter. Vor dem Turn bestätigt
die CLI Modell und Denkstufe. Native Werkzeuge, MCP, Skills, Einstellungen aus
dem Volume, Fast Mode und Modell-Fallbacks sind abgeschaltet. Ein anderes
antwortendes Modell, ein Werkzeugaufruf, eine andere Geschwindigkeit oder
gemeldete kostenpflichtige Zusatznutzung beendet den Auftrag. Zusatznutzung
wird erst mit der ersten Antwort erkannt. Wer sie ausschließen will, schaltet
sie im Claude-Konto ab. Der Modellkatalog stammt aus der CLI und belegt nicht,
dass das Konto ein Modell nutzen darf. CLI 2.1.353 kennt Sonnet 5.5
und Opus 5.5. Die 5.6-Modelle setzen laut
[Dokumentation](https://code.claude.com/docs/en/model-config) mindestens
2.1.354 voraus. Bei einem Versionswechsel `VERSIONS` in
`factory/providers/cli.py` und die Build-Argumente gemeinsam ändern.

Für den Scheduler zusätzlich `scheduler.anthropic.enabled` setzen und die
zugeordneten Profile je Rolle freigeben. Ohne Effort im Ticket gilt für Claude
`scheduler.anthropic.default`, in der Vorlage Medium.

| Effort | Claude-Profil |
|---|---|
| Low | Sonnet 5.5 medium |
| Medium (Standard) | Sonnet 5.5 high |
| High | Opus 5.5 medium |
| Max | Opus 5.5 high |

Nur Tickets mit Provider
Anthropic laufen über Claude. Ein leeres Feld bleibt bei OpenAI, auch während
einer Providerpause.

`FACTORY_DOCKER_TESTS=1 FACTORY_CLAUDE_TESTS=1` testet die echte CLI ohne
Netzwerk gegen eine simulierte API mit synthetischem Login.

## Deterministischer Scheduler

Der Dienst ist standardmäßig **aus**. Projekt 1 ist Noesis, Projekt 2 BrockFab.
Die Zuordnung allein erlaubt weder Repo-Zugriff noch Ausführung. Ein selbst
gehosteter Worker darf niemals die aktive Factory-Installation überschreiben.

```bash
python3 -B -m factory preflight
python3 -B -m factory queue
python3 -B -m factory jobs
```

Die ersten beiden Befehle lesen GitHub über den angemeldeten Host. Sie
verändern keine Karten und starten kein Modell. Bei unvollständiger Sicht
gilt Exit 1. Prüfe den Login, Projekt-/Repo-Rechte, die persönlichen
[Issue-Felder](https://docs.github.com/en/rest/users/issue-fields) und
[Werte am Issue](https://docs.github.com/en/rest/issues/issue-field-values).
Keine Tokens oder Auth-Dateien in das Repo kopieren.

### Einrichtung nach gesonderter Freigabe

1. Repo als kleingeschriebenes owner/repo unter repositories zulassen.
   Unter publishers für dieses Repo login, name, email und auto_publish
   festlegen. Diese Identität muss dem Host-Login entsprechen.
2. Projektoptionen Backlog, Todo, In Progress, In Review, Blocked und Done
   sowie Typen und die eingeschränkten Auswahlfelder prüfen. Den Schema-Hash
   aus preflight nach Prüfung unter scheduler.schema je Repo hinterlegen.
   Native Statuskopplung, Backlog-Eingang und Merge-Workflow manuell
   kontrollieren. Erst dann native_confirmed setzen.
3. Für jedes zugelassene Ticket scheduler.scopes mit seiner Issue-Node-ID als
   Schlüssel ergänzen. Der Wert enthält repo, request (Hash aus queue),
   base, sources (Lesepfade), paths (Schreibpfade) und full (Boolean).
   Nur full=true auf dem Default-Branch erlaubt Closes für dieses Issue.
   Sonst entsteht eine nicht schließende Referenz. Fehlende Freigaben
   verhindern einen Start. Der Host erfindet keine ADR-Nummern oder Pfade.
4. Profile pro Rolle unter authorized zulassen. Bei OpenAI bedeutet Low Sol High,
   Medium/High/Max entsprechen Astra Low/Medium/High. Nur wirklich verfügbare,
   geprüfte Profile verwenden. Anthropic ist ohne scheduler.anthropic.enabled
   gesperrt, Google immer.
   Leere Felder erlauben Defaults. Lesefehler stoppen die Aufnahme.
5. Nur nach Freigabe scheduler.enabled setzen. `python3 -B -m factory tick`
   führt einen Durchlauf aus, `python3 -B -m factory serve` pollt im Vordergrund.
   Beide können echte Worker starten und auf GitHub schreiben. Optional
   systemd/brockfab.service als Benutzer-Unit verlinken, daemon-reload
   ausführen und erst nach separater Freigabe starten. Die Unit benötigt
   Docker-Gruppenzugriff und das WSL-System muss laufen.

### Betrieb und Wiederaufnahme

Priorität Urgent, High, Medium, Low. Bei Gleichstand zählen erste lokale
Todo-Beobachtung, Erstellungszeit und Issue-ID. Keine Verdrängung laufender
Jobs. Voreinstellungen sind 30 Sekunden, zwei Slots, 1200 Sekunden Timeout
(Coding: `coding_timeout`, 3600 Sekunden) und 900 Sekunden Providerpause. Ein Prozess-Lock und SQLite in queue.sqlite
schützen Claims. Während GitHub-Ausfällen keine neue Aufnahme.

Strg+C oder `systemctl --user stop brockfab.service` stoppt die Aufnahme.
Bereits laufende Container können weiterarbeiten. `stop RUN_ID` bricht einen
Worker ab. `jobs`, `status RUN_ID`, `logs RUN_ID` zeigen den Stand.
`recover RUN_ID` gibt einen angehaltenen gespeicherten Lauf zur erneuten
Prüfung beim nächsten Tick frei. Der Befehl startet kein zweites Modell.
Bei fehlender lokaler Ausführung zuerst den Remote-Stand prüfen, Todo zurücknehmen
und erst dann `recover RUN_ID --release` ausführen. Unklare Schreibantworten
ohne nachweisbare Zuordnung bleiben angehalten. Keine automatische Reparatur.
`sync RUN_ID` ist auf die konkrete Zuweisung begrenzt. GitHub bzw. der Mensch
verantwortet Done. Kein Statusspiegel. Review bleibt deaktiviert.

## Reviewed worker results and cancellation

New Codex runs use a versioned per-role summary object. The host renders its fields
as Markdown. `failed_checks`, `skipped_checks`, `known_limitations` and
`open_questions` may be empty and are then published as "None reported." All
other fields are mandatory. Evidence references in summaries use supplied paths and sections.
Only the host adds GitHub links. Rebuild the worker image after changing the adapter.

For a scheduled needs_input result the host checks the original issue, scope,
question and ownership, posts one marked question, then sets Blocked. Review
the question, update the issue and any matching local scope hash, then return
the issue to Todo. Unconfirmed writes or rejected content require inspection
in `jobs` before recovery. Never retry a comment blindly.

Every other blocked job gets one marked comment with the host error. The host
writes it without a model. `jobs` shows the comment state and any write error.
Text that is unsafe to publish is replaced by a pointer to the local overview.
A job that is `held` keeps its project status and gets no comment.

After creating a PR the host waits up to about 30 seconds for GitHub to report the
issue link. If a job is still `held` and its PR was already merged, run
`python3 -m factory recover RUN_ID --merged` with the scheduler stopped. The host
checks the saved plan, the merged PR and the Done issue, then closes the job.
It only reads GitHub and posts no final comment.

To revoke a held, unpublished result, move its issue to Backlog and run
`python3 -m factory recover RUN_ID --discard` with the scheduler stopped.
This preserves evidence and releases the claim. It refuses pending or started
remote writes. Reconcile such operations manually. No remote artifact is deleted.
