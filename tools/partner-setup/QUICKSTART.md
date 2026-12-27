# Quick start

For the Victorious partner PC.

1. Open the Terminal.
2. Paste this one line and press Enter:

```sh
git clone https://github.com/Victorious93/victorious-partner-setup.git && cd victorious-partner-setup && bash install.sh
```

3. If it asks for your computer password, type it and press Enter. The letters will not show. That is normal.
4. Wait until it says **Setup finished**.
5. Then follow your guide bot. It will ask you to run:

```sh
bash verify.sh
bash report.sh
```

If a line says **FAIL**, do not guess. Tell the guide bot which line is red.
A **WARNING** on the ROCm line is allowed when Vulkan passed and the model answered. The result can still be PASS.

You use your own GitHub and your own guide bot. You do not need anyone else's password or token.
