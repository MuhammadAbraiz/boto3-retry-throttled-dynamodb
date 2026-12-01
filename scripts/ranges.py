"""Range of results across runs. Usage: ranges.py RUN_FOLDER..."""
import json
import sys
from collections import defaultdict
from pathlib import Path

# The saved AWS and emulator runs use the old name for this field. The value is the same.
OLD_NAMES = {"http_requests": "http_send_attempts"}

put, batch, safe = defaultdict(list), defaultdict(list), []
for folder in sys.argv[1:]:
    for line in (Path(folder) / "cases.jsonl").read_text().splitlines():
        d = {OLD_NAMES.get(k, k): v for k, v in json.loads(line).items()}
        if d["kind"] == "safe_writer":
            safe.append(d)
        else:
            (put if d["kind"] == "put_item" else batch)[d["case"]].append(d)


def span(rows, key):
    v = sorted(r[key] for r in rows)
    return f"{v[0]}" if v[0] == v[-1] else f"{v[0]}-{v[-1]}"


print(f"{'put_item, 100 writes':<24}{'runs':<6}{'saved':<8}{'HTTP send attempts':<20}{'quota stops':<13}{'slowest call (s)'}")
for case, rows in put.items():
    print(f"{case:<24}{len(rows):<6}{span(rows, 'ok'):<8}{span(rows, 'http_send_attempts'):<20}"
          f"{span(rows, 'quota_reached'):<13}{span(rows, 'slowest_call')}")
print(f"\n{'batch write, 60 items':<24}{'runs':<6}{'saved':<8}{'not saved/buffered':<20}errors")
for case, rows in batch.items():
    print(f"{case:<24}{len(rows):<6}{span(rows, 'stored'):<8}{span(rows, 'missing_and_not_in_buffer'):<20}"
          f"{sum(r['error'] is not None for r in rows)}")
print(f"{'safe writer':<24}{len(safe):<6}{span(safe, 'stored'):<8}{0 if all(r['every_missing_item_tracked'] for r in safe) else 'SOME':<20}0")
