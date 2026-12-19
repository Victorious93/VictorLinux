# Development worker foundation — isolated checkout preparation

Stage 2A of the [universal agent gateway](AGENT_GATEWAY.md). This is a local,
owner-initiated preparation utility, not a remote execution operation. The
existing coordinator remains the only scheduler. No external AI process is
launched and no device or client gains new authority.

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

## Security boundary

Only trusted owner-selected source repositories and stable, owner-controlled
directories are supported. The checkout contains the repository's tracked
files and reachable history; use repositories with no secrets or unapproved
data. This is **not** an OS sandbox or a security boundary against malicious
processes running as the same user. Git config is not an enforcement mechanism
for arbitrary code, networking, access to other workspaces, or credentials.
Before remote execution, use an independent unprivileged identity and an
enforced filesystem/network/process sandbox with explicit resource limits.
No signing, push, PR, merge, provider credentials, or provider command
execution are implemented.

## Verification

```sh
python3 -m unittest discover -s fleet/tests -p 'test_dev_workspace.py' -v
```

Tests use actual local Git repositories to check pinned commits, independent
attempts, source preservation, private roots, invalid identifiers, cleanup,
and ignored inherited Git environment. CI and real host acceptance are
separate evidence. No claim of live coding-agent execution.

## Next gates

- Add typed task/adapter contracts and owner-approved project/workspace policy.
- Enforce process isolation, deadlines and output limits; support cancellation
  and durable attempt state with the existing coordinator's lease/fence.
- Add provider adapters and capability detection, starting with Codex and
  Claude Code but without making either a dependency.
- Integrate scoped artifact/patch handoffs, cross-agent review, and CI-gated PRs.
- Integrate VictorBots and DroidCommand through the existing client boundary.
- Test interrupted execution, revoked leases, credential isolation, recovery,
  provider compatibility and real host operation before enabling remote jobs.
