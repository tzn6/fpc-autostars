"""Fragment diagnostics must be useful without exposing credentials.

All network and TON operations in these tests use the existing payment fakes.
"""
import json
import types
import unittest
from unittest import mock

import test_payments as payment

p = payment.p
order = payment.order


class StubRequestException(Exception):
    pass


class StubTimeout(StubRequestException):
    pass


class StubConnectionError(StubRequestException):
    pass


class FragmentDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        # Reuse the payment fixture, but keep these regressions independently
        # discoverable instead of inheriting and running its entire test suite.
        self.fixture = payment.PaymentTests(methodName="runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.s = self.fixture.s
        self.s.config["refund_on_error"] = False
        # The existing tests use a bare requests module stub when the library is
        # absent. Model the real top-level exception aliases in that case only.
        for name, value in (
            ("RequestException", StubRequestException),
            ("Timeout", StubTimeout),
            ("ConnectionError", StubConnectionError),
        ):
            if not hasattr(p.requests, name):
                patcher = mock.patch.object(p.requests, name, value, create=True)
                patcher.start()
                self.addCleanup(patcher.stop)

    def fail_three_times(self, method, error):
        self.s.storage.upsert(order())
        with mock.patch.object(self.s.fragment, method, side_effect=error):
            self.fixture.run_cycles(3)
        self.assertEqual(self.s.storage.get("O1")["retries_left"], 0)
        self.assertEqual(self.s.tonapi.broadcasts, [])
        self.assertTrue(self.s.cardinal.notifications)
        return self.s.cardinal.notifications[-1][1]

    def test_missing_request_id_shows_failure_stage_after_retries(self):
        text = self.fail_three_times(
            "init_buy_stars_request",
            p.FragmentError("initBuyStarsRequest", "no req_id"),
        )
        self.assertIn("initBuyStarsRequest", text)
        self.assertIn("req_id", text)
        saved = self.s.storage.get("O1")
        self.assertEqual(saved["error"], p.ERR_UNABLE_TO_FETCH_LINK)
        self.assertIn("initBuyStarsRequest", saved["fragment_diagnostic"])

    def test_missing_transaction_identifies_link_stage(self):
        text = self.fail_three_times(
            "get_buy_stars_link",
            p.FragmentError("getBuyStarsLink", "no transaction in response"),
        )
        self.assertIn("getBuyStarsLink", text)
        self.assertNotIn("initBuyStarsRequest", text)

    def test_unknown_server_error_does_not_expose_response_or_markup(self):
        secret = "SECRET_TOKEN_DONT_PRINT"
        malicious = f"<b>{secret}</b> https://fragment.com/api?hash={secret}"
        with self.assertLogs(p.logger, level="ERROR") as captured:
            text = self.fail_three_times(
                "init_buy_stars_request",
                p.FragmentError("initBuyStarsRequest", malicious),
            )
        persisted = json.dumps(self.s.storage.get("O1"), ensure_ascii=False)
        output = "\n".join(captured.output) + text + persisted
        self.assertNotIn(secret, output)
        self.assertNotIn("<b>SECRET", text)
        self.assertIn("initBuyStarsRequest", text)

    def test_timeout_does_not_expose_url_in_logs_notification_or_storage(self):
        secret = "SECRET_FRAGMENT_HASH"
        # Network implementations can embed the full request URL in exceptions.
        error = TimeoutError(f"timeout https://fragment.com/api?hash={secret}")
        with self.assertLogs(p.logger, level="ERROR") as captured:
            text = self.fail_three_times("init_buy_stars_request", error)
        persisted = json.dumps(self.s.storage.get("O1"), ensure_ascii=False)
        output = "\n".join(captured.output) + text + persisted
        self.assertNotIn(secret, output)
        self.assertNotIn("https://fragment.com/api?hash=", output)

    def test_successful_retry_clears_previous_fragment_diagnostic(self):
        self.s.storage.upsert(order())
        with mock.patch.object(
            self.s.fragment,
            "init_buy_stars_request",
            side_effect=p.FragmentError("initBuyStarsRequest", "no req_id"),
        ):
            self.fixture.run_cycles()
        self.assertTrue(self.s.storage.get("O1").get("fragment_diagnostic"))

        self.fixture.run_cycles()
        saved = self.s.storage.get("O1")
        self.assertEqual(saved["status"], p.ST_DONE)
        self.assertFalse(saved.get("fragment_diagnostic"))

    def test_missing_request_id_does_not_echo_untrusted_response_values(self):
        secret = "SECRET_RESPONSE_VALUE"
        response = mock.Mock(status_code=200)
        response.json.return_value = {"ok": True, "mystery": secret}
        api = p.FragmentAPI("COOKIE_SECRET", "HASH_SECRET")
        with mock.patch.object(p.requests, "post", return_value=response, create=True):
            with self.assertRaises(p.FragmentError) as caught:
                api.init_buy_stars_request("recipient", 50)
        self.assertNotIn(secret, str(caught.exception))
        self.assertNotIn("COOKIE_SECRET", str(caught.exception))
        self.assertNotIn("HASH_SECRET", str(caught.exception))

    def test_http_rejection_shows_status_and_method_without_credentials(self):
        response = mock.Mock(status_code=403)
        self.s.fragment = p.FragmentAPI("COOKIE_SECRET", "HASH_SECRET")
        self.s.storage.upsert(order())
        with mock.patch.object(p.requests, "post", return_value=response, create=True):
            self.fixture.run_cycles(3)
        text = self.s.cardinal.notifications[-1][1]
        self.assertIn("403", text)
        self.assertIn("initBuyStarsRequest", text)
        self.assertNotIn("COOKIE_SECRET", text)
        self.assertNotIn("HASH_SECRET", text)
        self.assertEqual(self.s.tonapi.broadcasts, [])

    def test_rate_limit_and_server_failure_preserve_http_status(self):
        for status in (429, 503):
            with self.subTest(status=status):
                response = mock.Mock(status_code=status)
                api = p.FragmentAPI("PRIVATE_COOKIE", "PRIVATE_HASH")
                with mock.patch.object(p.requests, "post", return_value=response, create=True):
                    with self.assertRaises(p.FragmentError) as caught:
                        api.init_buy_stars_request("recipient", 50)
                diagnostic = p._fragment_diagnostic(caught.exception, "initBuyStarsRequest")
                self.assertIn(str(status), diagnostic)
                self.assertIn("initBuyStarsRequest", diagnostic)
                self.assertNotIn("PRIVATE_COOKIE", diagnostic)
                self.assertNotIn("PRIVATE_HASH", diagnostic)

    def test_non_json_and_unexpected_json_are_diagnosed_without_response(self):
        for body in (ValueError("PRIVATE_BAD_BODY"), ["PRIVATE_BAD_BODY"]):
            with self.subTest(body=type(body).__name__):
                response = mock.Mock(status_code=200)
                if isinstance(body, Exception):
                    response.json.side_effect = body
                else:
                    response.json.return_value = body
                api = p.FragmentAPI("PRIVATE_COOKIE", "PRIVATE_HASH")
                with mock.patch.object(p.requests, "post", return_value=response, create=True):
                    with self.assertRaises(p.FragmentError) as caught:
                        api.init_buy_stars_request("recipient", 50)
                diagnostic = p._fragment_diagnostic(caught.exception, "initBuyStarsRequest")
                self.assertIn("initBuyStarsRequest", diagnostic)
                self.assertIn("JSON", diagnostic)
                self.assertNotIn("PRIVATE_BAD_BODY", diagnostic)

    def test_unknown_username_failure_notifies_admin_with_search_stage(self):
        current = order()
        current["status"] = p.ST_UNPROCESSED
        self.s.storage.upsert(current)
        with mock.patch.object(
            self.s.fragment, "search_stars_recipient",
            side_effect=p.FragmentError("searchStarsRecipient", "UNKNOWN_PRIVATE_ERROR"),
        ):
            self.s._check_username(current)
        saved = self.s.storage.get("O1")
        self.assertEqual(saved["status"], p.ST_WAITING_USERNAME)
        self.assertEqual(saved["error"], p.ERR_UNABLE_TO_FETCH_USERNAME)
        self.assertEqual(len(self.s.cardinal.notifications), 1)
        self.assertIn("searchStarsRecipient", self.s.cardinal.notifications[0][1])
        self.assertNotIn("UNKNOWN_PRIVATE_ERROR", self.s.cardinal.notifications[0][1])
        self.assertEqual(self.s.tonapi.broadcasts, [])

    def test_username_network_timeout_is_retried_without_leaking_hash(self):
        RequestException = p.requests.RequestException
        Timeout = p.requests.Timeout
        ConnectionError = p.requests.ConnectionError
        exceptions = types.SimpleNamespace(
            RequestException=RequestException, Timeout=Timeout,
            ConnectionError=ConnectionError,
        )
        error = Timeout("https://fragment.com/api?hash=PRIVATE_HASH")
        self.s.fragment = p.FragmentAPI("PRIVATE_COOKIE", "PRIVATE_HASH")
        current = order()
        with mock.patch.object(p.requests, "exceptions", exceptions, create=True), \
             mock.patch.object(p.requests, "post", side_effect=error, create=True) as post, \
             mock.patch.object(p.time, "sleep"), \
             mock.patch.object(p.logger, "warning") as warning:
            self.s._do_check(current, "validuser")
        self.assertEqual(post.call_count, 3)
        self.assertEqual(current["error"], p.ERR_UNABLE_TO_FETCH_USERNAME)
        visible = json.dumps(current, ensure_ascii=False) + str(warning.call_args_list)
        self.assertNotIn("PRIVATE_HASH", visible)
        self.assertNotIn("PRIVATE_COOKIE", visible)


if __name__ == "__main__":
    unittest.main()
