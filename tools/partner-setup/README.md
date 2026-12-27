# Victorious partner setup

A repeatable setup and test kit for a Victorious partner with the same PC hardware.

Version 1 covers the PC, a USB phone check, and one small local model.

## Files

- `QUICKSTART.md` — paste one line, then follow the bot
- `RUNBOOK.md` — step-by-step guide for the partner and the guide bot
- `install.sh` — one-command setup, safe to run again
- `verify.sh` — PASS/WARNING/FAIL checks. A failed ROCm/gfx1030 check is a WARNING when Vulkan and the model answer both pass. Vulkan is the main RX 6800 XT path. ROCm is experimental.
- `report.sh` — text and JSON report
- `repos.txt` — public repos cloned in version 1
- `lib.sh` — shared paths

## One line

Paste this in the Terminal. It downloads this repo and runs the setup:

```sh
git clone https://github.com/Victorious93/victorious-partner-setup.git && cd victorious-partner-setup && bash install.sh
```

Then:

```sh
bash verify.sh
bash report.sh
```

## Accounts

The partner uses his own GitHub and his own guide bot.
No owner token is stored here.
Public repos clone without a token.
If a private repo is added later, the partner sets `PARTNER_GITHUB_TOKEN` to his own token.

## Model

Default: official `Qwen/Qwen3-0.6B-GGUF` file `Qwen3-0.6B-Q8_0.gguf`, Apache-2.0.

Optional: `VICTORIOUS_BASE_MODEL=1.7b` selects official `Qwen3-1.7B-Q8_0.gguf`, also Apache-2.0.

## Status

The scripts were syntax-checked only.
They were not run as an install, and they were not tested on the partner PC or a phone.
