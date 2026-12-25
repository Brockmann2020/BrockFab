# Local Coding workers for BrockFab

[Issue 2](https://github.com/Brockmann2020/BrockFab/issues/2) is implemented behind
an operator gate. **Keep production disabled until the real VM and subscription
checks below succeed under the account that will run the scheduler.** A passing
fixture or a working Architecture login alone does not establish this.

## Execution and trust

1. The host checks a private, approved repository, existing open Todo issue,
   dependencies, project fields, type, frozen SHA, per-issue scope, profile,
   publisher identity and claim. It confirms In Progress before launch. The
   host generates both a random run ID and a separate ownership key. Feature
   uses `feat/I-R` and Bug uses `bug/I-R`. Manual GitHub Coding starts are blocked.
2. `runtime.backend` selects the job adapter. Docker fixtures and document
   workers retain their container path. For Coding a separate supervisor
   creates one local shell microVM through the [sbx CLI](https://docs.docker.com/reference/cli/sbx/create/).
   There is no host workspace argument, clone, cloud mode, shared skills,
   static MCP server, persistent work volume or Docker execution fallback.
   The host checks daemon ownership, effective grants, sandbox identity and
   mount information before handing over repository content.
3. The trusted subscription client is a separate, read-only Docker container.
   It sees the existing Codex auth volume read-only, a fresh temporary home
   and structured messages. It has no project mount. Native shell, delegation,
   search and integrations are disabled. The host checks ChatGPT Plus, model,
   effort and standard service tier. A private loopback CONNECT proxy uses
   `docker exec` pipes to reach only `chatgpt.com:443` and `auth.openai.com:443`
   via public IPv4 addresses. There is no host TCP listener. TLS stays with
   the trusted client. The proxy limits destinations, not URL paths.
   A Claude assignment uses the image pinned as `claude_image` and the
   `ai-factory-claude-home` volume instead. Its proxy reaches only
   `api.anthropic.com:443`. The client requires a Claude Pro, Max or Ultra
   login and rejects paid overage. A renewed login could not be stored in the
   read-only volume, so the token endpoint stays unreachable and a login that
   expires before the deadline fails admission to the provider (exit 19). The
   scheduler therefore checks the login with the pinned image and the writable
   volume before it claims a Claude Coding ticket. This also renews an expired
   login. A login that is too short for the run but not yet renewable leaves
   the ticket in Todo until a later tick. The CLI renews within the last five
   minutes, so with a 20 minute timeout this can take up to 25 minutes.
4. The client returns a typed command or final summary. The host determines the
   VM, executable wrapper and working directory. Only the script and sanitized
   files enter the VM. Each command runs as UID 10001 in a fresh Bubblewrap
   namespace with a private PID tree, no external interface, no capabilities,
   an empty initial environment, read-only `/usr` and a guest-only writable
   workspace. Tools must work offline. Command output is untrusted model input.
   The provider receives task data, file names, instructions and requested
   command output. Review this disclosure before approving a repository.
5. The host imports and exports bounded manifests over pipes. A fresh quarantine
   stores regular files separately from the result. For a changed tree the
   host supplies the exact exported contents to a separate verification
   directory in the same VM and runs the configured checks. It independently
   validates every delta, summary and command receipt. Only a completed,
   validated run with confirmed cleanup can advance. The existing publisher
   rechecks the issue, claim, base, plan and refs before writing. It verifies
   the PR and a single marked comment before In Review. Only a full assignment
   on the default branch uses a closing link. Merge and Done remain external.

This separation avoids giving untrusted code access to a credential-injecting
provider proxy. Review Docker's [credential model](https://docs.docker.com/sandboxes/credentials/injection/)
and [network policy](https://docs.docker.com/reference/cli/sbx/policy/).
The service account, Docker engine, sandboxd, template, trusted image and
provider CLI are inside the trust boundary. A compromised trusted client
could use the account. Malicious source or tests could mislead the model or
produce misleading passing results. Review actual diffs and tests before merge.
The host cannot establish that issue text or source contains no private data
by pattern matching alone.

## Provisioning after operator approval

Use a dedicated local account and an approved WSL2 or Linux environment.
Run diagnostics from that account in the same non-interactive environment
as the future service. Keep the scheduler stopped throughout setup.

- The development machine used Ubuntu 24.04.5, WSL2 kernel 6.18.58.1,
  Python 3.12 and Docker Engine 29.10.2. The CLI contract is pinned to
  `docker-sbx` 0.57.0. The extracted client identified revision `9d19048`.
  Client and server v0.57.0 with API 0.68.0 passed local VM testing.
  A stale daemon had to be restarted in a session with the existing KVM group.
  Check for running jobs first. A shell with the new group cannot repair a stale daemon.
  The service user needs the same effective group as the daemon.
- Follow the [Docker installation instructions](https://docs.docker.com/sandboxes-cli/install/).
  The service user needs working nested virtualization and read/write access
  to `/dev/kvm`. Check `id` and `ls -l /dev/kvm`. After any separately
  approved group change start a fresh service session and repeat the checks.
  The doctor opens the device and queries the KVM API. A CPU flag alone
  cannot establish that a VM boots.
- Provision Docker Sandboxes sign-in and its credential store under that user.
  Check unlock and access in a fresh non-interactive session. Keep Docker
  account credentials separate from Codex. Start the user daemon explicitly
  with `sbx daemon start` if approved. Use a user-owned Unix socket without
  group or world write access. The local Docker engine must use the default
  Unix socket. Leave `DOCKER_HOST` unset. The adapter passes only home,
  user-session and fixed path/locale settings to sbx. Use the default state
  location for sandboxd. No automatic installation, login, reset, privilege
  change or service activation is part of the worker.
- Use an independently reviewed, offline shell template pinned by OCI digest.
  Include `/usr/bin/python3`, `sh`, coreutils, util-linux (`prlimit`,
  `setpriv`), Bubblewrap with `--disable-userns`, a merged `/usr` layout,
  working unprivileged user namespaces, UID/GID 10001 and all project tools
  under `/usr`. No credentials, startup integrations, repository files,
  remote package setup or mutable shared state. Preload the approved image
  using [local template load](https://docs.docker.com/reference/cli/sbx/template/load/).
  Confirm digest resolution with pull disabled in the opt-in test.
- Use a deny-only deployment. Inspect global and effective network and HTTP
  grants, any shell shortcut, credentials, kits, port forwards and MCP. Even
  one global allow rule or global secret blocks this adapter. Never reset a
  shared user's settings to make this pass. If the installed daemon omits
  required identity or mount information, stop and inspect a redacted
  synthetic response before updating the contract and regression tests.
- Build the provider from this revision under a separate image tag. Record
  its immutable image ID. Retain the previous image for rollback. The existing
  `ai-factory-codex-home` volume must already be provisioned. Do not copy
  personal credentials into the build or the VM.

```bash
cd ~/Factory
sbx --no-input version --json
sbx --no-input daemon status --json
sbx --no-input secret ls --global --quiet
sbx --no-input policy ls --decision allow --type network --quiet
sbx --no-input policy ls --decision allow --type http --quiet
sbx --no-input template load /path/to/approved-shell.tar
sbx --no-input template ls --all --digests --no-trunc --json
docker build --target architecture --build-arg CODEX_VERSION=0.179.0 --build-arg CLAUDE_VERSION=2.1.353 -f docker/Dockerfile -t brockfab-coding:local .
docker image inspect --format '{{.Id}}' brockfab-coding:local
```

For Claude build `--target claude` the same way and record its image ID as
`sbx.claude_image`. An empty value keeps Claude Coding disabled. The general
sbx doctor checks the Codex client. Admission checks the client of the
selected profile.

## Local configuration

Merge the `sbx` object from [profiles.example.json](../config/profiles.example.json)
into the ignored local profile without replacing existing grants. The following
fragment is intentionally inert. The two example digests are placeholders.
Replace the example repository key, tools and rights after reviewing the tree.

```json
{
  "sbx": {
    "enabled": false,
    "isolation_verified": false,
    "version": "0.57.0",
    "template": "example.invalid/offline-shell@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "provider_image": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "cpus": 2,
    "memory_mib": 2048,
    "repositories": {
      "owner/example": {
        "publish": ["src/", "tests/"],
        "exclude": ["private/"],
        "checks": ["python3 -B -m unittest discover -s tests -q"]
      }
    }
  }
}
```

A trailing slash grants a directory prefix. Otherwise a rule names a single
file. Each approved issue still needs exact file paths, required evidence,
base, repo, full flag and request hash in `scheduler.scopes`. Coding reads the
whole sanitized Git tree at that SHA. Here `sources` identifies required
evidence. Review exclusions before authorizing that broader read. No local
checkout, history, private profiles or credentials are copied. Source input
and export support regular 100644 UTF-8 files. The repository's trusted
`limits` object accepts the following integers. Unknown keys and out-of-range
values fail admission. Every minimum is one. The final tree must fit the file
count and the sum of input and change budgets.

| Key | Default | Maximum |
|---|---:|---:|
| files | 256 | 4096 |
| input_bytes | 2000000 | 25165824 |
| file_bytes | 512000 | 2097152 |
| change_bytes | 2000000 | 8388608 |
| command_bytes | 65536 | 65536 |

The change budget counts whole new and modified file contents. A trusted
exporter enumerates the complete tree and sends a path-bound SHA-256 reference
for unchanged files. The host checks it against its original, reconstructs the
tree, validates the delta and supplies a fresh verification copy. Transport
has a separate 48 MiB wire ceiling. Avoid generated files and use `python3 -B`.
No output pattern is ignored. Links, special files, mode changes, hidden
targets, workflows and protected policy paths remain blocked.

Deletion defaults to denied. Only `allow_delete: true` in the trusted
repository policy permits removal of explicitly scoped files. A rename is
a delete and an addition in a single Git tree. Both paths must pass the
repository and issue checks. Git infers rename history. The publisher
revalidates the full diff and emits a null SHA for each removed path.
New and modified files require both grants.

### Documentation in the VM

Documentation and Architecture tickets normally get one model turn in a plain
container without tools. Add a `documentation` policy to a repository to run
them in the VM instead. The role, branches and Markdown-only rule stay the
same. The worker can then run tools from the repository, such as a reference
checker, and correct its findings before the PR exists.

```json
"owner/example": {
  "publish": ["src/"],
  "checks": ["python3 -B -m unittest discover -s tests -q"],
  "documentation": {
    "publish": ["docs/", "README.md"],
    "checks": ["python3 -B ../base/tools/check_references.py --root ../base --format json > ../known.json; test $? -le 1 && python3 -B ../base/tools/check_references.py --root . --rules ../base/tools/reference_rules.json --baseline ../known.json"]
  }
}
```

The `documentation` object takes the same keys as the repository policy and
inherits nothing from it. Removing it restores the plain container. These runs
use `scheduler.coding_timeout` and need the sbx prerequisites of this guide.
The scope of the ticket still names every writable `.md` file.

Names such as `access-token.md` are normally withheld from the VM. For
documents, an exact entry in the `paths` or `sources` of the ticket scope
overrides this word filter. Coding tickets, credentials in file contents,
`exclude` entries and names such as `.env` or `*.key` are unaffected.

### Checks and corrections

The host runs the `checks` in a fresh copy of the result named `verify`. The
folder `../base` next to it holds the frozen original, so a check can use the
tool and the rules from there and compare both states. Both folders are
rebuilt before every attempt.

If a check fails, a file outside the scope changed or the report breaks a rule,
the reasons go back to the worker in the same session. It gets three
corrections within the same command and time limits. After that the run fails
and the ticket becomes Blocked with the reason. This applies to Coding too.
Nothing is published before all checks pass.

The existing effort ladder and standard speed remain in force. Approve only
verified profiles in `roles.coding.authorized`. A repository grant alone
does not authorize a worker. The scheduler, native synchronization, schema
and publisher checks from the [operating guide](OPERATIONS.md) still apply.

## Validation sequence

```bash
python3 -B -m factory doctor
python3 -B -m factory doctor --sbx
python3 -B -m unittest discover -s tests -q
FACTORY_DOCKER_TESTS=1 FACTORY_CODEX_TESTS=1 python3 -B -m unittest discover -s tests -q
```

The second doctor reports disabled or unverified profiles as unavailable.
Its local checks do not start a paid turn or prove a valid subscription.
The standard suite uses doubles. The expanded suite needs the images from the operating guide
and cached `python:3.12-slim`. It adds network-disabled shell containers, a
synthetic provider and a controlled relay endpoint. It also checks the
existing document and Investigation paths. There is no production Docker
substitute for a missing VM.

Only after local VM provisioning and approval, run the opt-in tests.
They set the two sbx switches in memory for synthetic assignments, use
mocked GitHub and avoid the Codex auth volume. They create real local VMs.
Two concurrent jobs plus the daemon need sufficient WSL memory and disk.

```bash
FACTORY_SBX_TESTS=1 python3 -B -m unittest discover -s tests -p test_sbx.py -k LocalVMTests -v
FACTORY_SBX_TESTS=1 python3 -B -m unittest discover -s tests -p test_coding_flow.py -k LocalFlow -v
```

Confirm the host sentinel received no connection, no synthetic secret was
visible, the timed-out workload and descendants stopped, both VMs were
removed and the concurrent Feature and Bug produced independent test receipts,
correct mock PRs and one comment each. The opt-in tests print and retain
their private evidence directories under the temporary directory. Preserve
them until any uncertain VM ownership is reconciled. Inspect daemon state after failure.
Only after reviewing actual isolation evidence may the operator mark
`isolation_verified` true and enable `sbx`. Keep `scheduler.enabled` false.

With separate permission for subscription and read-only GitHub access, run
the following checks. The first opens the trusted provider channel for
account and model catalog discovery only. It stops before creating a thread.
A successful catalog lookup still leaves effective turn settings to verify.

```bash
python3 -B -m factory check-profile --role coding --profile sol-high
python3 -B -m factory doctor --sbx
python3 -B -m factory preflight
python3 -B -m factory queue
```

For the smallest separately approved live smoke test, use one existing
private Feature, one harmless text file in an allowed directory and a
deterministic offline test. Use one slot, one approved profile, standard
speed, and no other eligible Todo items. Confirm permission for model usage
and publication before enabling the scheduler for manual ticks. Verify the
effective profile, VM removal, exact diff, one linked PR, one comment and
In Review. Stop admission again. Leave merge and any deployment to the human.

## Evidence, recovery and rollback

- The defaults are 2 vCPUs, 2048 MiB and a maximum 3600-second assignment
  (`scheduler.coding_timeout`). Other roles keep `scheduler.timeout`.
  Each guest command has a 256-process per-user limit, 1024 file descriptors
  and a 64 MiB per-file limit. Transfers are bounded at 48 MiB. The bridge
  accepts at most 64 model turns. It passes on up to 64 KiB of output per
  command and shortens longer output in the middle.
  The trusted provider has its own 1 CPU, 1 GiB and 96-process ceiling.
  sbx 0.57.0 create exposes no per-VM disk quota. The guest overlay
  reported 20 GiB. Never treat this display as a host allocation guarantee.
  The worker's persistent workspace uses a guest-only 256 MiB tmpfs with
  16384 inodes. Each shell also has a 64 MiB private temporary mount.
  The host stops the VM if fewer than 1 MiB or 32 inodes remain in the
  workspace after a command. Two concurrent jobs can use 640 MiB on these
  mounts. This excludes guest system files, other kernel memory, daemon
  storage, images, local snapshots, command receipts and retained logs.
  For production, provision dedicated quota-backed storage for the daemon
  and evidence, budget retention separately and test exhaustion with two
  jobs. Free-space monitoring alone is insufficient. Cleanup can extend
  beyond the deadline.
- sbx stops a VM 30 seconds after its last session ends. The supervisor keeps
  one idle session open during the assignment, because a single model turn can
  take minutes. The session ends with the supervisor. A stopped VM is never
  restarted.
- Activity decides whether a worker hangs, not the time between two commands.
  A model turn ends the run after 10 minutes without any data from the
  provider. A command is stopped after 10 minutes in which its process tree
  used less than one second of processor time, or after 20 minutes in total.
  Then only the command ends. The worker receives exit code 124 and continues
  in the same VM. A `sleep` during a background build therefore counts as work.
- A Claude login must outlast the whole run plus 10 minutes. A Coding ticket
  stays in Todo while less than that remains, until the login can be renewed.
- Inspect `jobs`, `status RUN_ID` and `logs RUN_ID`. Under the private run
  directory inspect `status.json`, `sbx.json`, `stage.json`, `metrics.json`,
  `commands.jsonl`, `completion.json`, `changes.diff` and `output/result.json`.
  Scripts are private. Raw shell output is excluded from logs. Match the
  ordered command hashes, exit codes and stream hashes against the result.
  For reproduction import the frozen export into another approved disposable
  environment and rerun the recorded verification scripts in order. Never
  replay arbitrary scripts on the host. A missing dependency calls for a
  reviewed template change or a specific blocker question.
- `stop RUN_ID` requests cancellation. Poll status for confirmed cleanup.
  A supervisor lock and once marker prevent relaunch. A lost connection,
  partial export or expired run confers no publication authority. A missing
  immutable VM identity, replaced resource or failed removal keeps the claim
  held. Compare the private checkpoint with `sbx --no-input inspect NAME --json`
  and the daemon socket identity. Never remove by name alone. Resolve
  ambiguous ownership manually. Recheck the provider container ID and owner
  labels too. Avoid global prune and reset. Once reconciled, `recover RUN_ID`
  allows the next authorized tick to retry verification. Inspect GitHub
  refs, SHA, PR and marked comment first if a write receipt is missing.
  A revoked, unpublished result can use the existing Backlog and `--discard`
  procedure. Use `--release` only for a resolved, inactive claim outside Todo.
- To roll back, stop scheduling, cancel or finish active work, confirm cleanup
  and reconcile pending writes. Disable the sbx switches and remove Coding
  profile grants. Restore the earlier reviewed image and code as needed.
  Keep the private run directory, claims and GitHub artifacts for auditing.

## Template lifecycle

[Sandbox.Dockerfile](../docker/Sandbox.Dockerfile) records the provided
Debian 13 build recipe with a pinned base. Build it in a trusted provisioning
environment with approved package sources. The recipe uses live apt versions,
so a rebuild may differ. Use a dated repository snapshot and retain the
reviewed OCI artifact to reproduce exact bytes. Never reuse a mutable tag
as the trust anchor.

```bash
docker build --platform linux/amd64 -f docker/Sandbox.Dockerfile -t brockfab/offline-shell:next .
docker image inspect --format '{{.Id}} {{.Config.User}}' brockfab/offline-shell:next
docker save -o /tmp/brockfab-shell-next.tar brockfab/offline-shell:next
sbx --no-input template load /tmp/brockfab-shell-next.tar
sbx --no-input template ls --all --digests --no-trunc --json
```

Use the repository and digest from local template listing, then confirm the
running sandbox's `image_digest`. This installation resolved
`docker.io/brockfab/offline-shell@sha256:644205f490368d7a39a471219bfb39d6d6e5d53b6e2c5bcdfa3f803c5b07b5f0`.
The built-in shell name follows Docker's latest kit release. The adapter
requests the exact kit digest in `factory/sbx.py` instead. It checks that
digest, the template digest, CPU and RAM,
empty host and runtime mounts and a static empty MCP list. The outer
sandbox reports a proxy and MCP gateway. Only the inner command namespace
is available to repository code. It has no route to those services.
A kit update requires fresh inspection. Cached kit availability and
offline startup from a completely empty daemon cache are separate concerns.

Build separate reviewed variants for Python wheels or Node and TypeScript
using locked dependencies, package hashes and an approved provisioning
pipeline. Place tools under the guest's read-only `/usr`. Do not copy
credentials or run untrusted install hooks during provisioning. The current
profile pins one template. A future host-side repository-to-digest mapping
should require a tested template and freeze its identity with the claim.
The worker must never select or download its own image.

## Proposed changes requiring separate approval

**Todo admission.** Keep exact issue paths and request hashes for now.
A replacement would bind a versioned per-repository and role policy to
the issue type, immutable project identity, permitted branch prefix,
approved directories and protected paths. Allow optional issue-specific
restrictions only by intersection. Freeze the policy hash, issue content
and base SHA automatically on Todo. Before every write re-evaluate both
frozen and current permissions and hold on drift. Serialize overlapping
directory grants or reserve concrete paths before publication. Compare a
read-only shadow queue against current decisions before opting in per repo.
Issue prose and model output never grant rights.

**Binary input.** Keep arbitrary binary data excluded or reject intake.
A separate read-only asset manifest could authorize specific file types,
paths, sizes and digests. Verify content before transfer, prohibit extraction
and exclude assets from publication. This needs a byte-preserving transport,
a separate asset budget and independent deletion checks. It is not enabled.

## Development evidence

Standard discovery passed 78 tests and skipped 25. The expanded Docker and
Codex offline suite passed 100 tests and skipped only the three separately
executed real VM tests. All three passed under the existing KVM group.
The private test profile pins the imported template and an offline provider
image built from the existing Architecture image plus updated Node modules.
The normal doctor passed. With KVM group membership, the sbx doctor reports
only the two intentionally disabled operator gates.

The actual WSL2 host passed the VM isolation and timeout test and two
concurrent synthetic jobs from Todo through In Review. The simulated
provider and GitHub endpoints produced one PR and one marked comment per
issue. Real shells observed a failure, changed a file, passed the test and
passed a separate check on the reconstructed export. Distinct VM identities,
workspace sentinels, cleanup and repeated reconciliation were checked.
The inner probe confirmed UID/GID 10001, Bubblewrap 0.12.0 with user
namespaces, no effective or bounding capabilities, no external interface
and no accessible host sentinel or injected synthetic credentials.

| Measurement | Observed sample |
|---|---|
| Single VM readiness including policy checks | 7.52 s |
| Concurrent readiness including admission | 10.46 and 10.77 s |
| Through collection | 45.30 and 37.98 s |
| Complete concurrent test including mock publication | 60.22 s |
| Guest MemTotal minus MemAvailable at startup | 76.4 and 71.9 MiB |
| sbx df container sizes at startup | 5021696 and 5132288 bytes |
| Shared image size reported by sbx df | 297262096 bytes |
| Test runner peak RSS shared across both threads | 29304 KiB |

These are samples, not peak VM RSS or physical host disk allocations.
An 8,000,000-byte synthetic project with 1,000 files transferred in
2.402 s (10,690,890 wire bytes). A one-file edit took 2.402 s. Export
took 2.118 s with 87,005 bytes of hashes sent and 103,828 bytes received.
Times include CLI and policy checks. No GitHub blob retrieval or model
latency is included. Per-file GitHub reads and the full verification copy
remain scaling costs. Filling the workspace triggered controlled shutdown
and confirmed removal. The real Codex client previously rejected an empty
test volume. Authenticated subscription traffic and live publication remain
untested. Both persistent sbx switches and scheduling remain disabled.
