# Development worker foundation — isolated checkout preparation

Stage 2A of the [universal agent gateway](AGENT_GATEWAY.md). This is a local,
owner-initiated preparation utility, not a remote execution operation. The
existing coordinator remains the only scheduler. No external AI process is
launched and no device or client gains new authority. Stage 2B adds a
separate owner-local job runner for named allowlisted profiles inside a
prepared workspace; see below.

## Prepare an attempt

On a normal Linux user account with Git installed, select a trusted local
repository and a full commit hash you have reviewed. Use a separate private
workspace directory (not within the source repository):

```sh
git -C /path/to/trusted/repo rev-parse HEAD
PYTHONPATH=/path/to/VictorLinux/fleet python3 -m victorfleet.dev_workspace \
  --repo /path/to/trusted/repo \
  --root "$HOME/.local/state/victor-dev-workspaces" \
  --commit REPLACE_WITH_FULL_COMMIT_HASH \
  --task example-task
```

On an installed image use PYTHONPATH=/usr/local/lib/victorfleet. The source
must already exist locally; the tool does not download it. Each invocation
creates a fresh private directory, a standalone Git checkout on
victor-task/<task>, and workspace.json with its exact base, checkout path,
and preparation state. Duplicate task labels create distinct attempts; this
utility does not own leases, deduplication, or scheduling. Do not infer that a
prepared checkout is an active or completed job.

The checkout is an independent clone rather than a linked Git worktree:
agents editing separate copies do not share writable Git refs or metadata.
The clone uses the explicit local source, no hardlinks or object alternates,
no submodule recursion, no inherited Git configuration, no templates/hooks,
and removes its origin. It disables Git transports in the resulting local
config. It never changes the source repository's refs or commits. Git commands
are time-bounded and a failed preparation removes only its newly created
directory. An interrupted process or host crash may leave an orphan workspace;
inspect it locally instead of reusing it automatically.

## Save and recover tracked changes

Pause editors or agents in the attempt before taking a checkpoint. Pass the attempt
directory that contains `workspace.json`:

```sh
PYTHONPATH=/path/to/VictorLinux/fleet python3 -m victorfleet.dev_workspace \
  --checkpoint /path/to/workspaces/example-task-ATTEMPT
```

The reported patch contains tracked changes against the original pinned commit,
including staged new files and later commits. It excludes untracked files, changes
inside submodules, staging state and Git history. Checkpoints are private local
files capped at 8 MiB. Review the patch before sharing it because tracked files
may still contain credentials or private data.

To recover, prepare a **fresh** attempt at the checkpoint's `base_commit`.
Check the patch there first and apply it only if the check succeeds:

```sh
git -C /path/to/fresh/checkout apply --check /path/to/changes.patch
git -C /path/to/fresh/checkout apply /path/to/changes.patch
```

If the check reports a conflict, inspect the patch and workspace before proceeding.
Recovery is owner-controlled. Checkpoint creation leaves the checkout and the
source repository untouched.

## Stage 2B — local allowlisted development jobs

After a workspace is prepared, the owner may run a named job profile inside
that attempt. This is still a local CLI, not a coordinator operation and not
a general remote code execution API. Approval is the owner invoking the
command on a workspace they prepared. There is no arbitrary command string,
no `shell=True`, and no inherited provider credentials.

```sh
PYTHONPATH=/path/to/VictorLinux/fleet python3 -m victorfleet.dev_jobs --probe-sandbox
PYTHONPATH=/path/to/VictorLinux/fleet python3 -m victorfleet.dev_jobs --list-profiles
PYTHONPATH=/path/to/VictorLinux/fleet python3 -m victorfleet.dev_jobs \
  --workspace /path/to/workspaces/example-task-ATTEMPT \
  --profile git-status --timeout 60 --json
```

Allowlisted profiles:

| Profile | Kind | Command |
|---|---|---|
| `git-status` | read-only | fixed `/usr/bin/git status` in the checkout |
| `git-diff-stat` | read-only | fixed `/usr/bin/git diff --stat` in the checkout |
| `pytest` | test | `/usr/bin/python3 -m pytest` on relative checkout paths |
| `unittest` | test | `/usr/bin/python3 -m unittest` on relative modules or files |
| `python-compile` | check | `/usr/bin/python3 -m py_compile` on relative `.py` files |

