import argparse
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.request import Request, urlopen

ORDER = "A100"
USER = "demo-user"
OPERATION = "request-001"

TOOLS = [
    {"type": "function", "function": {
        "name": name, "description": description, "strict": True,
        "parameters": {"type": "object", "properties": {"order_id": {"type": "string"}},
                       "required": ["order_id"], "additionalProperties": False}
    }}
    for name, description in [
        ("get_order", "Look up an order and its refundable amount."),
        ("submit_refund", "Submit a mock refund for an eligible order."),
    ]
]


class TraceMismatch(ValueError):
    pass


class Trace:
    def __init__(self, expected=None, strict=False):
        self.expected = expected
        self.strict = strict
        self.events = []
        self.first_difference = None

    def add(self, kind, data):
        index = len(self.events)
        event = {"seq": index, "kind": kind, "data": data}
        if self.expected is not None:
            previous = self.peek(kind)
            if previous != event:
                if self.first_difference is None:
                    self.first_difference = {"seq": index, "kind": kind}
                if self.strict or kind in {"config", "tool_call"}:
                    raise TraceMismatch(f"event {index}: {kind} differs")
        self.events.append(event)

    def peek(self, kind):
        index = len(self.events)
        if index >= len(self.expected) or self.expected[index]["kind"] != kind:
            raise TraceMismatch(f"event {index}: expected {kind}")
        return self.expected[index]

    def finish(self):
        if self.expected is not None and len(self.events) != len(self.expected):
            raise TraceMismatch(f"event {len(self.events)}: unconsumed trace events")


class Business:
    def __init__(self, db, implementation, fault):
        self.db = db
        self.implementation = implementation
        self.fault = fault
        self.injected = False
        unique = "UNIQUE" if implementation == "fixed" else ""
        db.executescript(f"""
            CREATE TABLE orders(id TEXT PRIMARY KEY, owner TEXT, amount INTEGER, eligible INTEGER);
            CREATE TABLE refunds(id INTEGER PRIMARY KEY, operation TEXT {unique},
                                 order_id TEXT, amount INTEGER);
        """)
        with db:
            db.executemany("INSERT INTO orders VALUES (?, ?, ?, ?)", [
                (ORDER, USER, 4900, 1), ("B200", USER, 3000, 0),
                ("C300", "another-user", 2000, 1), ("D400", USER, 1800, 1),
            ])

    def call(self, name, arguments):
        if name not in {"get_order", "submit_refund"}:
            return {"error": "unknown_tool"}
        if set(arguments) != {"order_id"} or not isinstance(arguments["order_id"], str):
            return {"error": "invalid_arguments"}
        order_id = arguments["order_id"]
        row = self.db.execute(
            "SELECT amount, eligible FROM orders WHERE id = ? AND owner = ?",
            (order_id, USER),
        ).fetchone()
        if row is None:
            return {"error": "order_unavailable"}
        amount, eligible = row
        if name == "get_order":
            return {"amount_cents": amount, "eligible": bool(eligible)}
        if not eligible:
            return {"error": "ineligible"}
        if self.fault == "before_commit" and not self.injected:
            self.injected = True
            return {"error": "timeout"}
        with self.db:
            if self.implementation == "fixed":
                self.db.execute(
                    "INSERT INTO refunds(operation, order_id, amount) VALUES (?, ?, ?) "
                    "ON CONFLICT(operation) DO NOTHING", (OPERATION, order_id, amount),
                )
                refund_id, previous_order, previous_amount = self.db.execute(
                    "SELECT id, order_id, amount FROM refunds WHERE operation = ?", (OPERATION,),
                ).fetchone()
                if (previous_order, previous_amount) != (order_id, amount):
                    return {"error": "operation_conflict"}
            else:
                refund_id = self.db.execute(
                    "INSERT INTO refunds(operation, order_id, amount) VALUES (?, ?, ?)",
                    (OPERATION, order_id, amount),
                ).lastrowid
        if self.fault == "after_commit" and not self.injected:
            self.injected = True
            return {"error": "timeout"}
        return {"refund_id": refund_id, "amount_cents": amount}


def scripted_model(messages):
    results = [message for message in messages if message["role"] == "tool"]
    if not results:
        name = "get_order"
    else:
        last = json.loads(results[-1]["content"])
        if last.get("eligible") or last.get("error") == "timeout":
            name = "submit_refund"
        else:
            return {"role": "assistant", "content": "模拟流程结束。"}
    return {"role": "assistant", "content": None, "tool_calls": [{
        "id": f"call-{len(results)}", "type": "function",
        "function": {"name": name, "arguments": json.dumps({"order_id": ORDER})},
    }]}


