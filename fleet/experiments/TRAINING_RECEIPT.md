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

## Shared receiver checks

[`training_receipt_vectors.json`](training_receipt_vectors.json) contains synthetic wire strings for Linux and Android contract tests. Feed `payload` and, when present, `previous` to the decoder as UTF-8. `invalid` means decoding must fail; `rejected` means the decoded frame must not replace the last accepted status for `expected_run_id`; `accepted` means it may be displayed. Keep the embedded strings intact so duplicate-key cases actually reach the decoder. These vectors do not authorize or exercise transport, model training, or promotion.
