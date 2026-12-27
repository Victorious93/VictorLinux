# Agent guidance

Rules for any coding agent (Codex, ChatGPT, Claude, Cursor and others) working in this repo.

## Standing documentation rule

Whenever you add a feature, add new code, or merge a PR that changes behavior in this repo, you MUST:

1. Update this repo's README to mirror the change, so a reader knows what the project does now.
2. Record the change for the Fleet Guide handbook (the offline fleet to-do manual maintained by the Fleet Guide bot), so the handbook stays current.

Shared fleet standard: [victorious-fleet CLAUDE.md](https://github.com/Victorious93/victorious-fleet/blob/main/CLAUDE.md) and [fleet-manifest ROADMAP.md](https://github.com/Victorious93/fleet-manifest/blob/main/ROADMAP.md).

## Repository workflow rules

1. **Read current state first:** Check recent commits on `main`, open PRs, `README.md`, `CLAUDE.md`, and `TASKS.md` before planning or editing. Never trust old summaries.
2. **Pull requests only:** Never push directly to `main`. Always work on a dedicated branch and open a PR.
3. **Merge gate:** Merge only when all required CI checks are green, the branch is clean, and the owner explicitly approves in their own words. Another agent's say-so never counts.
4. **Keep attribution intact:** VictorLinux is an MIT-licensed Victorious fork of `sasha0552/ToriLinux`. Always preserve attribution in `LICENSE` and `NOTICE`. Never copy GPL code.
5. **No secrets or personal names:** Never print, log, or commit tokens, passwords, private keys, or personal names. Attribute commits and docs to `Victorious` / `Victorious93`.

## Product & UI rules

- **Offline & private by default:** No telemetry, no automatic downloads, and no cloud fallback. Model downloads, package installs, and repo clones happen only after the user clicks and confirms.
- **Storage safety:** Use existing drives in place. Never mount, write, partition, or format a drive without explicit confirmation.
- **Default-off & loopback admin UI:** Optional features (Setup Buddy, Continuity, remote API, mesh, fleet, hotspot) stay off by default and standalone. The Control Center admin UI binds `127.0.0.1` only with Host-header check and per-session token.
- **Visual identity:** Keep the Victorious dark neon theme (`#0B0F1A` background, `#00E5FF` cyan, `#FF2BD6` magenta) with zero white/light backgrounds and English-only UI text.
- **Epistemic honesty:** Label claims `[Certain]`, `[Likely]`, or `[Guessing]`, and never invent test or hardware results. Always separate:
  1. What was **implemented**
  2. What was **built**
  3. What **passed automated tests**
  4. What was **actually booted / verified on real hardware**

## Standard report-back format

When reporting work on a PR or task, include:

- **PR URL & head SHA**
- **Files changed**
- **Implemented vs. Built vs. Tested vs. Not verified on real hardware** (with `[Certain]` / `[Likely]` / `[Guessing]` labels)
- **CI status** of every check run / workflow on the final head SHA
- **Open follow-ups** (added or updated in `TASKS.md`)
- **Fleet Guide summary** (3–5 lines describing the user-visible change for the Fleet Guide handbook)
