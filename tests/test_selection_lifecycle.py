import asyncio
import contextlib
import io
import unittest
from unittest import mock

import bv_server


class SelectionLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_hub_starts_and_cancels_provider(self):
        started, stopped = asyncio.Event(), asyncio.Event()

        async def provider(name):
            try:
                started.set()
                await asyncio.Event().wait()
                yield "unused"
            finally:
                stopped.set()

        hub = bv_server.Hub("x", "http://127.0.0.1:1", provider)
        # Exercise hub lifecycle without a browser; the transport is not part of this API.
        class Response:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
            async def json(self):
                return {"webSocketDebuggerUrl": "ws://localhost/devtools/browser/test"} if not hasattr(self, "listing") else []
        first, second = Response(), Response()
        second.listing = True
        hub.http.get = mock.Mock(side_effect=[first, second])
        hub.http.ws_connect = mock.AsyncMock(return_value=mock.AsyncMock())
        hub.call = mock.AsyncMock()
        hub._pump = mock.AsyncMock(side_effect=asyncio.Event().wait)
        await hub.start()
        await asyncio.wait_for(started.wait(), 1)
        await hub.close()
        await asyncio.wait_for(stopped.wait(), 1)

    async def test_provider_error_does_not_log_exception_text(self):
        async def provider(name):
            raise RuntimeError("secret-token-123")
            yield "unused"
        hub = bv_server.Hub("x", "http://127.0.0.1:1", provider)
        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output):
                await hub._selection_loop()
            self.assertNotIn("secret-token-123", output.getvalue())
            self.assertIn("RuntimeError", output.getvalue())
        finally:
            await hub.close()

    async def test_provider_failure_keeps_cdp_fallback(self):
        async def provider(name):
            raise RuntimeError("offline")
            yield "unused"
        hub = bv_server.Hub("x", "http://127.0.0.1:1", provider)
        hub._add_tab("a", "", "")
        hub._add_tab("b", "", "")
        hub.active = "a"
        try:
            await hub._selection_loop()
            hub._set_active("b")
            self.assertEqual(hub.active, "b")
        finally:
            await hub.close()
