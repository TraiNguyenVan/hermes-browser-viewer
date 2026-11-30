import asyncio
import unittest

import bv_server


class SelectionProviderTests(unittest.IsolatedAsyncioTestCase):
    async def test_selection_discards_stale_pending_frame_for_follower(self):
        async def provider(name):
            yield "b"
        hub = bv_server.Hub("x", "http://127.0.0.1:1", provider)
        hub._add_tab("a", "", "")
        hub._add_tab("b", "", "")
        hub.active = "a"
        client = bv_server.Client(None, hub)
        hub.clients.add(client)
        client.offer("a", (1, 1, b"old"))
        try:
            await hub._selection_loop()
            self.assertNotIn("a", client.pending)
        finally:
            hub.clients.clear()
            await hub.close()

    async def test_updates_follow_known_targets_without_overriding_pins(self):
        updates = asyncio.Queue()

        async def provider(name):
            self.assertEqual(name, "browser-a")
            while True:
                yield await updates.get()

        hub = bv_server.Hub("browser-a", "http://127.0.0.1:1", selection_provider=provider)
        hub._add_tab("a", "", "")
        hub._add_tab("b", "", "")
        hub.active = "a"
        follower = bv_server.Client(None, hub)
        pinned = bv_server.Client(None, hub)
        pinned.pin = "a"
        hub.clients.update((follower, pinned))
        task = asyncio.create_task(hub._selection_loop())
        try:
            await updates.put("not-in-this-hub")
            await asyncio.sleep(0.01)
            self.assertEqual(hub.active, "a")
            await updates.put("b")
            await asyncio.sleep(0.01)
            self.assertEqual(hub.active, "b")
            self.assertEqual(follower.main_tid(), "b")
            self.assertEqual(pinned.main_tid(), "a")
            self.assertTrue(hub.dirty.is_set())
            self.assertTrue(hub.tabs_dirty.is_set())
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            hub.clients.clear()
            await hub.close()
