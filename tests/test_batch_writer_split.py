"""The 35 missing items in the AWS runs: 25 forgotten by batch_writer, 10 never handed to it."""
import pytest
from boto3.dynamodb.table import BatchWriter
from botocore.exceptions import ClientError

from tests.test_offline import THROTTLE, FakeClient


def test_25_saved_25_forgotten_10_never_added():
    fake, added, writer = FakeClient([25, THROTTLE]), [], None
    with pytest.raises(ClientError):
        with BatchWriter("t", fake) as writer:
            for n in range(60):
                added.append(n)  # handed to the writer, even if this call raises
                writer.put_item(Item={"pk": f"k{n}"})
    saved = len(fake.stored)
    assert (saved, len(added) - saved - len(writer._items_buffer), 60 - len(added)) == (25, 25, 10)
