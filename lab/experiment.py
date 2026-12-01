"""Run the same throttled writes with different retry settings and save every attempt."""
import json
import os
import re
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError, ConnectionError, HTTPClientError

from lab.safe_writer import write_all
from lab.stack import table_name
from lab.target import REGION, check_target, client

THREADS = 8
ITEMS = 100
PARTITION_KEYS = 40  # the drain and every case write to these same partition keys
PAD = "x" * 900  # keys + padding stay under 1 KB, so each put costs 1 WCU
MODES = {
    "legacy (10 attempts)": {"mode": "legacy"},
    "default (1.44.13)": None,
    "standard, 10 attempts": {"mode": "standard", "total_max_attempts": 10},
    "adaptive": {"mode": "adaptive"},
}


def keys(prefix, n):
    return f"p{n % PARTITION_KEYS:02}", f"{prefix}{n:03}"


def low_level_item(prefix, n):
    pk, sk = keys(prefix, n)
    return {"pk": {"S": pk}, "sk": {"S": sk}, "pad": {"S": PAD}}


class Attempts:
    """Counts botocore's before-send events (HTTP send attempts), grouped by SDK invocation ID.

    An attempt that fails before it reaches AWS still counts, so this isn't the number of requests AWS received.
    """

    def __init__(self, ddb, operation):
        self.sent, self.max_headers, self.lock = [], set(), threading.Lock()
        ddb.meta.events.register(f"before-send.dynamodb.{operation}", self._record)

    def _record(self, request, **_):
        inv = request.headers.get("amz-sdk-invocation-id", b"")
        inv = inv.decode() if isinstance(inv, bytes) else inv
        info = request.headers.get("amz-sdk-request", b"")
        limit = re.search(r"max=(\d+)", info.decode() if isinstance(info, bytes) else info)
        with self.lock:
            self.sent.append((inv, time.monotonic()))
            if limit:
                self.max_headers.add(int(limit.group(1)))


def retry_config(ddb, requested, attempts):
    """What this case asked for, and what boto3 used. `resolved` includes the environment and AWS config file.

    boto3 doesn't put its built-in attempt limit in `resolved`. If it sends the limit in a header, it's in
    `max_attempts_sent`. If that's empty, the header didn't include one.
    """
    return {"requested": requested, "resolved": dict(ddb.meta.config.retries or {}),
            "max_attempts_sent": sorted(attempts.max_headers),
            "environment": {k: os.environ[k] for k in ("AWS_RETRY_MODE", "AWS_MAX_ATTEMPTS") if k in os.environ}}


def drain(ddb_plain, table, limit_s=300):
    """Use up spare capacity on the same partition keys the cases use.

    Each round sends one write to each of the 40 keys at once. Done when 5 rounds in a row, one second
    apart, each accept at most 3. (Earlier trials drained other keys, and spare capacity was left.)
    """
    start, quiet, rounds, dropped = time.monotonic(), 0, [], []

    def put(n):
        try:
            ddb_plain.put_item(TableName=table, Item=low_level_item("drain-", n))
            return 1
        except ClientError as e:
            if e.response["Error"]["Code"] != "ProvisionedThroughputExceededException":
                raise
            return 0
        except (ConnectionError, HTTPClientError) as e:
            # It may have been written. Count it as accepted so it can't make the table look drained.
            dropped.append(type(e).__name__)
            return 1

    with ThreadPoolExecutor(PARTITION_KEYS) as pool:
        while quiet < 5:
            if time.monotonic() - start > limit_s:
                return {"drained": False, "accepted_per_round": rounds, "connection_errors": len(dropped)}
            rounds.append(sum(pool.map(put, range(PARTITION_KEYS))))
            quiet = quiet + 1 if rounds[-1] <= 3 else 0
            if quiet:
                time.sleep(1)
    return {"drained": True, "accepted": sum(rounds), "accepted_per_round": rounds,
            "connection_errors": len(dropped), "seconds": round(time.monotonic() - start, 1)}


def stored_keys(ddb, table, prefix):
    found = set()
    for page in ddb.get_paginator("scan").paginate(
            TableName=table, ConsistentRead=True, ProjectionExpression="sk"):
        found |= {i["sk"]["S"] for i in page["Items"] if i["sk"]["S"].startswith(prefix)}
    return found


