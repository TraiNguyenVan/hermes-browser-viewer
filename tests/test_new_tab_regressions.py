import asyncio
import time
import unittest

from bv_server import Hub, ACTIVE_DWELL


class NewTabRecencyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.hub = Hub('test', 'http://127.0.0.1:1')
        self.hub._add_tab('active', 'https://active/', '')
        self.hub.active = 'active'

    async def asyncTearDown(self):
        if self.hub._active_timer:
            self.hub._active_timer.cancel()
        await self.hub.close()

    async def test_pending_agent_activation_ignores_viewer_tab(self):
        self.hub._add_tab('agent', 'https://agent/', '')
        self.hub._active_at = time.monotonic()
        self.hub._set_active('agent')
        marker = 'about:blank#bv-test'
        self.hub.viewer_new_urls.add(marker)
        await self.hub._event('Target.targetCreated', {'targetInfo': {'targetId': 'viewer', 'type': 'page', 'url': marker}}, None)
        await asyncio.sleep(ACTIVE_DWELL + .1)
        self.assertEqual(self.hub.active, 'agent')

    async def test_closing_active_ignores_viewer_tab(self):
        marker = 'about:blank#bv-test'
        self.hub.viewer_new_urls.add(marker)
        await self.hub._event('Target.targetCreated', {'targetInfo': {'targetId': 'viewer', 'type': 'page', 'url': marker}}, None)
        await self.hub._event('Target.targetDestroyed', {'targetId': 'active'}, None)
        self.assertIsNone(self.hub.active)
