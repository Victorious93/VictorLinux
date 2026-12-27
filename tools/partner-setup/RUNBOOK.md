# Partner runbook

This guide is for the Victorious partner setup.

It is written for someone who knows very little about computers.
The guide bot should follow this page, one step at a time.

Short rules for the bot:

- Give one step. Wait for the person to say it is done.
- Tell them what they should see.
- If a check says FAIL, use the matching fix below.
- Do not ask them to delete disks, flash a phone, or unlock a bootloader.
- Do not ask for anyone else's password, GitHub token, or login.
- The partner uses his own GitHub account and his own guide bot.

## What this setup does

This first version sets up the PC, the phone cable check, and one small chat model.

It does not install the full system layer yet.
It does not flash phones.
It does not change the operating system on the phone.

The PC this is written for:

- Ubuntu 24.04
- Ryzen 5 5500
- Radeon RX 6800 XT
- 16 GB memory

## Before you start

1. Turn the PC on.
2. Connect it to the internet.
3. Have the phone and a USB cable nearby.
4. Open **Terminal**. It is the app where you type commands.

You should see a window with a prompt. That is normal.

## Step 1. Start the setup

Paste this one line and press Enter:

```sh
git clone https://github.com/Victorious93/victorious-partner-setup.git && cd victorious-partner-setup && bash install.sh
```

This downloads the setup folder and starts the install.
If the folder is already downloaded, open it and run `bash install.sh`.

If it asks for your computer password:

- Type the password.
- Press Enter.
- The letters will not appear. That is normal.

You should then see lines like:

```text
Step 1 of 8: checking this PC
Step 2 of 8: installing basic tools
```

The steps are:

1. Checking this PC
2. Installing basic tools
3. Installing AMD GPU drivers and ROCm
4. Setting up Python
5. Installing the model runtime
6. Downloading the Victorious repos
7. Downloading the small base model
8. Setting up phone pairing

Some steps take several minutes. Wait. Do not close the window.

When it is done, you should see:

```text
Setup finished
```

If it says to restart the PC:

1. Restart the PC.
2. Open Terminal again.
3. Go back to the `victorious-partner-setup` folder.
4. Run `bash install.sh` again.

Running it again is safe. It skips work that is already done.

## Step 2. Connect the phone

1. On the phone, turn on **USB debugging**.
   If you do not know where that is, ask the guide bot. It is usually under Developer options.
2. Plug the phone into the PC with the USB cable.
3. Unlock the phone.
4. If the phone asks **Allow USB debugging?**, tap **Allow**.

## Step 3. Run the checks

Type this and press Enter:

```sh
bash verify.sh
```

Each line starts with **PASS**, **WARNING**, or **FAIL**.

- PASS means that check worked.
- WARNING means a note. It does not fail the whole run.
- FAIL means that check needs a fix.

Vulkan is the main graphics path for the RX 6800 XT. ROCm is experimental.
If the ROCm line is red, but Vulkan passed and the model answered, the ROCm line is a **WARNING**.
The overall result can still be **PASS**.
If the model cannot answer at all, the model check is a FAIL, and a failed ROCm check stays a FAIL.

At the end you should see either:

```text
Result: PASS
```

or:

```text
Result: FAIL
```

If the result is PASS, go to Step 4. A ROCm WARNING is allowed when the result is PASS.

If any line is FAIL, find that name below.

## If a check is red

### ubuntu

The PC is not Ubuntu 24.04.
Stop and tell the owner. Do not install a different system yourself.

### gpu

The PC did not show the RX 6800 XT.
Check that the monitor cable is in the graphics card, not the motherboard.
Restart once and run `bash verify.sh` again.
If it is still red, tell the owner.

### amdgpu

The AMD graphics driver is not loaded.
Restart the PC and run `bash verify.sh` again.
If it is still red, run `bash install.sh` again.

### vulkan

The graphics card was not seen by Vulkan.
Run `bash install.sh` again, then `bash verify.sh`.
If it is still red, tell the owner.

### rocm

ROCm did not report gfx1030.

If the line says **WARNING**, Vulkan passed and the model answered.
Vulkan is the main path for the RX 6800 XT. ROCm is experimental.
The overall result can still be PASS. Tell the owner about the warning.
You do not need to treat the setup as failed.

If the line says **FAIL**, Vulkan did not pass or the model did not answer.
This can happen if the PC needs a restart after install.
Restart, run `bash install.sh` again, then `bash verify.sh`.
If it is still FAIL, tell the owner.

### python

The Python environment is missing.
Run `bash install.sh` again.

### llama

The model runtime is missing.
Run `bash install.sh` again and wait for Step 5 to finish.

### repos or repo-...

A Victorious repo did not download.
Check the internet.
Run `bash install.sh` again.
These repos are public, so you should not need a token.
If a private repo is added later, use your own GitHub token:

```sh
export PARTNER_GITHUB_TOKEN='paste-your-own-token-here'
bash install.sh
```

Do not use anyone else's token.
Do not paste the token into a report or a chat.

### model-file

The model file is missing or damaged.
Check the internet and free disk space.
Run `bash install.sh` again.

### model-answer

The model did not answer.
Wait one minute and run `bash verify.sh` again. The first start can be slow.
If it is still red, run `bash install.sh` again.
If it is still red after that, tell the owner.

### phone

The phone is not ready.

- If it says no phone is connected, plug in the USB cable.
- If it says the phone has not tapped Allow, unlock the phone and tap Allow.
- Try another USB cable if nothing appears.
- Then run `bash verify.sh` again.

### model-link-local

The model service on this PC is not reachable.
Run `bash verify.sh` again after the model has had a minute to start.

This check only means the model service answered on this PC.
It does not mean the phone finished Model Link pairing.
No phone app speaks Model Link yet. [Likely] That phone side is still future work.

## Step 4. Make the report

Type this and press Enter:

```sh
bash report.sh
```

It runs the checks again and saves two files.
It prints where they are. The folder is:

```text
~/.local/share/victorious-partner/reports/
```

Send both files to the owner.
One is easy to read. One is for computers.

The report does not include passwords, tokens, or phone serial numbers.

## Step 5. What to tell the owner

Say one of these:

- All checks passed, and I sent the report.
- The result was PASS, with a ROCm warning. I sent the report.
- Some checks failed. The red lines are: ...
- I sent the report.

## What this kit does not do yet

- It does not build or install phone apps.
- It does not pair Model Link from a phone app.
- It does not set up Victorious Mesh or remote access from another city.
- It does not install VictorLaunch, VictoriousOS, VictorRecovery, or DreamOS.

Those come later, after this PC, phone, and model base works.
