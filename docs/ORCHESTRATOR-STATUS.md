# BrockFab · Entwicklungsstand vom 21.12.2026

**Offline-Meilenstein bestanden. Automatik aus. Keine Live-Abnahme.**

Der Arbeitsbaum in Ubuntu-Factory basierte auf f741f6c. Die bis dahin
unversionierte Factory wurde auf feat/project-orchestrator zunächst als
ecd2c02 gesichert. Die Umstellung erfolgte anschließend auf demselben
Entwicklungsbranch. Beide bisherigen Repo-Namen verweisen auf GitHub-ID
1503462080. Der Remote heißt jetzt Brockmann2020/BrockFab.

## Was geändert wurde

| Bereich | Dateien und Verhalten |
|---|---|
| Auftragsbindung | factory/prepare.py, branches.py, policy.py, github.py und runs.py prüfen Typ, Kategorie, ADR-ID, Ergebnisart und Dateigrenzen. Die einmal zugewiesenen Branches beruhen auf einem eingefrorenen Regelsatz. Aktuelle Sperren bleiben wirksam. |
| Host-Veröffentlichung | factory/publisher.py verbindet Plan-Hash, Ergebnis, Identität, Ziel und Checkpoints. Bei Konflikten stoppt der Host. Reine Recherche hat keinen Git-Branch. Ein Run-Marker kennzeichnet den eigenen Abschlusskommentar. |
| Projekt | factory/board.py und lifecycle.py lesen paginiert, prüfen Status-IDs und ändern nur den zugewiesenen Eintrag. Keine neue Projektmitgliedschaft, kein Done-Schreibzugriff und kein automatisches Schließen. |
| Orchestrierung | factory/scheduler.py und __main__.py verwalten SQLite-Claims, Reihenfolge, Wiederanlauf, Providerpause, Profile und sichere Startbedingungen. |
| Worker und Tests | docker/codex.mjs, factory/providers/fake.py, tests/fixtures/codex-stub.cjs und Tests für Board, Docker, Pilot, Vorbereitung und M1. |
| Betrieb | AGENTS.md, README.md, prompts/common.md, prompts/investigative.md, config/profiles.example.json und systemd/brockfab.service. Die früheren factory-noesis-Units wurden entfernt. |

Die lokale, ignorierte Konfiguration wurde auf die kategoriespezifische
Noesis-Dokumentationsregel und den deaktivierten Scheduler umgestellt.
Keine Zugangsdaten, Laufdaten oder private Konfiguration im Git-Stand.
Der Noesis-Lauf eab8973d0ce24b7d994a4e9c3393fc90 behält seinen bisherigen
Branch docs/20-eab8973d0ce24b7d994a4e9c3393fc90. Der Pilot und zwei ältere
Fixtures wurden weder migriert noch neu ausgeführt. Alte Zuordnungen ohne
vertrauenswürdige Bindung berechtigen zu keiner neuen Veröffentlichung.

## Prüfung

~~~bash
python3 -B -m unittest discover -s tests -q
sg docker -c 'FACTORY_CODEX_TESTS=1 FACTORY_DOCKER_TESTS=1 python3 -B -m unittest discover -s tests -q'
sg docker -c 'python3 -B -m factory doctor'
systemd-analyze --user verify systemd/brockfab.service
~~~

Standardlauf 37 bestanden, 11 Docker-Tests übersprungen. Vollständiger Lauf
48 bestanden, keine übersprungen. Der Docker-Test verwendet lokale Images,
Codex-Ersatz und simuliertes GitHub. Kein echter Modellaufruf. Die Unit
bestand die Syntaxprüfung, der Docker-Check meldete ready.