def put_case(endpoint, table, label, retries, prefix, reader):
    ddb = client("dynamodb", endpoint, retries)
    attempts = Attempts(ddb, "PutItem")
    results = []

    def put(n):
        key, t0 = keys(prefix, n)[1], time.monotonic()
        try:
            r = ddb.put_item(TableName=table, Item=low_level_item(prefix, n))
            code, meta = "ok", r["ResponseMetadata"]
        except ClientError as e:
            code, meta = e.response["Error"]["Code"], e.response["ResponseMetadata"]
        return {"key": key, "result": code, "retries": meta.get("RetryAttempts"),
                "quota_reached": bool(meta.get("RetryQuotaReached")),
                "max_attempts_reached": bool(meta.get("MaxAttemptsReached")),
                "seconds": round(time.monotonic() - t0, 3)}

    t0 = time.monotonic()
    with ThreadPoolExecutor(THREADS) as pool:
        results = list(pool.map(put, range(ITEMS)))
    wall = time.monotonic() - t0
    ok = {r["key"] for r in results if r["result"] == "ok"}
    failed = [r for r in results if r["result"] != "ok"]
    found = stored_keys(reader, table, prefix)
    recovered = None
    if failed:
        left = write_all(client("dynamodb", endpoint, {"mode": "standard", "total_max_attempts": 1}), table,
                         [low_level_item(prefix, int(r["key"][-3:])) for r in failed], deadline_s=300)
        recovered = {"replayed": len(failed), "not_confirmed": len(left),
                     "stored_after": len(stored_keys(reader, table, prefix))}
    return {"case": label, "kind": "put_item", "calls": ITEMS, "ok": len(ok), "failed": len(failed),
            "errors": dict(Counter(r["result"] for r in failed)), "http_send_attempts": len(attempts.sent),
            "retry_config": retry_config(ddb, retries, attempts),
            "retried_or_failed_calls": sum((r["retries"] or 0) > 0 or r["result"] != "ok" for r in results),
            "max_send_attempts_for_one_call": max(Counter(i for i, _ in attempts.sent).values()),
            "quota_reached": sum(r["quota_reached"] for r in results),
            "wall_seconds": round(wall, 1), "slowest_call": max(r["seconds"] for r in results),
            "stored_matches_ok": found == ok, "stored_but_reported_failed": len(found - ok),
            "reported_ok_but_missing": len(ok - found), "recovery": recovered, "results": results}


def batch_case(endpoint, table, label, retries, prefix, reader):
    """boto3's batch_writer. On an error, which items does the app still know about?"""
    cfg = Config(retries=retries) if retries else Config()
    res = boto3.resource("dynamodb", region_name=REGION, endpoint_url=endpoint, config=cfg)
    attempts = Attempts(res.meta.client, "BatchWriteItem")
    wanted = [keys(prefix, n) for n in range(60)]
    error, t0 = None, time.monotonic()
    writer = None
    try:
        with res.Table(table).batch_writer() as writer:
            for pk, sk in wanted:
                writer.put_item(Item={"pk": pk, "sk": sk, "pad": PAD})
    except ClientError as e:
        error = e.response["Error"]["Code"]
    wall = time.monotonic() - t0
    found = stored_keys(reader, table, prefix)
    buffered = {i["PutRequest"]["Item"]["sk"] for i in writer._items_buffer}
    missing = {sk for _, sk in wanted} - found
    return {"case": label, "kind": "batch_writer", "items": len(wanted), "error": error,
            "stored": len(found), "missing": len(missing), "still_in_buffer": len(buffered),
            "missing_and_not_in_buffer": len(missing - buffered), "http_send_attempts": len(attempts.sent),
            "retry_config": retry_config(res.meta.client, retries, attempts),
            "wall_seconds": round(wall, 1)}


def safe_case(endpoint, table, prefix, reader):
    ddb = client("dynamodb", endpoint, {"mode": "standard", "total_max_attempts": 1})
    attempts = Attempts(ddb, "BatchWriteItem")
    items = [low_level_item(prefix, n) for n in range(60)]
    t0 = time.monotonic()
    first_left = write_all(ddb, table, items, deadline_s=20)
    after_deadline = stored_keys(reader, table, prefix)
    unsent = {i["sk"]["S"] for i in first_left}
    all_keys = {i["sk"]["S"] for i in items}
    tracked = (all_keys - after_deadline) <= unsent
    left = write_all(ddb, table, first_left, deadline_s=240)
    return {"case": "safe writer", "kind": "safe_writer", "items": len(items),
            "unconfirmed_at_20s_deadline": len(first_left), "every_missing_item_tracked": tracked,
            "unconfirmed_after_replay": len(left), "stored": len(stored_keys(reader, table, prefix)),
            "http_send_attempts": len(attempts.sent), "wall_seconds": round(time.monotonic() - t0, 1)}


def main(out, rotate):
    endpoint = check_target()
    table = table_name(client("cloudformation", endpoint))
    def drain_now():  # a new client each time, so it has no old idle connections
        return drain(client("dynamodb", endpoint, {"mode": "standard", "total_max_attempts": 1}), table)

    # Checks must not fail because of throttled reads, so this client retries a lot.
    reader = client("dynamodb", endpoint, {"mode": "standard", "total_max_attempts": 15})
    cases = list(MODES.items())
    cases = cases[rotate % len(cases):] + cases[:rotate % len(cases)]  # change the order each run
    work = [("put", l, r) for l, r in cases]
    work += [("batch", l, r) for l, r in cases if l != "adaptive"] + [("safe", "safe writer", None)]
    warm_up = drain_now()  # a new table can accept far more than its 1 WCU at first
    print(json.dumps({"warm_up": warm_up}), flush=True)
    with Path(out).open("x") as f:
        for n, (kind, label, retries) in enumerate(work):
            drained = drain_now()
            if not drained["drained"]:
                raise RuntimeError("burst capacity was not used up, so the results would not be comparable")
            prefix = f"c{n}-"
            if kind == "put":
                row = put_case(endpoint, table, label, retries, prefix, reader)
            elif kind == "batch":
                row = batch_case(endpoint, table, label, retries, prefix, reader)
            else:
                row = safe_case(endpoint, table, prefix, reader)
            row["drain"] = drained
            f.write(json.dumps(row) + "\n")
            f.flush()
            print(json.dumps({k: v for k, v in row.items() if k != "results"}), flush=True)


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
