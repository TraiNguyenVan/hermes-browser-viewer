import asyncio
import json
import os
import tempfile
import unittest
from unittest import mock
from pathlib import Path

import harness_selection
from cdp_identity import browser_identity


class HarnessSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_noncanonical_socket_path_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            nested = Path(d) / "nested"
            nested.mkdir()
            path = str(Path(d) / "daemon.sock")
            async def reply(reader, writer):
                await reader.readline()
                writer.write((json.dumps({"target_id": "tab1", "browser_identity": browser_identity("ws://127.0.0.1:9222/devtools/browser/one")}) + "\n").encode())
                await writer.drain()
                writer.close()
            server = await asyncio.start_unix_server(reply, path)
            os.chmod(path, 0o600)
            try:
                self.assertIsNone(await harness_selection.query(str(nested / ".." / "daemon.sock"), "ws://127.0.0.1:9222/devtools/browser/one", "alice"))
            finally:
                server.close()
                await server.wait_closed()

    async def test_group_writable_socket_parent_is_rejected(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "daemon.sock")
            received = asyncio.Event()
            async def reply(reader, writer):
                if await reader.readline():
                    received.set()
                writer.close()
            server = await asyncio.start_unix_server(reply, path)
            os.chmod(path, 0o600)
            os.chmod(d, 0o770)
            try:
                self.assertIsNone(await harness_selection.query(path, "ws://127.0.0.1:9222/devtools/browser/one", "alice"))
                await asyncio.sleep(0.01)
                self.assertFalse(received.is_set())
            finally:
                server.close()
                await server.wait_closed()

    async def test_replaced_socket_is_rejected_after_connect(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "daemon.sock")
            replacement = str(Path(d) / "replacement.sock")
            async def reply(reader, writer):
                if not await reader.readline():
                    writer.close()
                    return
                writer.write((json.dumps({"target_id": "tab1", "browser_identity": browser_identity("ws://127.0.0.1:9222/devtools/browser/one")}) + "\n").encode())
                await writer.drain()
                writer.close()
            server = await asyncio.start_unix_server(reply, path)
            other = await asyncio.start_unix_server(reply, replacement)
            os.chmod(path, 0o600)
            os.chmod(replacement, 0o600)
            connect = asyncio.open_unix_connection
            async def swap(*args, **kwargs):
                os.replace(replacement, path)
                return await connect(*args, **kwargs)
            try:
                with mock.patch.object(harness_selection.asyncio, "open_unix_connection", side_effect=swap):
                    self.assertIsNone(await harness_selection.query(path, "ws://127.0.0.1:9222/devtools/browser/one", "alice"))
            finally:
                server.close()
                other.close()
                await server.wait_closed()
                await other.wait_closed()

    async def test_wrong_peer_uid_sends_no_request(self):
        import struct
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / "daemon.sock")
            received = asyncio.Event()
            async def reply(reader, writer):
                if await reader.readline():
                    received.set()
                writer.close()
            server = await asyncio.start_unix_server(reply, path)
            os.chmod(path, 0o600)
            try:
                with mock.patch.object(struct, "unpack", return_value=(1, os.geteuid() + 1, 1)):
                    self.assertIsNone(await harness_selection.query(path, "ws://127.0.0.1:9222/devtools/browser/one", "alice"))
                await asyncio.sleep(0.01)
                self.assertFalse(received.is_set())
            finally:
                server.close()
                await server.wait_closed()

    async def test_authenticated_selection_requires_matching_browser(self):
        with tempfile.TemporaryDirectory() as d:
            path = str(Path(d) / 'daemon.sock')
            async def reply(reader, writer):
                request = json.loads(await reader.readline())
                self.assertEqual(request, {'meta': 'viewer_selection', 'owner': 'alice'})
                writer.write((json.dumps({"target_id": "tab1", "browser_identity": browser_identity("ws://127.0.0.1:9222/devtools/browser/one")}) + "\n").encode())
                await writer.drain()
                writer.close()
            server = await asyncio.start_unix_server(reply, path)
            os.chmod(path, 0o600)
            try:
                self.assertEqual(await harness_selection.query(path, 'ws://127.0.0.1:9222/devtools/browser/one', 'alice'), 'tab1')
                self.assertIsNone(await harness_selection.query(path, 'ws://127.0.0.1:9222/devtools/browser/two', 'alice'))
                for wrong in ('ws://127.0.0.2:9222/devtools/browser/one', 'ws://127.0.0.1:9223/devtools/browser/one', 'wss://127.0.0.1:9222/devtools/browser/one', 'ws://127.0.0.1:9222/devtools/browser/one?secret=x', 'ws://user:pass@127.0.0.1:9222/devtools/browser/one'):
                    self.assertIsNone(await harness_selection.query(path, wrong, 'alice'))
                for owner in (None, '', '  '):
                    self.assertIsNone(await harness_selection.query(path, 'ws://127.0.0.1:9222/devtools/browser/one', owner))
                os.chmod(path, 0o666)
                self.assertIsNone(await harness_selection.query(path, 'ws://127.0.0.1:9222/devtools/browser/one', 'alice'))
            finally:
                server.close()
                await server.wait_closed()
