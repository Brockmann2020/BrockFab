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
## Projektsteuerung

- Der Host liest ausschließlich freigegebene private Repos. Ein Projekt allein
  ist keine Repo-Freigabe. Kein Livebetrieb ohne ausdrückliche Aktivierung.
- Menschen legen Issues im Backlog an. Nur offene echte Issues in Todo sind
  zur Bearbeitung und regelkonformen automatischen Veröffentlichung zugelassen.
  Zusätzlich sind Repo-Freigabe, Scope und Publisher erforderlich. Die Factory
  erstellt keine Issues, verschiebt keine fremden Karten und schreibt nie Done.
- Status am Projekt prüfen. In Progress vor Start bestätigen. Blocked bleibt
  Blocked. In Review erst für das vollständige Ergebnis. GitHub und Tilo
  entscheiden über Abschluss und Merge. Kein eigener Statusspiegel.
- Keine Modellentscheidung über Rollen, Provider, Priorität oder Git-Refs.
  Defaults sind Medium, Low (Sol High), Standardgeschwindigkeit und zwei Slots.
  Provider-Credentials nie an ausgeführten Code geben. Kein API-Fallback.
- Issue Type Documentation ergibt Architecture mit docs/issue-I-R
  (Noesis docs/I-R), Architecture ergibt Architecture mit adr/A-I-R.
  Feature und Bug ergeben Coding mit feat/I-R und bug/I-R.
  Investigation ergibt Investigative und standardmäßig nur einen Kommentar.
  Experimentbelege unter spike/experiment/I-R und ausdrücklich verlangte
  Berichte unter spike/result/I-R basieren unabhängig auf demselben Commit.
  Nur ein Ergebnisbranch kann einen PR erhalten. Review bleibt deaktiviert.
- Historische Zuweisungen niemals umdeuten. Nur der Host darf nach erneuter
  Validierung veröffentlichen. Keine erzwungenen Pushes, keine Reparatur
  fremder Änderungen, keine eigenständige Scope-Erweiterung.
- Echte Coding- und Experiment-Shells bleiben gesperrt, bis Authentifizierung,
  Hostdateien und Netzverkehr vom ausgeführten Code getrennt sind.
- Vor Änderungen README und betroffene Tests prüfen. Nur Offline-Tests ohne
  echte GitHub-Schreibzugriffe oder Modellkosten gehören zur lokalen Abnahme.
