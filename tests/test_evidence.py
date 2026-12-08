"""Dispute evidence through Stripe: the mandate, the order and the check (no network)."""

import contextlib
import io
import os
import tempfile
import unittest
from unittest import mock

from agent_buyer_protection.__main__ import main
from agent_buyer_protection.evidence import send
from agent_buyer_protection.refunds import RefundError

KEY = {"REFUNDS_STRIPE_KEY": "sk_test_abc"}


class FakeStripe:
    def __init__(self):
        self.calls = []

    def __call__(self, url, key, form, idem, what="the refund"):
        self.calls.append((url, dict(form), idem, what))
        status = "under_review" if form.get("submit") == "true" else "needs_response"
        return {"object": "dispute", "id": url.rsplit("/", 1)[1], "status": status}


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = os.path.join(self.tmp.name, "p.json")
        self.net = mock.patch("urllib.request.urlopen", side_effect=AssertionError("no network"))
        self.net.start()
        self.cli(
            "mandate-add",
            "M1",
            "--description",
            "running shoes, size 10",
            "--keywords",
            "running",
            "--attr",
            "size=10",
            "--max-unit-price",
            "120",
        )
        self.cli(
            "order-check",
            "M1",
            "--order-id",
            "A1",
            "--merchant",
            "shoes.example",
            "--title",
            "Trail running shoe",
            "--unit-price",
            "99",
            "--attr",
            "size=10",
        )
        self.cli(
            "order-check",
            "M1",
            "--order-id",
            "B2",
            "--merchant",
            "shoes.example",
            "--title",
            "Trail running shoe",
            "--unit-price",
            "150",
            "--attr",
            "size=10",
        )

    def tearDown(self):
        self.net.stop()
        self.tmp.cleanup()

    def cli(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main([*argv, "--store", self.store])
        return code, out.getvalue()

    def test_preview_has_mandate_order_and_check_time(self):
        code, out = self.cli("dispute-evidence", "A1", "--preview", "--tracking", "1Z9", "--carrier", "UPS")
        self.assertEqual(code, 0, out)
        self.assertIn('mandate M1): "running shoes, size 10"', out)
        self.assertIn("at most $120.00 each", out)
        self.assertRegex(out, r"Before payment, at \d{4}-\d\d-\d\dT")
        self.assertIn("evidence[shipping_carrier]: UPS", out)

    def test_draft_then_submit(self):
        fake = FakeStripe()
        with mock.patch.dict(os.environ, KEY), mock.patch("agent_buyer_protection.evidence._post", fake):
            _, out = self.cli("dispute-evidence", "A1", "--dispute", "dp_1A2B3C4D")
            self.assertIn("saved as a draft", out)
            _, out = self.cli("dispute-evidence", "A1", "--dispute", "dp_1A2B3C4D", "--submit")
            self.assertIn("submitted for a decision (dispute status under_review)", out)
        (url, form, idem, what), (_, form2, idem2, _) = fake.calls
        self.assertEqual(url, "https://api.stripe.com/v1/disputes/dp_1A2B3C4D")
        self.assertEqual((form["submit"], form2["submit"]), ("false", "true"))
        self.assertNotEqual(idem, idem2)
        self.assertEqual(what, "the dispute evidence")
        self.assertIn("Trail running shoe", form["evidence[uncategorized_text]"])

    def test_refusals_before_any_call(self):
        fake = FakeStripe()
        with mock.patch.dict(os.environ, KEY), mock.patch("agent_buyer_protection.evidence._post", fake):
            self.assertIn("broke its mandate (unit_price)", self.cli("dispute-evidence", "B2", "--preview")[1])
            self.assertIn("no checked order", self.cli("dispute-evidence", "Z9", "--preview")[1])
            self.assertIn("together", self.cli("dispute-evidence", "A1", "--preview", "--tracking", "1Z")[1])
            self.assertIn("--dispute dp_", self.cli("dispute-evidence", "A1")[1])
            self.assertIn("dispute id", self.cli("dispute-evidence", "A1", "--dispute", "ch_123456")[1])
        self.assertEqual(fake.calls, [])
        with self.assertRaisesRegex(RefundError, "REFUNDS_STRIPE_KEY"):
            send("dp_1A2B3C4D", {}, False, key="")


if __name__ == "__main__":
    unittest.main()
