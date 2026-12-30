# Training Center receipt fixture (v1)

This is a local, read-only contract fixture for the DroidCommand Training
Center. It is not a running trainer, HTTP endpoint, phone integration or
permission grant. Nothing reads messages or starts a job.

```sh
python3 fleet/experiments/training_receipt.py queued
python3 fleet/experiments/training_receipt.py running
python3 fleet/experiments/training_receipt.py completed
```

Sample running receipt:

```json
{"progress":{"done":2,"total":5},"revision":2,"run_id":"synthetic-receipt1","stage":"running","synthetic":true,"version":1}
```

The only fields are version, synthetic marker, run ID, monotonically increasing
revision, stage and progress. Progress can be null when not measured. The
receiver may see a later revision directly after reconnect, but must reject a
different run, an older revision, an altered duplicate, a terminal-state
rewrite, or regressing progress. Terminal states mean that this fixture job
ended; no state means the candidate was evaluated, promoted or selected.
Unknown fields fail closed. There are no example texts, model prompts, filesystem
paths, artifact URLs, tokens or device credentials.

Disconnect and stale are **receiver** states, not remote job stages. The future
client should show “Connection lost” and a labeled last-known receipt, then
refresh only on the same authorized pairing. A repeated revision does not
erase progress. Switching or revoking that pairing clears the receipt and
does not silently fetch from another PC. This fixture does not implement a
pairing, freshness clock, authorization, or persistence; Android and transport
verification are separate.

## Coordinator status (read-only)

The coordinator can serve the newest receipt to paired devices. Set `"training_receipt_path"` in the coordinator's `config.json` to one receipt log, such as a `victor-finetune` run's `receipt.jsonl` or the file Night School writes with `NIGHT_RECEIPT`. The coordinator's user must be able to read it; links and files over 256 KiB are refused. Then `GET /v1/training/receipt` with a paired device credential returns:

```json
{"version":1,"configured":true,"receipt":{"progress":null,"revision":2,"run_id":"synthetic-1f2e3d4c5b6a7980","stage":"running","synthetic":true,"version":1},"read_ms":1767052800000,"updated_ms":1767052790000}
```

`receipt` is the last accepted frame of the newest run in the log. Any line that does not decode, or a sequence that regresses, makes `receipt` null with `"reason":"invalid"`. Other reasons: `no_receipt_yet`, `unreadable`, `too_large`. With no path set, `configured` is false. The route reads only; it never starts, cancels or selects a run, and the reply carries no path, text, model name or credential. The validator in `fleet/victorfleet/training_receipt.py` is a byte-identical copy of the one here.

## Shared receiver checks

[`training_receipt_vectors.json`](training_receipt_vectors.json) contains synthetic wire strings for Linux and Android contract tests. Feed `payload` and, when present, `previous` to the decoder as UTF-8. `invalid` means decoding must fail; `rejected` means the decoded frame must not replace the last accepted status for `expected_run_id`; `accepted` means it may be displayed. Keep the embedded strings intact so duplicate-key cases actually reach the decoder. These vectors do not authorize or exercise transport, model training, or promotion.