Extra arguments are optional and strictly validated. The runner rejects
unknown profiles, `-c` / `--eval`, `..`, absolute paths, shell
metacharacters, and any command that is not one of the named profiles.

Jobs refuse to start as root. The workspace must be the private 0700
directory produced by this tool: owner-owned `workspace.json`, no symlinks,
and a checkout path that stays inside the workspace. Each job runs in its
own process group with a wall-clock timeout (default 60 s, maximum 300 s),
CPU and file-size limits, optional `--memory-mib`, and `SIGKILL` of the
whole group on timeout or cancellation. Captured stdout and stderr are
capped at 64 KiB each, stripped of ANSI/control characters, and redacted
for common token and private-key patterns before the receipt is returned
or saved under `jobs/` in the workspace.

Network isolation is required by default. `--probe-sandbox` actually runs
`bwrap --unshare-net` and `unshare -Urn` / `unshare -rn`; it reports why a
method is missing or failed and never claims isolation that did not work.
If neither method works, the job fails closed unless the owner passes
`--allow-unsandboxed-local`. That opt-in is for local owner testing only
and is recorded as `network_isolated: false` on the receipt.

### Sandbox availability by edition

This review is from the current package lists, not from a booted image.

| Edition | `unshare` | `bwrap` / bubblewrap | Notes |
|---|---|---|---|
| Arch portable | Expected from `util-linux`, pulled in by `base` | Not listed in `packages.x86_64.jinja2` | Probe at runtime; kernel user-namespace policy still decides whether `-Urn` works |
| Debian portable / installer preview | Expected from essential `util-linux` | Not listed in `debian-edition/config/package-lists/` | Same runtime probe; image lists were not changed |
| Raspberry Pi | Expected from Debian essential `util-linux` | Not listed in `pi-edition/profiles/` | Never booted on hardware for this runner |

`unshare` can isolate the network namespace. It is not a filesystem
sandbox. `bwrap` is preferred when the probe shows `--unshare-net` works,
because it can also bind the workspace and hide the rest of the host
tree. Until an edition packages bubblewrap and a booted image is probed,
treat filesystem isolation as unavailable unless the local probe reports
working `bwrap`.

## Security boundary

Only trusted owner-selected source repositories and stable, owner-controlled
directories are supported. The checkout contains the repository's tracked
files and reachable history; use repositories with no secrets or unapproved
data. Stage 2A checkout preparation is **not** an OS sandbox. Stage 2B jobs
add allowlists, no-root refusal, resource limits, process-group cleanup,
output sanitizing, and network isolation when the host probe succeeds.
They are still not a security boundary against malicious processes running
as the same user. The Linux worker can offer the same allowlisted profiles
as opt-in `dev.run` jobs after owner approval; that path is documented in
[LINUX_WORKER.md](LINUX_WORKER.md) and is not a general remote execution API.
Git config is not an enforcement mechanism
for arbitrary code. No signing, push, PR, merge, provider credentials, or
provider command execution are implemented. Do not expose this runner as a
general remote execution API.

## Verification

```sh
python3 -m unittest discover -s fleet/tests -p 'test_dev_workspace.py' -v
python3 -m unittest discover -s fleet/tests -p 'test_dev_jobs.py' -v
```

Workspace tests use actual local Git repositories to check pinned commits,
independent attempts, source preservation, private roots, invalid
identifiers, cleanup, and ignored inherited Git environment. Job tests
cover allowlist refusal, root refusal, sandbox probe and fail-closed
defaults, optional unsandboxed local receipts, timeout and cancellation of
child processes, output bounds, redaction, and invalid workspaces. When
the host kernel allows it, one test runs a real network-isolated job. CI
and real host acceptance are separate evidence. No claim of live
coding-agent execution, ISO boot, or physical hardware verification.

## Next gates

- Add typed task/adapter contracts and owner-approved project/workspace policy.
- Wire durable attempt state, leases and fencing through the existing
  coordinator before any remote job is offered.
- Package and boot-probe bubblewrap or an equivalent filesystem sandbox on
  each edition; keep network isolation fail-closed when the probe fails.
- Add provider adapters and capability detection, starting with Codex and
  Claude Code but without making either a dependency.
- Integrate scoped artifact/patch handoffs, cross-agent review, and CI-gated PRs.
- Integrate VictorBots and DroidCommand through the existing client boundary.
- Test interrupted execution, revoked leases, credential isolation, recovery,
  provider compatibility and real host operation before enabling remote jobs.
