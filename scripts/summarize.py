"""Print one line per case for each run. Usage: summarize.py RUN_FOLDER..."""
import json
import sys
from pathlib import Path

# The saved AWS and emulator runs use the old names for these fields. The values are the same.
OLD_NAMES = {"http_requests": "http_send_attempts", "first_attempt_throttled": "retried_or_failed_calls",
             "max_requests_for_one_call": "max_send_attempts_for_one_call"}

for folder in sys.argv[1:]:
    print(Path(folder).name)
    for line in (Path(folder) / "cases.jsonl").read_text().splitlines():
        d = {OLD_NAMES.get(k, k): v for k, v in json.loads(line).items()}
        if d["kind"] == "put_item":
            print(f"  put    {d['case']:<22} saved {d['ok']:>3}/100  failed {d['failed']:>2}  retried or failed "
                  f"{d['retried_or_failed_calls']:>2}  HTTP send attempts {d['http_send_attempts']:>3}  "
                  f"max per call {d['max_send_attempts_for_one_call']:>2}  {d['wall_seconds']:>5}s  slowest {d['slowest_call']}s")
        elif d["kind"] == "batch_writer":
            print(f"  batch  {d['case']:<22} saved {d['stored']:>2}/60   not saved or in buffer "
                  f"{d['missing_and_not_in_buffer']:>2}  HTTP send attempts {d['http_send_attempts']:>3}  {d['wall_seconds']:>5}s  {d['error'] or 'no error'}")
        else:
            print(f"  safe   {'safe writer':<22} saved {d['stored']:>2}/60   unconfirmed at 20s {d['unconfirmed_at_20s_deadline']}"
                  f"  all tracked {d['every_missing_item_tracked']}  after replay {d['unconfirmed_after_replay']}")
