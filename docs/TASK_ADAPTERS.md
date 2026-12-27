# Task adapters and signed model packages

Phase 1 of the fleet small-model plan. A **task adapter** is a LoRA adapter trained for
one named job, such as `sms-reply`, `urgency` or `file-category`, on top of one shared
base model. Phones keep one base model loaded and swap small adapters per task.

This builds on the owner-local pipeline in [SMALL_LLM_FINETUNING.md](SMALL_LLM_FINETUNING.md).
It has **not** been run on a GPU, and no adapter has been trained or tested on a phone.

## Shared base model

The shared base model is **Qwen3 0.6B or Qwen3 0.8B**, both Apache-2.0. A phone test
picks one later. Until then the base config keeps the choice open:

```json
{
  "shared_base_model": null,
  "selection": "pending-phone-test",
  "candidates": ["qwen3-0.6b", "qwen3-0.8b"],
  "license": "Apache-2.0"
}
```

Nothing is downloaded. xLAM and Hammer base models are refused because their licenses
are non-commercial. Only `Apache-2.0`, `MIT` and `BSD-3-Clause` packages are accepted.

## Commands

```sh
victor-finetune adapter tasks
victor-finetune adapter config
victor-finetune adapter build --task sms-reply --dataset sms.jsonl --output ./sms-reply \
  --base-model-id qwen3-0.6b --dry-run --sign-key /path/outside/repo/sign.pem
victor-finetune package sign ./sms-reply/package --sign-key /path/outside/repo/sign.pem
victor-finetune package validate ./sms-reply/package --trusted-key /path/outside/repo/sign.pub
```

Debian edition: the same verbs under `victor-ctl finetune`.

If `--base-model-id` is left out, the pipeline uses `shared_base_model` from
`--base-config`. If that is still unset, the build stops and asks for a base model.

### Dry-run

`--dry-run` needs no GPU, no trainer and no downloads. It:

1. validates the dataset with the existing fail-closed secret lint,
2. runs the training preflight and writes TRAINING_RECEIPT v1 frames,
3. writes `<output>/package/` with a small synthetic adapter marked `synthetic: true`,
4. signs the manifest if `--sign-key` is given, and validates the package.

A dry-run without `--base-model` records the base hash as `id-only-dry-run`: a hash of
the base model id, not of weights. Only synthetic packages may use that. Eval scores
passed to a dry-run are not recorded as evaluated.

A real run (no `--dry-run`) needs `--trainer` and `--base-model`, and packages the
adapter file the trainer wrote (`adapter_model.safetensors`, `adapter_model.bin` or
`adapter.gguf`). If the trainer is missing, the run fails closed.

## Package format: `victorious-model-package` v1

```
package/
  manifest.json
  adapter.safetensors      (or adapter.synthetic for a dry-run)
```

| Field | Meaning |
|---|---|
| `format`, `version` | `victorious-model-package`, `1` |
| `task` | lowercase task name, 2 to 48 characters |
| `base_model.id` | base model id, for example `qwen3-0.6b` |
| `base_model.sha256` | SHA-256 of the base model file or folder |
| `base_model.hash_source` | `file`, or `id-only-dry-run` for synthetic packages |
| `adapter.file` | plain file name inside the package |
| `adapter.sha256` | SHA-256 of the adapter file |
| `adapter.kind` | `lora` |
| `license` | license of the base model and adapter |
| `min_ram_mb` | minimum phone RAM the package declares it needs |
| `eval.evaluated`, `eval.scores` | scores from 0 to 1; empty until evaluated |
| `synthetic` | true for dry-run packages |
| `signature` | `null`, or `scheme`, `public_key`, `key_id`, `value` |

## Signature

- Scheme: **Ed25519** public-key signatures, made with the local `openssl` tool.
- The signed bytes are the canonical JSON of the manifest (sorted keys, no spaces)
  with the `signature` block removed.
- The manifest holds only the signer's **public** key and the signature, both base64.
  `key_id` is the first 16 hex characters of the SHA-256 of the public key.
- **No keys are kept in the repository.** The private key is read from a path the owner
  chooses and is never copied into a package. A key placed inside the package folder is refused.
- `package validate` checks the structure, the adapter hash, the license, and the
  signature. With `--trusted-key` it also checks that the signer is that key.
  Unsigned packages are refused unless `--allow-unsigned` is given.

## What has not been tested

- Any GPU or ROCm training of a real adapter
- Loading or hot-swapping an adapter on a phone
- Which base model, Qwen3 0.6B or 0.8B, is better on the phones

Host tests: `tests/test_task_adapter.py`.
