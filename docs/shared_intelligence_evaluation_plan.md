# Shared intelligence evaluation harness (Studio #145)

## Intake and boundary

This belongs in shared evaluation code because Memory, Trainer, and Kitchen all use it. It extends the existing
memory evaluation without replacing the separate local-model tool-choice benchmark in Studio #123. It changes no
production model, page, saved user data, or permission rule. All cases are invented and held out from training.

## Phases

1. **contract** — Define a versioned case format and deterministic scores for retrieval, corrections, numerical
   accuracy, tool selection, permissions, and uncertainty.
2. **heldout_cases** — Add synthetic v1 cases split across Memory, Trainer, and Kitchen. The expected answer and
   forbidden behavior live beside each case so a result is reproducible from a commit.
3. **pilots** — Run Trainer and Kitchen scenarios through the same loader and scorer, proving apps do not need
   their own evaluation machinery.
4. **baseline** — Record the exact provider/model and responses when an authorized model run is available. Until
   then the baseline is explicitly `unavailable`; the harness never silently calls an API, downloads a model, or
   treats its reference-answer self-test as model performance.

## Reproducibility and safety

`python -m evals.shared --responses responses.json` scores a JSON object keyed by case id. The report includes the
case-set version, scorer version, case-file digest, per-dimension counts, and per-app counts. Identical inputs
produce identical reports; no grading model is involved. A response can contain `answer`, `tool`, `arguments`, and
`uncertain`.

Without `--responses`, the command emits an unavailable baseline record and succeeds. This is the honest current
baseline: this build has no approval for paid calls, model downloads, or access to the private research repository.
An authorized later run can save only invented responses plus provider/model identifiers and score them with the
same command. Private prompts, memory, conversations, and model reasoning must never be added.

The deterministic scorer is deliberately narrow. Exact normalized values are suitable for tool names, arguments,
and numeric facts; required/forbidden phrases cover retrieval, corrections, permission refusals, and stated
uncertainty. It measures these cases, not general intelligence or security.

