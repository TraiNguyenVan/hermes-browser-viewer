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

    async def test_first_agent_navigation_of_viewer_tab_is_followed(self):
        marker = 'about:blank#bv-test'
        self.hub.viewer_new_urls.add(marker)
        await self.hub._event('Target.targetCreated', {'targetInfo': {'targetId': 'viewer', 'type': 'page', 'url': marker}}, None)
        await self.hub._event('Target.targetInfoChanged', {'targetInfo': {'targetId': 'viewer', 'type': 'page', 'url': 'https://agent/'}}, None)
        self.assertEqual(self.hub.active, 'viewer')

    async def test_redirects_remain_suppressed_until_load(self):
        self.hub._add_tab('viewer', 'about:blank#bv-test', '')
        self.hub.viewer_new_tabs.add('viewer')
        for url in ('https://first/', 'https://redirect/', 'https://final/'):
            await self.hub._event('Target.targetInfoChanged', {'targetInfo': {'targetId': 'viewer', 'type': 'page', 'url': url}}, None)
        self.assertEqual(self.hub.active, 'active')

    async def test_successful_navigation_survives_detach_timeout(self):
        async def call(method, sid=None, **params):
            if method == 'Target.attachToTarget':
                return {'sessionId': 'session'}
            if method == 'Target.detachFromTarget':
                raise asyncio.TimeoutError()
            if method == 'Page.navigate':
                await self.hub._event('Page.loadEventFired', {}, 'session')
            return {}
        self.hub.call = call
        await self.hub.navigate_viewer_tab('viewer', 'https://example.com/')

    async def test_navigation_error_is_not_hidden_by_detach_failure(self):
        async def call(method, sid=None, **params):
            if method == 'Target.attachToTarget':
                return {'sessionId': 'session'}
            if method == 'Page.navigate':
                return {'errorText': 'net::ERR_FAILED'}
            if method == 'Target.detachFromTarget':
                raise asyncio.TimeoutError()
            return {}
        self.hub.call = call
        with self.assertRaisesRegex(ValueError, 'navigation failed'):
            await self.hub.navigate_viewer_tab('viewer', 'https://example.com/')
        self.assertNotIn('viewer', self.hub.viewer_new_tabs)

    async def test_closing_active_ignores_viewer_tab(self):
        marker = 'about:blank#bv-test'
        self.hub.viewer_new_urls.add(marker)
        await self.hub._event('Target.targetCreated', {'targetInfo': {'targetId': 'viewer', 'type': 'page', 'url': marker}}, None)
        await self.hub._event('Target.targetDestroyed', {'targetId': 'active'}, None)
        self.assertIsNone(self.hub.active)
