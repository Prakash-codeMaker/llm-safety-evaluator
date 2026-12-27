import json
import urllib.error
import urllib.parse
import urllib.request
import unittest

from ghostcap_v06.stripe_3ds_local import Stripe3DSBrowserChallenge
from ghostcap_v06.stripe_refunds import StripeAPIClient


class _FakeStripeTransport:
    def __init__(self):
        self.get_calls = []
        self.post_calls = []
        self.payment_intent = {
            "id": "pi_12345678901234567890",
            "object": "payment_intent",
            "client_secret": "pi_12345678901234567890" + "_secret_" + "fixturevalue",
            "status": "requires_confirmation",
            "amount": 5000,
            "currency": "inr",
            "livemode": False,
        }

    def get(self, method, url, headers, timeout):
        self.get_calls.append((method, url, dict(headers), timeout))
        if url.endswith("/v1/accounts/acct_1234567890"):
            value = {"id": "acct_1234567890", "object": "account"}
        elif url.endswith("/v1/payment_intents/pi_12345678901234567890"):
            value = dict(self.payment_intent)
        else:
            raise AssertionError("unexpected Stripe GET path: " + url)
        return 200, json.dumps(value).encode("utf-8"), "application/json"

    def post(self, url, headers, body, timeout):
        self.post_calls.append((url, dict(headers), body, timeout))
        self.asserted_fields = urllib.parse.parse_qs(body.decode("ascii"))
        return 200, json.dumps(self.payment_intent).encode("utf-8"), "application/json"


class Stripe3DSLocalTests(unittest.TestCase):
    def test_unconfirmed_test_payment_intent_returns_ephemeral_client_secret(self):
        transport = _FakeStripeTransport()
        client = StripeAPIClient(
            "sk" + "_test_" + "unitfixture",
            transport=transport.get,
            post_transport=transport.post,
        )
        result = client.create_test_payment_intent(
            account_id="acct_1234567890",
            amount_minor=5000,
            currency="inr",
            idempotency_key="ghostcap-smoke-pi-" + "a" * 32,
            smoke_test_id="b" * 32,
            payment_method="pm_card_threeDSecure2Required",
            confirm=False,
        )
        self.assertEqual(result["status"], "requires_confirmation")
        self.assertEqual(result["client_secret"], transport.payment_intent["client_secret"])
        self.assertEqual(transport.asserted_fields["confirm"], ["false"])
        self.assertEqual(transport.asserted_fields["payment_method"], ["pm_card_threeDSecure2Required"])
        self.assertEqual(transport.post_calls[0][1]["Stripe-Account"], "acct_1234567890")

    def test_payment_intent_is_retrieved_again_in_connected_account_context(self):
        transport = _FakeStripeTransport()
        client = StripeAPIClient(
            "sk" + "_test_" + "unitfixture",
            transport=transport.get,
            post_transport=transport.post,
        )
        state = client.retrieve_payment_intent("acct_1234567890", "pi_12345678901234567890")
        self.assertEqual(state, {
            "id": "pi_12345678901234567890",
            "status": "requires_confirmation",
            "amount": 5000,
            "currency": "inr",
            "livemode": False,
        })
        payment_intent_calls = [call for call in transport.get_calls if "/payment_intents/" in call[1]]
        self.assertEqual(len(payment_intent_calls), 1)
        self.assertEqual(payment_intent_calls[0][2]["Stripe-Account"], "acct_1234567890")

    def test_browser_challenge_is_loopback_only_and_reports_success(self):
        opened = []

        challenge = Stripe3DSBrowserChallenge(
            publishable_key="pk" + "_test_" + "unitfixture",
            connected_account_id="acct_1234567890",
            client_secret="pi_12345678901234567890" + "_secret_" + "fixturevalue",
            timeout_seconds=30,
            browser_open=lambda url, **kwargs: opened.append(url) or True,
        )
        try:
            url = challenge.start()
            self.assertEqual(opened, [url])
            parsed = urllib.parse.urlparse(url)
            self.assertEqual(parsed.hostname, "127.0.0.1")
            self.assertIn("/_ghostcap/3ds/", parsed.path)

            with urllib.request.urlopen(url, timeout=3) as response:
                page = response.read().decode("utf-8")
                self.assertEqual(response.headers.get("Cache-Control"), "no-store, max-age=0")
                self.assertEqual(response.headers.get("Referrer-Policy"), "no-referrer")
                self.assertIn("nonce-", response.headers.get("Content-Security-Policy", ""))
            self.assertIn("stripe.confirmCardPayment(clientSecret)", page)
            self.assertIn("pk" + "_test_" + "unitfixture", page)
            self.assertIn("pi_12345678901234567890" + "_secret_" + "fixturevalue", page)

            origin = f"http://127.0.0.1:{parsed.port}"
            request = urllib.request.Request(
                url,
                data=json.dumps({"status": "succeeded"}).encode("utf-8"),
                headers={"Origin": origin, "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=3) as response:
                self.assertEqual(response.status, 200)
            self.assertEqual(challenge.wait(), "succeeded")
        finally:
            challenge.stop()

    def test_browser_callback_rejects_cross_origin_and_unknown_status(self):
        opened = []
        challenge = Stripe3DSBrowserChallenge(
            publishable_key="pk" + "_test_" + "unitfixture",
            connected_account_id="acct_1234567890",
            client_secret="pi_12345678901234567890" + "_secret_" + "fixturevalue",
            timeout_seconds=30,
            browser_open=lambda url, **kwargs: opened.append(url) or True,
        )
        try:
            url = challenge.start()
            parsed = urllib.parse.urlparse(url)
            request = urllib.request.Request(
                url,
                data=json.dumps({"status": "succeeded"}).encode("utf-8"),
                headers={"Origin": "http://evil.example", "Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=3)
            self.assertEqual(caught.exception.code, 403)
            self.assertFalse(challenge.result_event.is_set())

            request = urllib.request.Request(
                url,
                data=json.dumps({"status": "success"}).encode("utf-8"),
                headers={"Origin": f"http://127.0.0.1:{parsed.port}", "Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as caught:
                urllib.request.urlopen(request, timeout=3)
            self.assertEqual(caught.exception.code, 400)
            self.assertFalse(challenge.result_event.is_set())
        finally:
            challenge.stop()

    def test_browser_challenge_requires_test_publishable_key_and_valid_payment_secret(self):
        with self.assertRaisesRegex(ValueError, "test-mode publishable"):
            Stripe3DSBrowserChallenge(
                publishable_key="pk_live_" + "not_allowed",
                connected_account_id="acct_1234567890",
                client_secret="pi_12345678901234567890" + "_secret_" + "fixturevalue",
            )
        with self.assertRaisesRegex(ValueError, "client secret"):
            Stripe3DSBrowserChallenge(
                publishable_key="pk" + "_test_" + "unitfixture",
                connected_account_id="acct_1234567890",
                client_secret="not-a-client-secret",
            )


if __name__ == "__main__":
    unittest.main()