Geprüft wurden u. a. Kategorie- und Ref-Austausch, Rechte und Lesefehler,
Priorität, doppelte Claims, Zwei-Slot-Grenze, Statusänderung durch Menschen,
getrennte Experiment- und Berichtsdiffs, reine Recherche und die Fortsetzung
nach simuliertem Abbruch direkt nach Ref, PR und Kommentar. Der Test der
Dokumentation prüft den Abschluss bei verzögerter GitHub-Synchronisation.
Keine Behauptung vollständiger Abdeckung aller Absturzzeitpunkte oder
eines echten providerübergreifenden Wechsels.

## Betriebsgrenzen

| Fähigkeit | Stand |
|---|---|
| Architecture | Vorhandener Codex-Adapter, Markdown und ADR. Neue Projektstrecke nur offline geprüft. |
| Investigative | Shell-freier Leseweg mit Abschlusskommentar implementiert. Bericht optional. Offline geprüft, reale Rollenprofile müssen separat freigegeben werden. |
| Coding | Lokaler sbx-Adapter hinter Freigabeprüfung. [Teststand und offene Nachweise](CODING-SANDBOX.md). |
| Experimente | Weiterhin nur lokale Simulation. |
| Review | Deaktiviert. Menschlicher Merge. |
| Provider | OpenAI über Codex im Standardtempo. Sol High ist Low. Astra-Zuordnungen sind konfigurierbar, keine neue Verfügbarkeits- oder Kostenfreigabe. Google ist deaktiviert. Claude Code ist für Dokumente, Recherche und Coding angebunden, aber gesperrt. Offline mit der echten CLI 2.1.353 und simulierter API geprüft. Am 24.12.2026 ein echter Pilotlauf mit dem lokalen Architecture-Fixture und Sonnet 5.5 medium bestanden. Investigative, Coding und Scheduler mit Claude nur offline geprüft. |

Der bisherige Dokumenten-Worker nutzt ein Provider-Volume und Bridge-Netzwerk.
Coding trennt Provider und Shell. Die lokalen VM-Tests mit simuliertem Provider und GitHub sind bestanden. Die Betriebsfreigabe steht aus. Keine Weitergabe von GH-Token
oder Docker-Socket. Die Inhaltsfilter sind konservative Musterprüfungen,
keine Garantie gegen beliebige Geheimnisse. Der Host hat breite Rechte.
Die Prüfung lokaler Branchregeln ersetzt keine vollständige GitHub-Ruleset-
oder Bypass-Analyse. Bei unbestätigten externen Aktionen hält der Scheduler
an. Ein Betreiber muss die Wiederaufnahme bei Unklarheiten bewusst auslösen.

## GitHub und Aktivierung

Rein lesend geprüft mit Brockmann2020. Projekt 1 Noesis und Projekt 2
BrockFab besitzen Backlog, Todo, In Progress, In Review, Blocked und Done.
Beide Repos liefern alle fünf Issue-Typen. BrockFab ist als Projektziel
vorgemerkt und nicht als produktives Worker-Repo aktiviert. Der alte
Noesis-Timer und sein Dienst sind inaktiv. Die neue Unit ist nicht aktiviert.

Der Zugriff auf einzelne Issue-Feldwerte funktionierte. GET /user/issue-fields
lieferte HTTP 403 mit Hinweis auf read:user. Der Preflight bleibt gesperrt.
Beim späteren Betriebsstart in Ubuntu-Factory den Scope über
`gh auth refresh -h github.com -s read:user` ergänzen und erneut lesen.
Die native Workflow-Konfiguration separat bestätigen. Schema-Hashes,
Publisher, erlaubte Pfade und Profilrechte prüfen. Priority und Effort
möglichst auch für Documentation und Architecture anheften.

Die [Betriebsanleitung](OPERATIONS.md) beschreibt preflight, queue, jobs,
tick, serve, stop und recover. Die Prüfung umfasst keine automatische
Neuanlage von Testtickets, keine Live-PRs und keine produktive Warteschlange.
Vor einem kontrollierten Live-Test ist eine eigene Entscheidung erforderlich.
