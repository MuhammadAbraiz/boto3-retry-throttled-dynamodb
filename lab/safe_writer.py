"""Batch writes that never lose track of an item.

An item leaves `pending` only after DynamoDB accepts it. Whatever is left when the
deadline passes is returned, so the caller can save it and replay it later.
Only use this with writes that are safe to repeat: a timed-out call may have worked.

It only does puts to one table, and takes items in the low-level format ({"pk": {"S": "a"}}). The items must have
different keys, because BatchWriteItem rejects duplicates in one request. The deadline only stops new requests from
starting: one that's already running can finish later. BatchWriteItem can't put a condition on each item. If other
code may update the same items, use conditional single-item writes or a transaction instead.
"""
import random
import time

from botocore.exceptions import ClientError, ConnectionError, HTTPClientError

BATCH = 25
RETRYABLE = {
    "ProvisionedThroughputExceededException", "ThrottlingException",
    "RequestLimitExceeded", "InternalServerError",
}


def write_all(client, table, items, deadline_s, base=0.2, cap=5.0,
              sleep=time.sleep, clock=time.monotonic, rand=random.random):
    """Write low-level DynamoDB items. Return the ones that were not confirmed."""
    pending = list(items)
    end = clock() + deadline_s
    failures = 0
    while pending and clock() < end:
        batch, rest = pending[:BATCH], pending[BATCH:]
        left = batch
        try:
            resp = client.batch_write_item(
                RequestItems={table: [{"PutRequest": {"Item": i}} for i in batch]})
            left = [r["PutRequest"]["Item"]
                    for r in resp.get("UnprocessedItems", {}).get(table, [])]
        except ClientError as e:
            if e.response["Error"]["Code"] not in RETRYABLE:
                raise
        except (ConnectionError, HTTPClientError):
            pass  # may or may not have worked; the same keys are sent again
        progressed = len(left) < len(batch)
        pending = left + rest
        failures = 0 if progressed and not left else failures + 1
        if left:
            delay = rand() * min(cap, base * 2 ** (failures - 1))
            sleep(min(delay, max(0.0, end - clock())))
    return pending
