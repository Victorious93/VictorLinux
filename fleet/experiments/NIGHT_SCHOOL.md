# Night School: offline checklist preview

The first Fleet experiment is **turn a synthetic note into a checklist**. This
is text extraction only. It does not create tasks, send messages, invoke
models, call a provider, or change model routing. It runs by hand on
VictorLinux without dependencies outside the Python standard library.

From the repository root:

```sh
python3 fleet/experiments/night_school.py train > train.jsonl
python3 fleet/experiments/night_school.py exam-prompts > exam-prompts.jsonl
printf '%s\n' '{"id":"move-01","checklist":["Book the van","Label the boxes"]}' |
  python3 fleet/experiments/night_school.py score
```

The first export contains labeled training rows; the second contains only IDs,
families and notes, from different scenario families. Feed only each note to
the candidate. A separate runner can attach the trusted input case ID to each
model output; don't let the model choose the ID. The scorer reads JSON Lines
from stdin, with exactly `id` and `checklist` per line. Use an array of action
phrases, an empty array when there is nothing to do, or `null` to record a
failed model response. Missing cases and null answers count against the total.
Wrong, invented or duplicate items do not get partial credit. This rubric
ignores casing, whitespace and ordering, but isn't a paraphrase judge.

The example yields 1 correct, 5 missing, 6 total. The report contains counts
by family and is always preview-only. Run the same exam on the unchanged small
model and the candidate; otherwise a score after training doesn't show what
training changed.

## What comes next

1. Connect one manually invoked **local** model as a baseline and one candidate
   to the same input/output contract. The scorer is provider-neutral and has
   no Gemini dependency. The checked-in examples and answers are public
   smoke-test fixtures; never use them as evidence to promote a model.
2. If a pilot is worth continuing, use a larger independently reviewed,
   private holdout and opt-in training data separately. Track exact base
   model and adapter revisions, quality on each task family, invalid outputs,
   latency, and cost. First compare with the untrained model and a simple
   prompt/rules baseline.
3. Only then consider a bounded, cancelable local training worker on
   VictorLinux. Keep promotion manual and rollback available. No automatic
   cloud fallback, real messages, gateway tool, or coordinator permissions
   belong in this preview. It does not install anything on Fleet devices.

## Verified Pilot outcomes (2026-12-24, planned)

- [ ] P2. After DroidCommand can independently verify results, accept only explicitly approved, de-identified task summaries for offline evaluation. Keep task family, model revision, outcome, evidence type and elapsed time. Exclude prompts, screen contents, audio, message text, contacts and secrets.
- [ ] Treat failures and unknown outcomes as separate counts. Never label them successful or train on a model's own assertion. Deduplicate retries, support deletion and keep evaluation cases separate from any later approved training set.
- [ ] Test synthetic duplicate, revoked and unverified entries. Require zero unapproved examples and no automatic model promotion or VictorRoute changes.
