import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path

import harness_selection


class HarnessSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_authenticated_selection_requires_matching_browser(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / 'daemon.sock')
            async def reply(reader, writer):
                request = json.loads(await reader.readline())
                self.assertEqual(request, {'meta': 'viewer_selection'})
                writer.write(b'{"target_id":"tab1","browser_path":"/devtools/browser/one"}\n')
                await writer.drain()
                writer.close()
            server = await asyncio.start_unix_server(reply, path)
            os.chmod(path, 0o600)
            try:
                self.assertEqual(await harness_selection.query(path, '/devtools/browser/one'), 'tab1')
                self.assertIsNone(await harness_selection.query(path, '/devtools/browser/two'))
                os.chmod(path, 0o666)
                self.assertIsNone(await harness_selection.query(path, '/devtools/browser/one'))
            finally:
                server.close()
                await server.wait_closed()
