# boto3 retries on a throttled DynamoDB table

I sent 100 `put_item` calls to a deliberately small (1 WCU) table with four boto3 retry settings. I also tested what
`batch_writer` does when a batch fails, and wrote a writer that keeps track of every item. I used boto3 and
botocore 1.44.13. **I overloaded the table on purpose, so the numbers don't predict your failure rate.**

## Offline tests (no AWS)

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -v
```

## Full run

It needs `bash`, `curl`, `ss` and Python 3.12. It creates one CloudFormation stack with one DynamoDB table and no IAM resources.
The number at the end (0-3) sets the order of the settings.

On AWS Emulator 1.0.826, `EMULATOR_ENV` is a file that sets `EMU_HOME`, `EMU_BIN`, `EMU_FILES`, `EMU_PORT`, the Region and the `AWS_*` settings:

```bash
TARGET=emulator EMULATOR_ENV=/path/to/emulator-env.sh OWNER_TAG=you scripts/run.sh my-emulator-run 0
```

On real AWS (**costs money**; use a test account and temporary credentials). It runs in `us-west-2`. Set the account ID
in your shell and don't commit it:

```bash
TARGET=aws CONFIRM_REAL_AWS=yes EXPECTED_ACCOUNT_ID=... OWNER_TAG=you scripts/run.sh my-aws-run 0
python3 scripts/ranges.py results/raw/my-aws-run
```

## Cost and cleanup

The offline tests don't use AWS, and emulator runs don't create anything in a real AWS account. For all nine of my AWS runs together,
I estimated a few cents at most. **That's an estimate. I haven't checked the bill**, so check current prices first.

Each run deletes its own stack, then checks for leftovers. If the run is killed, the cleanup may not happen, so check for `retry-lab-` stacks and
tables yourself, and delete only what's yours. Emulator runs stop the emulator when they finish.

## Results

`results/summary-aws.txt` covers AWS runs 4-9, and `results/summary-emulator.txt` covers emulator runs 3-5.
`results/runs/` has the case totals behind them, plus one result for each `put_item` call.

- **AWS runs 1-3 aren't included.** Spare table capacity was left, so their `put_item` results can't be compared.
- **AWS runs 6 and 7 stopped early.** A connection closed in the setup step before the fourth case, not in a measured case.
  Their finished cases are included. Only that setup step changed before runs 8 and 9.
- In the failed `batch_writer` runs on AWS, 25 items were saved, 25 were forgotten by `batch_writer`, and 10 were never given to it
  because the error stopped the loop. The raw results have totals. An offline test reproduces the split.

The `batch_writer` problem was already reported in [boto3 issue #2088](https://github.com/boto/boto3/issues/2088).
[PR #2089](https://github.com/boto/boto3/pull/2089) proposed a fix but wasn't merged. My runs reproduce it with boto3 1.44.13. The issue is marked closed, but the same code is still on boto3's development branch as of December 1, 2026.
I didn't test `batch_writer` with adaptive mode.

`write_all` is only safe for writes you can repeat. Keep your own copy of the items until it finishes.

## Licence

[MIT](LICENSE), Abraiz Bashir.
