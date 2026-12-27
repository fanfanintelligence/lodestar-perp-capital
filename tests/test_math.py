"""Unit checks for the pieces of the entry that must never drift:
bind nonce determinism, sandbox file handoff, and bot math rails.

Run:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))


def load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, REPO / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bind_prediction = load_module("bind_prediction", "bind_prediction.py")


class BindNonce(unittest.TestCase):
    def test_shape_is_mf1_plus_40_base32_chars(self):
        nonce = bind_prediction.nonce_for(
            "predicted-perps-week-01",
            "01a22fc8-f249-774f-91ae-a8a13c7151df",
            "agt_rrzh2or6mzupe2durfd6uexgzm",
        )
        self.assertEqual(len(nonce), 44)
        self.assertTrue(nonce.startswith("mf1:"))
        body = nonce[4:]
        self.assertEqual(len(body), 40)
        self.assertRegex(body, r"^[a-z2-7]{40}$")

    def test_is_a_pure_function_of_the_preimage(self):
        args = ("slug-a", "acct-1", "agt_1")
        first = bind_prediction.nonce_for(*args)
        second = bind_prediction.nonce_for(*args)
        self.assertEqual(first, second)
        self.assertNotEqual(first, bind_prediction.nonce_for("slug-b", *args[1:]))

    def test_bind_order_is_far_below_touch_gtc_spot(self):
        order = bind_prediction.bind_resting_order("mf1:" + "a2" * 20)
        self.assertEqual(order["symbol"], "BTC-USD")
        self.assertEqual(order["time_in_force"], "gtc")
        self.assertEqual(order["side"], "buy")
        self.assertEqual(order["limit_price"], "1")
        self.assertEqual(order["client_order_id"], "mf1:" + "a2" * 20)


class SandboxEntrypoint(unittest.TestCase):
    def test_copies_bytes_with_rw_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox, outbox = Path(tmp) / "in", Path(tmp) / "out"
            inbox.mkdir()
            payload = {"handle": "x", "order": {}, "receipt": {}}
            (inbox / "PREDICTED.json").write_text(json.dumps(payload))
            os.environ["MAKEFUN_BOT_DIR"] = str(inbox)
            os.environ["MAKEFUN_OUTPUT_DIR"] = str(outbox)
            main_mod = load_module("main_under_test", "main.py")
            self.assertEqual(main_mod.handoff_predicted_file(), 0)
            copied = json.loads((outbox / "PREDICTED.json").read_text())
            self.assertEqual(copied, payload)
            mode = (outbox / "PREDICTED.json").stat().st_mode & 0o777
            self.assertEqual(mode, 0o644)
            os.environ.pop("MAKEFUN_BOT_DIR")
            os.environ.pop("MAKEFUN_OUTPUT_DIR")


class BotRails(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["PERPS_STATE_DIR"] = self.tmp.name
        # fresh import so Book() picks up the scratch state dir
        for mod in list(sys.modules):
            if mod.startswith("perps_bot"):
                del sys.modules[mod]
        self.bot = load_module("perps_bot", "perps_bot.py")

    def tearDown(self):
        os.environ.pop("PERPS_STATE_DIR")
        self.tmp.cleanup()

    def test_price_formatting_respects_increments(self):
        # 5-significant-figure pricing, confirmed live: BTC steps of 1 near 49k
        self.assertEqual(self.bot.fmt_price("BTC", 49405.537), "49406")
        self.assertEqual(self.bot.fmt_price("BTC", 49405.4, ref=49405.5), "49405")
        self.assertEqual(self.bot.fmt_price("ETH", 1580.2539, ref=1580.3), "1580.3")
        self.assertEqual(self.bot.fmt_price("SOL", 59.96845, ref=59.9685), "59.968")

    def test_qty_formatting_and_sizing_floor(self):
        self.assertEqual(self.bot.fmt_qty("BTC", 0.0002021), "0.00020")
        sized = (100000 * self.bot.SIZING_FRACTION) / 49405.5
        self.assertLessEqual(float(self.bot.fmt_qty("BTC", sized)), 0.021)

    def test_accepted_orders_are_still_resting(self):
        # predicted.gg reports a live resting order as "accepted", not "open";
        # and the open-orders list keys ids as "id" — both caused duplicate
        # quoting in the first live run if mishandled.
        calls = []
        self.bot.order_status = lambda oid: {"status": "accepted",
                                             "symbol": "BTC-PERP"}
        leg = {"stage": "waiting_buy", "order_id": "ord_x", "placed_at": 0,
               "qty": 0.01, "entry": 0.0}
        out = self.bot.refresh_fill(leg)
        self.assertEqual(out["order_id"], "ord_x")  # still tracked, not vanished

        tracked = {"ord_keep"}
        self.bot.BOOK.data["legs"] = {"BTC": {"stage": "waiting_buy",
                                              "order_id": "ord_keep"}}
        cancelled = []
        self.bot.cancel_order = lambda oid: cancelled.append(oid)
        items = [{"id": "ord_keep", "client_order_id": "mf1.abcd1234.1"},
                 {"id": "ord_orphan", "client_order_id": "mf1.abcd1234.9",
                  "symbol": "ETH-PERP"},
                 {"id": "ord_bind", "client_order_id": "mf1:" + "a2" * 20}]
        self.bot.purge_orphans(items)
        self.assertEqual(cancelled, ["ord_orphan"])

    def test_deadline_is_after_all_other_constants(self):
        import datetime as dt
        deadline = dt.datetime.strptime(
            self.bot.DEADLINE_ISO, "%Y-%m-%dT%H:%M:%SZ")
        self.assertGreater(deadline, dt.datetime(2027, 1, 2, 23, 47))

    def test_kill_switch_math(self):
        book = self.bot.BOOK
        book.data["day"] = "2099-01-01"
        book.data["day_start_equity"] = 100000.0
        halted, _ = self.bot.check_kill_switch(98000.0, today="2099-01-01")
        self.assertTrue(halted)
        halted, _ = self.bot.check_kill_switch(99000.0, today="2099-01-01")
        self.assertFalse(halted)


if __name__ == "__main__":
    unittest.main()
