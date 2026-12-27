"""ASGI request-body limits for the GHOSTCAP capture service."""
from __future__ import annotations

import asyncio
import unittest

from ghostcap_v06.capture_service import RequestBodyLimitMiddleware


class RequestBodyLimitMiddlewareTests(unittest.TestCase):
    def test_content_length_rejects_oversized_body_before_downstream(self):
        downstream_called = False
        sent = []

        async def app(scope, receive, send):
            nonlocal downstream_called
            downstream_called = True

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/v1/runs",
            "headers": [(b"authorization", b"Bearer " + b"t" * 48), (b"content-length", b"9")],
        }
        middleware = RequestBodyLimitMiddleware(app, max_body_bytes=8, bearer_token="t" * 48)
        asyncio.run(middleware(scope, receive, send))

        self.assertFalse(downstream_called)
        self.assertEqual(sent[0]["status"], 413)


    def test_unauthenticated_api_request_is_rejected_before_body_read(self):
        downstream_called = False
        receive_called = False
        sent = []

        async def app(scope, receive, send):
            nonlocal downstream_called
            downstream_called = True

        async def receive():
            nonlocal receive_called
            receive_called = True
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/v1/runs",
            "headers": [(b"content-length", b"999999999")],
        }
        middleware = RequestBodyLimitMiddleware(
            app, max_body_bytes=8, bearer_token="t" * 48
        )
        asyncio.run(middleware(scope, receive, send))

        self.assertEqual(sent[0]["status"], 401)
        self.assertFalse(downstream_called)
        self.assertFalse(receive_called)

    def test_streamed_body_without_content_length_is_bounded(self):
        received = [
            {"type": "http.request", "body": b"abcd", "more_body": True},
            {"type": "http.request", "body": b"e", "more_body": False},
        ]
        sent = []
        downstream_complete = False

        async def receive():
            return received.pop(0)

        async def send(message):
            sent.append(message)

        async def app(scope, app_receive, app_send):
            nonlocal downstream_complete
            while True:
                message = await app_receive()
                if message.get("type") != "http.request" or not message.get("more_body"):
                    break
            downstream_complete = True
            await app_send({"type": "http.response.start", "status": 200, "headers": []})
            await app_send({"type": "http.response.body", "body": b"ok"})

        scope = {
            "type": "http",
            "method": "POST",
            "path": "/v1/runs/events",
            "headers": [(b"authorization", b"Bearer " + b"t" * 48)],
        }
        middleware = RequestBodyLimitMiddleware(app, max_body_bytes=4, bearer_token="t" * 48)
        asyncio.run(middleware(scope, receive, send))

        self.assertFalse(downstream_complete)
        self.assertEqual(sent[0]["status"], 413)

    def test_get_requests_are_not_subject_to_write_body_limit(self):
        sent = []

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        async def app(scope, app_receive, app_send):
            await app_send({"type": "http.response.start", "status": 200, "headers": []})
            await app_send({"type": "http.response.body", "body": b"ok"})

        scope = {
            "type": "http",
            "method": "GET",
            "path": "/health",
            "headers": [(b"content-length", b"999999")],
        }
        middleware = RequestBodyLimitMiddleware(app, max_body_bytes=4, bearer_token="t" * 48)
        asyncio.run(middleware(scope, receive, send))
        self.assertEqual(sent[0]["status"], 200)


if __name__ == "__main__":
    unittest.main()
