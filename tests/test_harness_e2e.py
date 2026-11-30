import asyncio
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest

import aiohttp
import bv_server


class HarnessE2E(unittest.IsolatedAsyncioTestCase):
    async def test_real_harness_switch_selects_viewer_tab(self):
        with tempfile.TemporaryDirectory(prefix='fv-', dir=os.environ.get('TMPDIR')) as tmp:
            env = os.environ.copy()
            env.update(BH_RUNTIME_DIR=tmp, BH_TMP_DIR=tmp, BU_VIEWER_SELECTION='1', BU_NAME='e2e',
                       PYTHONPATH='/opt/data/projects/follow-harness/src')
            profile = str(Path(tmp) / 'profile')
            with socket.socket() as s:
                s.bind(('127.0.0.1', 0))
                port = s.getsockname()[1]
            browser = subprocess.Popen(['/opt/data/cache/scratch/bv-bin/chromium', '--headless', '--no-sandbox',
                                        '--disable-gpu', f'--user-data-dir={profile}',
                                        f'--remote-debugging-port={port}', 'about:blank'],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env)
            daemon = None
            hub = None
            old = os.environ.get('BV_HARNESS_SELECTION_SOCKET')
            try:
                cdp = f'http://127.0.0.1:{port}'
                async with aiohttp.ClientSession(trust_env=False) as http:
                    for _ in range(100):
                        try:
                            async with http.get(cdp + '/json/version') as r:
                                version = await r.json()
                            break
                        except aiohttp.ClientError:
                            await asyncio.sleep(.1)
                    else:
                        self.fail('Chromium did not start')
                    async with http.ws_connect(version['webSocketDebuggerUrl']) as ws:
                        await ws.send_json({'id': 1, 'method': 'Target.createTarget', 'params': {'url': 'about:blank'}})
                        response = await ws.receive_json()
                        target = response['result']['targetId']
                        await ws.send_json({'id': 2, 'method': 'Target.attachToTarget', 'params': {'targetId': target, 'flatten': True}})
                        while True:
                            response = await ws.receive_json()
                            if response.get('id') == 2:
                                session = response['result']['sessionId']
                                break
                        env['BU_CDP_URL'] = cdp
                        daemon = subprocess.Popen([sys.executable, '-m', 'browser_harness.daemon'], env=env,
                                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        path = str(Path(tmp) / 'bu.sock')
                        for _ in range(150):
                            if os.path.exists(path):
                                break
                            if daemon.poll() is not None:
                                self.fail('harness daemon exited during startup')
                            await asyncio.sleep(.1)
                        else:
                            self.fail('harness daemon did not start')
                        os.environ['BV_HARNESS_SELECTION_SOCKET'] = path
                        hub = bv_server.Hub('e2e', cdp)
                        await hub.start()
                        import harness_selection
                        browser_path = __import__('urllib.parse', fromlist=['urlsplit']).urlsplit(version['webSocketDebuggerUrl']).path
                        current = await harness_selection.query(path, browser_path)
                        self.assertIn(current, hub.tabs)
                        for _ in range(50):
                            if hub.active == current:
                                break
                            await asyncio.sleep(.1)
                        self.assertEqual(hub.active, current)
                        target = next(t for t in hub.tabs if t != current)
                        await ws.send_json({'id': 3, 'method': 'Target.attachToTarget', 'params': {'targetId': target, 'flatten': True}})
                        while True:
                            response = await ws.receive_json()
                            if response.get('id') == 3:
                                session = response['result']['sessionId']
                                break
                        self.assertNotEqual(hub.active, target)
                        reader, writer = await asyncio.open_unix_connection(path)
                        writer.write((json.dumps({'meta':'set_session', 'session_id':session, 'target_id':target})+'\n').encode())
                        await writer.drain()
                        await asyncio.wait_for(reader.readline(), 10)
                        writer.close()
                        await writer.wait_closed()
                        for _ in range(100):
                            if hub.active == target:
                                break
                            await asyncio.sleep(.1)
                        self.assertEqual(hub.active, target)
            finally:
                if old is None:
                    os.environ.pop('BV_HARNESS_SELECTION_SOCKET', None)
                else:
                    os.environ['BV_HARNESS_SELECTION_SOCKET'] = old
                if hub:
                    await hub.close()
                for proc in (daemon, browser):
                    if proc and proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait()