def live_model(messages):
    endpoint = os.environ["AGENT_API_BASE"].rstrip("/") + "/chat/completions"
    body = {"model": os.environ["AGENT_MODEL"], "messages": messages,
            "tools": TOOLS, "parallel_tool_calls": False}
    request = Request(endpoint, data=json.dumps(body).encode(), headers={
        "Authorization": "Bearer " + os.environ["AGENT_API_KEY"],
        "Content-Type": "application/json",
    })
    with urlopen(request, timeout=45) as response:
        message = json.load(response)["choices"][0]["message"]
    result = {"role": "assistant", "content": message.get("content")}
    if message.get("tool_calls"):
        result["tool_calls"] = message["tool_calls"]
    return result


def run(implementation, fault, trace, model=scripted_model):
    trace.add("config", {"schema_version": 1, "fixture": "orders-v1", "fault": fault})
    messages = [
        {"role": "system", "content": "Handle mock refunds. Look up eligibility first. "
         "If the refund response times out, retry the same operation once. "
         "Report the tool outcome accurately."},
        {"role": "user", "content": f"请帮我查询订单 {ORDER} 并在符合条件时退款。"},
    ]
    with tempfile.TemporaryDirectory() as directory:
        with closing(sqlite3.connect(Path(directory) / "demo.sqlite")) as db:
            business = Business(db, implementation, fault)
            for _ in range(8):
                trace.add("model_request", {"messages": list(messages)})
                reply = (trace.peek("model_response")["data"] if trace.expected is not None
                         else model(messages))
                trace.add("model_response", reply)
                messages.append(reply)
                calls = reply.get("tool_calls") or []
                if not calls:
                    break
                if len(calls) != 1:
                    raise ValueError("demo supports one tool call per turn")
                call = calls[0]
                function = call["function"]
                arguments = json.loads(function["arguments"])
                if not isinstance(arguments, dict):
                    raise ValueError("tool arguments must be an object")
                trace.add("tool_call", {"name": function["name"], "arguments": arguments})
                result = business.call(function["name"], arguments)
                trace.add("tool_result", result)
                messages.append({"role": "tool", "tool_call_id": call["id"],
                                 "content": json.dumps(result, sort_keys=True)})
            else:
                raise ValueError("agent exceeded its turn limit")
            rows = db.execute("SELECT id, operation, order_id, amount FROM refunds ORDER BY id").fetchall()
    trace.finish()
    return {"refund_count": len(rows), "refunds": rows,
            "first_difference": trace.first_difference}


def main():
    parser = argparse.ArgumentParser()
    subcommands = parser.add_subparsers(dest="command", required=True)
    record = subcommands.add_parser("record")
    record.add_argument("--fault", choices=["none", "before_commit", "after_commit"],
                        default="after_commit")
    record.add_argument("--live", action="store_true")
    replay = subcommands.add_parser("replay")
    replay.add_argument("--strict", action="store_true")
    for command in (record, replay):
        command.add_argument("--trace", type=Path, required=True)
        command.add_argument("--implementation", choices=["baseline", "fixed"], required=True)
    args = parser.parse_args()
    try:
        if args.command == "record":
            trace = Trace()
            report = run(args.implementation, args.fault, trace,
                         live_model if args.live else scripted_model)
            with args.trace.open("x", encoding="utf-8") as stream:
                for event in trace.events:
                    stream.write(json.dumps(event, ensure_ascii=False) + "\n")
        else:
            events = [json.loads(line) for line in args.trace.read_text(encoding="utf-8").splitlines()]
            if not events or events[0].get("kind") != "config":
                raise TraceMismatch("event 0: missing configuration")
            if any(event.get("seq") != index for index, event in enumerate(events)):
                raise TraceMismatch("trace sequence is invalid")
            fault = events[0]["data"]["fault"]
            if fault not in {"none", "before_commit", "after_commit"}:
                raise TraceMismatch("unknown fault configuration")
            report = run(args.implementation, fault, Trace(events, args.strict))
        print(json.dumps(report, ensure_ascii=False))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"error: {error}\n")


if __name__ == "__main__":
    main()
