import json
import os
from typing import Any

from aws_durable_execution_sdk_python.context import DurableContext
from aws_durable_execution_sdk_python.execution import durable_execution


@durable_execution
def parent(event: Any, context: DurableContext) -> dict:
    api = "httpMethod" in event
    n = json.loads(event["body"])["n"] if api else event["n"]
    result = {
        "n": n,
        "durable": context.invoke("ChildDurable", {"n": n}, name="child_durable"),
        "plain": context.invoke("ChildPlain", {"n": n}, name="child_plain"),
    }
    return {"statusCode": 200, "body": json.dumps(result)} if api else result


@durable_execution
def child_durable(event: Any, context: DurableContext) -> dict:
    n = event["n"]
    return {"squared": context.step(lambda _: n * n, name="square")}


def child_plain(event, _context):
    return {"plus_one": event["n"] + 1}


def child_plain_raise(event, _context):
    raise ValueError(f"refusing n={event['n']}")


@durable_execution
def caller(event: Any, context: DurableContext) -> Any:
    target = event.get("target") or os.environ["TARGET_ARN"]
    return context.invoke(target, {"n": 4}, name="call")
