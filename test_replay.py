import sqlite3
import unittest
from contextlib import closing

from replay import Business, ORDER, Trace, TraceMismatch, run


class ReplayTests(unittest.TestCase):
    def setUp(self):
        self.trace = Trace()
        self.baseline = run("baseline", "after_commit", self.trace)

    def test_reproduces_duplicate(self):
        self.assertEqual(self.baseline["refund_count"], 2)
        self.assertEqual(run("baseline", "after_commit", Trace(self.trace.events, True)), self.baseline)

    def test_replays_fix_without_model(self):
        def forbidden(_):
            self.fail("replay must never call the model")
        trace = Trace(self.trace.events)
        report = run("fixed", "after_commit", trace, forbidden)
        self.assertEqual(report["refund_count"], 1)
        self.assertEqual(report["refunds"], [(1, "request-001", ORDER, 4900)])
        self.assertEqual(report["first_difference"]["kind"], "tool_result")
        self.assertEqual([e["data"]["refund_id"] for e in trace.events
                          if e["kind"] == "tool_result" and "refund_id" in e["data"]], [1])

    def test_strict_reports_difference(self):
        with self.assertRaisesRegex(TraceMismatch, r"event \d+: tool_result differs"):
            run("fixed", "after_commit", Trace(self.trace.events, True))

    def test_truncated_trace(self):
        with self.assertRaises(TraceMismatch):
            run("fixed", "after_commit", Trace(self.trace.events[:-1]))

    def test_changed_tool_arguments_fail(self):
        events = [dict(event) for event in self.trace.events]
        call = next(event for event in events if event["kind"] == "tool_call")
        call["data"] = {"name": "get_order", "arguments": {"order_id": "D400"}}
        with self.assertRaisesRegex(TraceMismatch, "tool_call differs"):
            run("fixed", "after_commit", Trace(events))

    def test_before_commit(self):
        self.assertEqual(run("fixed", "before_commit", Trace())["refund_count"], 1)

    def test_normal(self):
        self.assertEqual(run("fixed", "none", Trace())["refund_count"], 1)

    def test_business_validation(self):
        with closing(sqlite3.connect(":memory:")) as db:
            business = Business(db, "fixed", "none")
            for args, expected in [
                ({"order_id": "B200"}, "ineligible"),
                ({"order_id": "C300"}, "order_unavailable"),
                ({}, "invalid_arguments"),
            ]:
                with self.subTest(args=args):
                    self.assertEqual(business.call("submit_refund", args), {"error": expected})
            self.assertEqual(db.execute("SELECT COUNT(*) FROM refunds").fetchone(), (0,))

    def test_recovers_original_refund_id(self):
        with closing(sqlite3.connect(":memory:")) as db:
            business = Business(db, "fixed", "none")
            first = business.call("submit_refund", {"order_id": ORDER})
            self.assertEqual(first, business.call("submit_refund", {"order_id": ORDER}))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM refunds").fetchone(), (1,))

    def test_conflicting_order(self):
        with closing(sqlite3.connect(":memory:")) as db:
            business = Business(db, "fixed", "none")
            business.call("submit_refund", {"order_id": ORDER})
            self.assertEqual(business.call("submit_refund", {"order_id": "D400"}),
                             {"error": "operation_conflict"})
            self.assertEqual(db.execute("SELECT order_id FROM refunds").fetchall(), [(ORDER,)])


if __name__ == "__main__":
    unittest.main()
