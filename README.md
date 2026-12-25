# BrockFab

BrockFab is a local service that processes GitHub issues with coding agents. It
reads issues from a GitHub project board, runs Codex or Claude Code on them in an
isolated environment and publishes the result as a pull request. A person reviews
and merges it.

It is written in Python, runs on Linux or WSL2 and uses an existing Codex or
Claude subscription.

## Purpose

BrockFab addresses the following problems of running coding agents unattended.

| Problem | Approach |
|---|---|
| An agent can access files, logins and the network of the machine it runs on. | Code is written and run in a temporary virtual machine without network access or logins. |
| An agent can change files outside its task. | Each ticket lists the files that may change. A result with other changes is rejected. |
| An agent can report test results that are wrong. | For work in the virtual machine, the service runs the configured checks itself on a fresh copy of the result. |
| Several agent sessions are hard to coordinate. | Tickets are queued on the project board. The service sets their status and limits how many run at once. |
| Usage is hard to predict. | Each run has a time limit. The effort level of the ticket determines the model. Paid API keys are not used. |

Scheduling, checks and publishing are deterministic code. The model only works on
the content of a ticket. It does not select tasks, publish or merge.

## How it works

Example: invoice totals are sometimes off by one cent.

1. **Describe it.** You create issue 42 of type Bug with the expected result.
2. **Approve it.** In your local configuration you allow this ticket to change
   `src/invoice.py` and `tests/test_invoice.py`. If someone edits the issue
   later, the approval no longer applies.
3. **Start it.** You move the issue to **Todo**. BrockFab sets it to
   **In Progress** and starts an agent.
4. **Work.** The agent reads the code, reproduces the bug, fixes it and runs the
   tests in its virtual machine.
5. **Check.** BrockFab copies the result out, compares it with the approved files
   and runs your test command. If something fails, the agent sees the output and
   gets up to three corrections.
6. **Review.** BrockFab opens a pull request with a report and moves the issue to
   **In Review**. You read it and merge.

If the agent has a question or the checks keep failing, the issue moves to
**Blocked** with a comment that says why. Put the answer in the issue description,
renew the approval and move the issue back to Todo. The agent does not read
comments.

```mermaid
stateDiagram-v2
    direction LR
    state "In Progress" as Progress
    state "In Review" as Review
    [*] --> Todo: you approve
    Todo --> Progress: BrockFab starts
    Progress --> Review: checks pass
    Progress --> Blocked: question or failure
    Blocked --> Todo: you clarify
    Review --> Done: you merge
```

The issue type decides what kind of work it is.

| Issue type | Result |
|---|---|
| Feature, Bug | Pull request with code and tests |
| Documentation, Architecture | Pull request with Markdown files only |
| Investigation | Comment with findings, or a Markdown report if requested |

## Architecture

The service separates three parts with different access rights.

```mermaid
flowchart LR
    GitHub["GitHub<br/>issues, board, pull requests"]
    Model["OpenAI or Anthropic"]

    subgraph machine["Your machine"]
        Host["BrockFab host<br/>scheduler, checks, publisher"]
        Client["Model client container<br/>Codex or Claude Code"]
        VM["Virtual machine<br/>code and tests, no network"]
    end

    GitHub <-->|"tickets in, pull requests out"| Host
    Host <-->|"task and command output"| Client
    Client <-->|"your subscription"| Model
    Host <-->|"files and commands"| VM
```

- **The host** reads the board, prepares a fixed copy of the repository and
  passes each command to the virtual machine. It alone holds the GitHub login.
  It never runs project code.
- **The model client** holds the login for one provider and sends it the ticket,
  file names and command output. It can only reach that provider and has no access
  to your files.
- **The virtual machine** holds the files of one ticket and is deleted after the
  run. It has no network and no logins.

Investigations always use a simpler path: one container, one model reply, no
commands. Documentation does too, unless you enable the virtual machine for it.
That container has normal network access, so it never runs project code. The host
still checks which files changed, but there is no test run.

State is kept in local files and SQLite, so a restart never starts the same run
twice. If BrockFab cannot tell whether a step on GitHub went through, it stops
and waits for you.

## Set-up

### Try it offline

This runs a sample ticket with a simulated agent. You need Linux or WSL2, Python
3.12, Git and Docker, but no account and no model.

```bash
git clone https://github.com/Brockmann2020/BrockFab.git
cd BrockFab
docker pull python:3.12-slim
docker build --target fixture -t ai-factory-fixture:local -f docker/Dockerfile .
python3 -m factory doctor
python3 -m factory spawn --fixture architecture-ok --provider fake
```

The last command prints a run ID. Repeat `status` until the state is `succeeded`,
then look at the change.

```bash
python3 -m factory status RUN_ID
python3 -m factory diff RUN_ID
```

### Use it for real

You also need the GitHub CLI, a Codex or Claude subscription, a private repository
and a GitHub project with the columns Backlog, Todo, In Progress, In Review,
Blocked and Done. Code tickets need
[Docker Sandboxes](https://docs.docker.com/sandboxes-cli/install/) and a machine
with KVM.

1. Build the worker images and log in to your provider.
2. Copy `config/profiles.example.json` to `config/profiles.json`. Enter your
   repository, publisher and allowed models. The file stays out of Git.
3. For code tickets, set up and test the virtual machine.
4. Run `python3 -m factory preflight`. It checks your setup and changes nothing.
5. Approve a first small ticket, then enable the scheduler and start it with
   `python3 -m factory serve` or as a systemd service.

Everything is disabled until you turn it on. The guides explain each step.

- [Operating guide](docs/OPERATIONS.md) (German): images, logins, approvals,
  scheduler and recovery
- [Virtual machine guide](docs/CODING-SANDBOX.md): set-up, limits and tests
- [AGENTS.md](AGENTS.md): rules for contributors and agents

## License

[MIT](LICENSE)
