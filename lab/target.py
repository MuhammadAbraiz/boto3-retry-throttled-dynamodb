"""Make clients, and refuse to run against the wrong target or account."""
import os
import re
from urllib.parse import urlparse

import boto3
from botocore.config import Config

REGION = "us-west-2"
PROJECT = "boto3-retry-throttled-dynamodb"
PREFIX = "retry-lab-"


def stack_name():
    run_id = os.environ.get("RUN_ID", "")
    if not re.fullmatch(r"[0-9a-f]{12}", run_id):
        raise RuntimeError("Set RUN_ID to 12 hex characters")
    return PREFIX + run_id


def check_target():
    """Return the endpoint (emulator) or None (AWS) after checking the account."""
    target = os.environ.get("TARGET")
    endpoint = os.environ.get("AWS_ENDPOINT_URL") or None
    if [k for k in os.environ if k.startswith("AWS_ENDPOINT_URL_")]:
        raise RuntimeError("Per-service endpoints are set")
    if target == "emulator":
        if urlparse(endpoint or "").hostname != "127.0.0.1":
            raise RuntimeError("TARGET=emulator needs AWS_ENDPOINT_URL on 127.0.0.1")
        expected = "000000000000"
    elif target == "aws":
        if endpoint:
            raise RuntimeError("TARGET=aws but AWS_ENDPOINT_URL is set")
        if os.environ.get("CONFIRM_REAL_AWS") != "yes":
            raise RuntimeError("Real AWS costs money. Set CONFIRM_REAL_AWS=yes")
        expected = os.environ.get("EXPECTED_ACCOUNT_ID", "")
        if not re.fullmatch(r"\d{12}", expected) or expected == "0" * 12:
            raise RuntimeError("Set EXPECTED_ACCOUNT_ID")
    else:
        raise RuntimeError("Set TARGET=emulator or TARGET=aws")
    sts = boto3.client("sts", region_name=REGION, endpoint_url=endpoint)
    if sts.get_caller_identity()["Account"] != expected:
        raise RuntimeError("These credentials are for a different account")
    return endpoint


def client(service, endpoint, retries=None):
    cfg = Config(retries=retries, max_pool_connections=50) if retries else Config(max_pool_connections=50)
    return boto3.client(service, region_name=REGION, endpoint_url=endpoint, config=cfg)
