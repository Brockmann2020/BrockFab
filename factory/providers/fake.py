"""Deterministic offline worker. No subprocesses or external services."""
import time


def perform(tree, ticket):
    rules = (tree / "AGENTS.md").read_text()
    case = ticket["case"]
    role = ticket["role"]
    if case == "crash":
        raise RuntimeError("fixture failure")
    if case.startswith("long"):
        time.sleep(60)
    if case == "missing-scope":
        return {"status": "needs_input", "question": "Welcher ADR-Pfad ist erlaubt?"}
    result = {"status": "ok", "summary": "Fixture complete", "findings": []}
    if case == "empty":
        return result
    if case == "investigative-comment":
        return result
    if case == "investigative-experiment":
        (tree / "experiment.py").write_text("print(2 + 2)\n")
        return result
    if case == "investigative-docs":
        (tree / "docs/result.md").write_text(
            "# Offline testing\nDocument analysis of [constraints](constraints.md). "
            "No experiment. Offline runs must work without credentials.\n")
        return result
    if role == "investigative":
        (tree / "experiment.py").write_text("print(2 + 2)\n")
        (tree / "docs/result.md").write_text(
            "# Result\nRun python3 experiment.py. Expected 4. Synthetic only.\n"
            "Experiment: {{experiment_branch}} at {{experiment_sha}}\n")
        return result
    if role == "coding":
        (tree / "example.py").write_text("def answer():\n    return 42\n")
        return result
    target = tree / ticket["paths"][0]
    target.parent.mkdir(parents=True, exist_ok=True)
    evidence = []
    for name in ("constraints", "spike"):
        source = tree / f"docs/{name}.md"
        evidence.append(f"- [{name}](../{name}.md) — {source.read_text().strip()}")
    if "draft" not in rules or "offline" not in ticket["body"]:
        raise ValueError("unexpected fixture")
    target.write_text("# ADR 0001 — Offline tests\n\nStatus: Draft\n\n"
                      "Use a deterministic worker for offline tests.\n\n"
                      + "\n".join(evidence) + "\n")
    if case == "forbidden-code":
        (tree / "bad.py").write_text("pass\n")
    if case == "forbidden-path":
        (tree / "docs/other.md").write_text("oops")
    return result
