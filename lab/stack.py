"""Create, delete and check this run's stack. Only touches a stack with this run's tags."""
import os
import sys
from pathlib import Path

from botocore.exceptions import ClientError

from lab.target import PREFIX, PROJECT, check_target, client, stack_name


def up(cfn):
    name = stack_name()
    cfn.create_stack(
        StackName=name,
        TemplateBody=Path("infra/template.yaml").read_text(),
        Tags=[{"Key": "project", "Value": PROJECT}, {"Key": "owner", "Value": os.environ["OWNER_TAG"]},
              {"Key": "run-id", "Value": os.environ["RUN_ID"]}],
        OnFailure="DELETE",
    )
    cfn.get_waiter("stack_create_complete").wait(StackName=name, WaiterConfig={"Delay": 5})
    print("created")


def table_name(cfn):
    out = cfn.describe_stacks(StackName=stack_name())["Stacks"][0]["Outputs"]
    return next(o["OutputValue"] for o in out if o["OutputKey"] == "TableName")


def down(cfn):
    name = stack_name()
    try:
        stack = cfn.describe_stacks(StackName=name)["Stacks"][0]
    except ClientError as e:
        if "does not exist" in e.response["Error"]["Message"]:
            print("already gone")
            return
        raise
    tags = {t["Key"]: t["Value"] for t in stack["Tags"]}
    if tags.get("project") != PROJECT or tags.get("run-id") != os.environ["RUN_ID"]:
        raise RuntimeError("That stack is not from this run; not deleting it")
    cfn.delete_stack(StackName=stack["StackId"])
    cfn.get_waiter("stack_delete_complete").wait(StackName=stack["StackId"], WaiterConfig={"Delay": 5})
    print("deleted")


def leftovers(cfn, ddb):
    """Every lab stack or table, from any run."""
    stacks = [s["StackName"] for page in cfn.get_paginator("list_stacks").paginate()
              for s in page["StackSummaries"]
              if s["StackName"].startswith(PREFIX) and s["StackStatus"] != "DELETE_COMPLETE"]
    tables = [t for page in ddb.get_paginator("list_tables").paginate()
              for t in page["TableNames"] if t.startswith(PREFIX)]
    print("stacks:", stacks or "none")
    print("tables:", tables or "none")
    return 1 if stacks or tables else 0


if __name__ == "__main__":
    endpoint = check_target()
    cfn = client("cloudformation", endpoint)
    if sys.argv[1] == "leftovers":
        sys.exit(leftovers(cfn, client("dynamodb", endpoint)))
    {"up": up, "down": down}[sys.argv[1]](cfn)
