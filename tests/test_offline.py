"""No network. Checks SDK settings, batch_writer behaviour and the safe writer."""
import boto3
import pytest
from botocore.config import Config
from botocore.exceptions import ClientError

from lab import target
from lab.safe_writer import write_all

THROTTLE = ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}}, "BatchWriteItem")


def item(n):
    return {"pk": {"S": f"k{n}"}}


class FakeClient:
    """Each step is an exception, or how many items to accept."""

    def __init__(self, steps):
        self.steps, self.stored = list(steps), []

    def batch_write_item(self, RequestItems):
        (table, reqs), = RequestItems.items()
        step = self.steps.pop(0) if self.steps else len(reqs)
        if isinstance(step, Exception):
            raise step
        self.stored += [r["PutRequest"]["Item"] for r in reqs[:step]]
        rest = reqs[step:]
        return {"UnprocessedItems": {table: rest} if rest else {}}


def fake_time():
    now = [0.0]
    return (lambda s: now.__setitem__(0, now[0] + s)), (lambda: now[0])


def real_client(**cfg):
    return boto3.client("dynamodb", region_name="us-west-2", aws_access_key_id="x",
                        aws_secret_access_key="x", config=Config(**cfg))


def test_default_mode_is_standard(monkeypatch):
    for k in ("AWS_RETRY_MODE", "AWS_MAX_ATTEMPTS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", "/dev/null")
    assert real_client().meta.config.retries["mode"] == "standard"


@pytest.mark.parametrize("mode,expected", [("legacy", 10), ("standard", 4)])
def test_attempts_on_constant_throttling(monkeypatch, mode, expected):
    """Count sends when every reply is a throttle, with sleeping turned off."""
    from botocore.awsrequest import AWSResponse
    monkeypatch.delenv("AWS_MAX_ATTEMPTS", raising=False)
    monkeypatch.setenv("AWS_CONFIG_FILE", "/dev/null")
    monkeypatch.setattr("time.sleep", lambda s: None)
    c = real_client(retries={"mode": mode})
    sent = []

    class Raw:
        def stream(self, *a, **k):
            yield b'{"__type":"com.amazonaws.dynamodb.v20120810#ProvisionedThroughputExceededException","message":"x"}'

    def reply(request, **_):
        sent.append(1)
        return AWSResponse(request.url, 400, {}, Raw())

    c.meta.events.register("before-send.dynamodb.PutItem", reply)
    with pytest.raises(ClientError):
        c.put_item(TableName="t", Item=item(1))
    assert len(sent) == expected


def test_batch_writer_forgets_the_batch_that_failed():
    from boto3.dynamodb.table import BatchWriter
    w = BatchWriter("t", FakeClient([THROTTLE]), flush_amount=2)
    w.put_item(Item={"pk": "a"})
    with pytest.raises(ClientError):
        w.put_item(Item={"pk": "b"})
    assert w._items_buffer == []  # both items are gone from the writer


def test_safe_writer_keeps_items_after_errors_and_partial_batches():
    sleep, clock = fake_time()
    c = FakeClient([THROTTLE, 3, 0, THROTTLE])
    assert write_all(c, "t", [item(n) for n in range(60)], 1000, sleep=sleep, clock=clock) == []
    assert sorted(i["pk"]["S"] for i in c.stored) == sorted(f"k{n}" for n in range(60))


def test_safe_writer_returns_everything_at_the_deadline():
    sleep, clock = fake_time()
    c = FakeClient([THROTTLE] * 1000)
    items = [item(n) for n in range(30)]
    left = write_all(c, "t", items, 5, sleep=sleep, clock=clock)
    assert left == items and c.stored == []


def test_safe_writer_raises_other_errors():
    bad = ClientError({"Error": {"Code": "ValidationException", "Message": "x"}}, "BatchWriteItem")
    with pytest.raises(ClientError):
        write_all(FakeClient([bad]), "t", [item(1)], 5)


@pytest.mark.parametrize("env", [
    {}, {"TARGET": "emulator", "AWS_ENDPOINT_URL": "https://example.com"},
    {"TARGET": "aws"}, {"TARGET": "aws", "CONFIRM_REAL_AWS": "yes"},
    {"TARGET": "aws", "CONFIRM_REAL_AWS": "yes", "EXPECTED_ACCOUNT_ID": "1" * 12,
     "AWS_ENDPOINT_URL": "https://127.0.0.1:1"},
])
def test_wrong_targets_are_refused(monkeypatch, env):
    for k in ("TARGET", "AWS_ENDPOINT_URL", "CONFIRM_REAL_AWS", "EXPECTED_ACCOUNT_ID"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    with pytest.raises(RuntimeError):
        target.check_target()


class DrainClient:
    """Plays back one result per write: "ok", "throttled" or "dropped"."""

    def __init__(self, rounds):
        import itertools
        self.results = itertools.chain.from_iterable(rounds)

    def put_item(self, **_):
        from botocore.exceptions import ConnectionClosedError
        result = next(self.results)
        if result == "throttled":
            raise THROTTLE
        if result == "dropped":
            raise ConnectionClosedError(endpoint_url="https://example.invalid")


def test_drain_survives_dropped_connections_and_does_not_count_them_as_quiet(monkeypatch):
    from lab import experiment
    monkeypatch.setattr(experiment.time, "sleep", lambda s: None)
    quiet = ["throttled"] * 40
    rounds = [["dropped"] * 4 + ["throttled"] * 36] + [quiet] * 5
    got = experiment.drain(DrainClient(rounds), "t")
    assert got["drained"] and got["connection_errors"] == 4
    assert got["accepted_per_round"] == [4, 0, 0, 0, 0, 0]  # the first round wasn't quiet


def test_drain_still_raises_other_errors():
    from lab import experiment
    bad = ClientError({"Error": {"Code": "AccessDeniedException", "Message": "x"}}, "PutItem")

    class Denied:
        def put_item(self, **_):
            raise bad

    with pytest.raises(ClientError):
        experiment.drain(Denied(), "t")
