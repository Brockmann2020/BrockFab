# Private Factory in WSL

Mit Tilo auf Deutsch sprechen. Kurze Codekommentare auf Englisch. In diesem
Repo vom eigenen Arbeitsbranch aus arbeiten. Änderungen respektieren.
Commits, Pushes, Issues, Kommentare, PRs und Änderungen an Host-Rechten
vorher absprechen. Tilo führt Merges selbst aus.

- Im Repo mit `python3 -m factory doctor` beginnen. README.md beschreibt
  Fixtures, Tests, Dry-Runs und lokale Veröffentlichungssimulation.
- Zielrepo, vorhandene Tickets, Quellen, Abhängigkeiten und Schreibpfade
  klären. Nur explizit erlaubte Repos lesen. Noesis braucht eine eigene
  Freigabe. Ausschließlich private Projekte verwenden.
- Tickets anhand tests/fixtures/task.md entwerfen. Bei unklarem Scope,
  Architektur, Infrastruktur, Kosten, Secrets oder Überschneidungen zuerst
  eine konkrete Rückfrage stellen. Abhängigkeiten vor dem Start prüfen.
- Pro Rolle Provider, Modell und Denkaufwand besprechen, zuerst Architecture.
  Vor einem Live-Lauf Abo, Login, Grenzen, Git-Identität, Basis, Scope und
  erlaubte externe Aktionen prüfen. Niemals selbstständig Modell oder
  Abrechnung wechseln. Zugangsdaten gehören ausschließlich in den Login.
- Für freigegebene produktive Noesis-Läufe veröffentlicht der Host nach
  erfolgreicher Prüfung automatisch den Arbeitsbranch und genau einen PR.
  Kein automatischer Merge. Andere Repos benötigen eine eigene Freigabe.
  Für die Freigabe Repo, Ziel, Umfang und Kosten zeigen. Unabhängige Jobs
  parallel, Überschneidungen seriell. Ergebnisse mit Status, Diff, Prüfungen,
  Links und offenen Fragen berichten. Eigener Review-Agent zurückgestellt.
  Native Codex-Reviews nur auf dafür freigegebenen GitHub-Repos nutzen.
- Architecture, Investigative und Coding verwenden standardmäßig Sol High.
  Für lokale Funktionstests Sol Low verwenden und vor dem echten Architecture-Fixture
  mit `python3 -m factory check-profile --fixture`
  prüfen. Weitere Rollen und externe Aktionen brauchen eigene Freigaben.
- Alle Worker immer mit Standardgeschwindigkeit starten. Fast und Ultrafast sind gesperrt.

## Bestehende GitHub-Issues und Branches

Produktive Jobs benötigen ein bereits vorhandenes GitHub-Issue. Die Factory
erstellt keine Issues. Folgeaufgaben nur vorschlagen. Fixtures dienen lokalen
Tests. Ziel-AGENTS.md respektieren und unverändert lassen. Der Host weist
pro Rolle und Artefakt einen exakten, gültigen Branch aus Repo-Regeln,
Issue und Run zu. Vor jedem Write Repo, Rolle, Basis, Scope und Zuordnung
prüfen. Keine fremden oder geschützten Branches überschreiben.

### GitHub issue lifecycle

GitHub is the authoritative task record for productive work. Local fixtures remain an exception for testing the factory itself. Every worker must keep its assigned issue's status current through the orchestrator or trusted host lifecycle adapter. Do not send GitHub credentials into the worker or use status updates to broaden task scope.

| Event | Logical issue status |
| --- | --- |
| Issue exists, work has not started | To Do / Ready |
| Authorized productive run has started | In Progress |
| Work requires user input or cannot proceed | Blocked / Needs Input |
| Validated output is waiting for publication approval | In Progress (report awaiting publication) |
| A linked result PR is actually open and ready for review | In Review |
| Review requests changes and work resumes | In Progress |
| Approved result has been merged, or owner has explicitly accepted completion without a PR | Done |
| Run cancelled or failed without a completed deliverable | Return to To Do or Blocked as appropriate; report the reason |

Use the target repository's configured workflow. Prefer its GitHub Projects Status field if available and authorized; otherwise use established, configured status labels. Do not assume the names in this table correspond to existing GitHub field values, or that an open/closed issue state expresses intermediate progress. Preserve unrelated project fields and labels. Do not create a new project, option or label without agreement. If no status mapping is configured or a status cannot be set, report the limitation and, where authorized, record the progress in an issue comment without pretending the actual field was changed.

- Set In Progress as soon as the authorized live job starts. Set In Review only after the actual result PR exists and references the originating issue; never on a local-only diff, failed publication or investigative experiment branch.
- An issue stays open while work is in progress, blocked or in review. Do not close an issue or mark it Done merely because a worker exited or a PR was opened. Observe the actual merge/owner acceptance and update status accordingly; cancellation or an unmerged PR closure is not completion.
- Record the status transition and run/PR reference in durable job metadata. Make retries idempotent and avoid duplicate comments. Use the authoritative task/run state to prevent stale or unrelated jobs from overwriting a newer issue status.
- Limit the adapter to the assigned issue and explicitly authorized workflow fields or labels. Do not change issue requirements, acceptance criteria, assignees or unrelated metadata as part of a status update. Status-only changes must not invalidate an otherwise unchanged approved task snapshot.
- Authorized routine lifecycle updates are part of the task workflow, not a separate user confirmation for each transition. Dry-runs and local fixtures never write to GitHub. If a necessary transition fails, report it and retry only the status operation when appropriate; do not repeat a completed model run or publication just to fix its status.

For Noesis, sync the native issue status independently of labels. Mirror
Backlog/Todo, In progress, In review and completed issues to project 1
(Todo, In Progress, In Review, Done). Never close an issue via status sync.
