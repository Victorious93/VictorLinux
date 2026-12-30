# Night School on VictorLinux

Night School is an opt-in experiment for training and qualifying a small model on synthetic courier tickets in English and Hinglish. It predicts an intent, a priority and a hypothetical refund. It runs from this checkout with Python 3 and the standard library.

```bash
cd tools/night-school
python3 -m unittest -v
export NIGHT_DB="$HOME/.local/state/victorlinux/night-school.sqlite3"
mkdir -p "$(dirname "$NIGHT_DB")"
python3 desk.py seed
python3 desk.py idle --output "$(dirname "$NIGHT_DB")/training"
python3 desk.py request late_parcel:en:0:0
python3 desk.py metrics
```

The reference teacher works offline. To try a model already installed in Ollama, set `NIGHT_TEACHER=ollama` and `NIGHT_TEACHER_MODEL` to its installed tag for every command. The tool calls Ollama on loopback, disables HTTP proxies and redirects, and rejects other teacher types. Use a separate fresh ledger if you change the weights behind a teacher tag.

## Fit and evaluate a candidate

- The seed job creates 96 synthetic fixtures. The training file contains 64 rows and excludes the 32 held-out cases by template family. A repeated export returns the same content-addressed file.
- Run the provided training notebook on an owner-selected compatible NVIDIA GPU. In the notebook set `TRAIN_FILE` to the exported JSONL. Send only that synthetic file if using an external training environment. Alternatively, call `python3 desk.py idle --trainer /path/to/gpu-env/bin/python train.py --output /path/to/new/candidate --gguf` on a compatible runner. The worker can retry a failed run and uses a fresh output directory. The desk checks for active or recent requests before starting. It does not preempt training if requests arrive later. The supplied CUDA worker has no verified support for the RX 6800 XT.
- Import the generated candidate into Ollama under a fresh tag. Run `python3 desk.py evaluate name:tag`. If it passes, `python3 desk.py evaluate name:tag --promote` reruns the exam and explicitly enables that model for this sandbox. A model needs 90% overall and 90% in each intent-language group. Given four examples per group, any miss in a group blocks promotion. Routing checks the installed digest and validates each synthetic prediction independently before returning it. Run `python3 desk.py revoke` to turn student routing off.
- A failed or abandoned worker may leave a running SQLite record if its process is forcibly killed. After verifying the worker has exited, start a fresh ledger to resume the experiment.

To let a paired phone see the trainer run's state, set `NIGHT_RECEIPT` to a receipt file (for example `$(dirname "$NIGHT_DB")/receipt.jsonl`) and point the coordinator's `training_receipt_path` at it. Each `desk.py idle` then rewrites that file with the run's TRAINING_RECEIPT v1 frames: queued when the training file is exported, running while the trainer runs, then completed or failed. Completed means the trainer exited; the candidate still has to pass `evaluate`. The file holds only a run ID, revision, stage and progress, never paths, snapshot hashes or examples. See [the receipt format](../../fleet/experiments/TRAINING_RECEIPT.md).

The fixture families and answer policy are public and small. Use a larger, independently maintained exam before considering fleet traffic. This tool runs separately from the coordinator and has no route to live customer requests or to VictorBots. See [Unsloth's Kaggle setup](https://unsloth.ai/docs/get-started/install/kaggle) and [Ollama's import guide](https://docs.ollama.com/import) for the external tools.
