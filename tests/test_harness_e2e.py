import asyncio
import json
import os
from pathlib import Path
import socket
import signal
import shutil
import base64
import time
import subprocess
import sys
import tempfile
import unittest

import aiohttp
import bv_server
import bv_core
from aiohttp import web


class HarnessE2E(unittest.IsolatedAsyncioTestCase):
    async def test_real_harness_switch_selects_viewer_tab(self):
        # /tmp is world-writable and deliberately rejected by the viewer.
        with tempfile.TemporaryDirectory(prefix='.fv-e2e-', dir=os.environ.get('FV_E2E_TMPDIR', str(Path.home()))) as tmp:
            env = os.environ.copy()
            harness = Path(os.environ.get('FV_HARNESS_ROOT', Path(__file__).resolve().parents[2] / 'follow-harness'))
            chromium = shutil.which('chromium') or shutil.which('chromium-browser')
            self.assertIsNotNone(chromium, 'Chromium not found on PATH')
            self.assertTrue((harness / 'src/browser_harness').is_dir(), 'Set FV_HARNESS_ROOT to a harness checkout')
            env.update(BH_HOME=str(Path(tmp) / 'harness-home'), BH_RUNTIME_DIR=tmp, BH_TMP_DIR=tmp,
                       BU_VIEWER_SELECTION='1', BU_NAME='e2e',
                       PYTHONPATH=os.pathsep.join(filter(None, (str(harness / 'src'), env.get('PYTHONPATH')))))
            env.pop('BH_RUNTIME_DIR_SHARED', None)
            env.pop('BH_TMP_DIR_SHARED', None)
            profile = str(Path(tmp) / 'profile')
            with socket.socket() as s:
                s.bind(('127.0.0.1', 0))
                port = s.getsockname()[1]
            browser = subprocess.Popen([chromium, '--headless', '--no-sandbox',
                                        '--disable-gpu', f'--user-data-dir={profile}',
                                        f'--remote-debugging-port={port}', 'about:blank'],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, start_new_session=True)
            daemon = None
            viewer_browser = None
            runner = None
            viewer_ws = None
            old_home = os.environ.get('BROWSER_VIEWER_HOME')
            os.environ['BROWSER_VIEWER_HOME'] = str(Path(tmp) / 'viewer-home')
            hub = None
            old = os.environ.get('BV_HARNESS_SELECTION_SOCKET')
            old_owner = os.environ.get('BV_HARNESS_SELECTION_OWNER')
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
                        await ws.send_json({'id': 1, 'method': 'Target.createTarget', 'params': {'url': 'data:text/html,<title>Distinct target</title><h1>Distinct target</h1>'}})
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
                        path = str(Path(tmp) / 'bu-e2e.sock')
                        for _ in range(150):
                            if os.path.exists(path):
                                break
                            if daemon.poll() is not None:
                                self.fail('harness daemon exited during startup')
                            await asyncio.sleep(.1)
                        else:
                            self.fail('harness daemon did not start')
                        os.environ['BV_HARNESS_SELECTION_SOCKET'] = path
                        os.environ['BV_HARNESS_SELECTION_OWNER'] = 'alice'
                        async def request(payload):
                            reader, writer = await asyncio.open_unix_connection(path)
                            writer.write((json.dumps(payload) + '\n').encode())
                            await writer.drain()
                            result = json.loads(await asyncio.wait_for(reader.readline(), 10))
                            writer.close()
                            await writer.wait_closed()
                            return result
                        # Select separate tabs using daemon-owned CDP sessions.
                        async with http.get(cdp + '/json/list') as r:
                            pages = await r.json()
                        other = next(p['id'] for p in pages if p['type'] == 'page' and p['id'] != target)
                        for owner, tid in [('alice', target), ('bob', other)]:
                            result = await request({'meta': 'switch_tab', 'owner': owner, 'target_id': tid})
                            self.assertEqual(result.get('target_id'), tid, result)
                        hub = bv_server.Hub('e2e', cdp)
                        await hub.start()
                        import harness_selection
                        browser_path = version['webSocketDebuggerUrl']
                        current = await harness_selection.query(path, browser_path, 'alice')
                        self.assertEqual(current, target)
                        self.assertEqual(await harness_selection.query(path, browser_path, 'bob'), other)
                        for missing in (None, '', 'unknown'):
                            self.assertIsNone(await harness_selection.query(path, browser_path, missing))
                        self.assertIsNone(await harness_selection.query(path, browser_path.replace('127.0.0.1', '127.0.0.2'), 'alice'))
                        self.assertIsNone(await harness_selection.query(path, browser_path + '?secret=different', 'alice'))
                        self.assertIsNone(await harness_selection.query(path, '/devtools/browser/not-this-browser', 'alice'))
                        for _ in range(50):
                            if hub.active == current:
                                break
                            await asyncio.sleep(.1)
                        self.assertEqual(hub.active, current)
                        # Serve the real viewer and open it in a separate isolated browser.
                        bv_core._save_instances({'e2e': {'cdp': cdp}})
                        app = web.Application(middlewares=[bv_server.guard])
                        app['allowed_hosts'] = {'127.0.0.1', 'localhost'}
                        app['token_fn'] = lambda: 'e2e-master'
                        app['cookie_name'] = 'bvs_e2e'
                        app['hubs'], app['hub_locks'], app['seen'] = {'e2e': hub}, {}, time.time()
                        app['index_html'] = (Path(bv_server.__file__).parent / 'web/index.html').read_bytes()
                        app.add_routes([web.get('/', bv_server.index), web.get('/ws', bv_server.ws_handler),
                                        web.get('/api/auth', bv_server.auth_check), web.post('/api/session', bv_server.session_login)])
                        runner = web.AppRunner(app, access_log=None)
                        await runner.setup()
                        site = web.TCPSite(runner, '127.0.0.1', 0)
                        await site.start()
                        viewer_port = site._server.sockets[0].getsockname()[1]
                        with socket.socket() as sock:
                            sock.bind(('127.0.0.1', 0))
                            viewer_cdp_port = sock.getsockname()[1]
                        bootstrap = bv_core.new_bootstrap()
                        viewer_url = f'http://127.0.0.1:{viewer_port}/?b={bootstrap}&i=e2e'
                        viewer_browser = subprocess.Popen([chromium, '--headless', '--no-sandbox',
                            '--disable-gpu', f'--user-data-dir={tmp}/viewer-profile',
                            f'--remote-debugging-port={viewer_cdp_port}', viewer_url],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env, start_new_session=True)
                        viewer_cdp = f'http://127.0.0.1:{viewer_cdp_port}'
                        for _ in range(100):
                            try:
                                async with http.get(viewer_cdp + '/json/list') as r:
                                    pages = await r.json()
                                page = next(p for p in pages if p['type'] == 'page')
                                break
                            except (aiohttp.ClientError, StopIteration):
                                await asyncio.sleep(.1)
                        else:
                            self.fail('viewer browser did not start')
                        viewer_ws = await http.ws_connect(page['webSocketDebuggerUrl'])
                        async def evaluate(expression, ident):
                            await viewer_ws.send_json({'id': ident, 'method': 'Runtime.evaluate',
                                                       'params': {'expression': expression, 'returnByValue': True}})
                            while True:
                                reply = await asyncio.wait_for(viewer_ws.receive_json(), 10)
                                if reply.get('id') == ident:
                                    return reply['result']['result'].get('value')
                        for n in range(100):
                            state = await evaluate("({conn:document.body.dataset.conn, tabs:document.querySelectorAll('#tabs .chip').length, active:[...document.querySelectorAll('#tabs .chip')].findIndex(x=>x.classList.contains('act'))})", 100+n)
                            if state and state.get('conn') == 'on' and state['tabs'] >= 2:
                                break
                            await asyncio.sleep(.1)
                        else:
                            self.fail(f'viewer did not connect: {state}')
                        self.assertEqual(len(hub.clients), 1)
                        # Pin Alice's current tab in the actual rendered viewer.
                        alice_index = list(hub.tabs).index(target)
                        await evaluate(f"document.querySelectorAll('#tabs .chip')[{alice_index}].click()", 250)
                        for _ in range(50):
                            if next(iter(hub.clients)).pin == target:
                                break
                            await asyncio.sleep(.1)
                        self.assertEqual(next(iter(hub.clients)).pin, target)
                        # Bob's selection must not affect Alice. Switch Alice to a fresh tab.
                        await ws.send_json({'id': 3, 'method': 'Target.createTarget', 'params': {'url': 'data:text/html,<title>Alice next</title>'}})
                        while True:
                            response = await ws.receive_json()
                            if response.get('id') == 3:
                                break
                        new_target = response['result']['targetId']
                        result = await request({'meta': 'switch_tab', 'owner': 'alice', 'target_id': new_target})
                        self.assertEqual(result.get('target_id'), new_target, result)
                        for n in range(100):
                            state = await evaluate("({active:[...document.querySelectorAll('#tabs .chip')].findIndex(x=>x.classList.contains('act')), current:[...document.querySelectorAll('#tabs .chip')].findIndex(x=>x.classList.contains('cur')), conn:document.body.dataset.conn})", 300+n)
                            if hub.active == new_target and state and state['active'] == list(hub.tabs).index(new_target):
                                break
                            await asyncio.sleep(.1)
                        else:
                            self.fail(f'viewer did not follow Alice: {state}')
                        self.assertEqual(state['current'], alice_index)
                        self.assertEqual(state['conn'], 'on')
                        self.assertEqual(await harness_selection.query(path, browser_path, 'bob'), other)
                        # Unpin and ensure the actual viewer displays Alice's selection.
                        await evaluate("document.querySelector('#follow').click()", 450)
                        for n in range(50):
                            state = await evaluate("({active:[...document.querySelectorAll('#tabs .chip')].findIndex(x=>x.classList.contains('act')), current:[...document.querySelectorAll('#tabs .chip')].findIndex(x=>x.classList.contains('cur'))})", 451+n)
                            if state['current'] == state['active']:
                                break
                            await asyncio.sleep(.1)
                        self.assertEqual(state['current'], list(hub.tabs).index(new_target))
                        await viewer_ws.send_json({'id': 500, 'method': 'Page.captureScreenshot', 'params': {'format': 'png'}})
                        while True:
                            response = await asyncio.wait_for(viewer_ws.receive_json(), 10)
                            if response.get('id') == 500:
                                break
                        screenshot = Path(os.environ.get('FV_E2E_SCREENSHOT', str(Path(tmp) / 'viewer.png')))
                        screenshot.write_bytes(base64.b64decode(response['result']['data']))
                        self.assertGreater(screenshot.stat().st_size, 1000)
                        await viewer_ws.close()
            finally:
                if old is None:
                    os.environ.pop('BV_HARNESS_SELECTION_SOCKET', None)
                else:
                    os.environ['BV_HARNESS_SELECTION_SOCKET'] = old
                if old_owner is None:
                    os.environ.pop('BV_HARNESS_SELECTION_OWNER', None)
                else:
                    os.environ['BV_HARNESS_SELECTION_OWNER'] = old_owner
                if viewer_ws and not viewer_ws.closed:
                    await viewer_ws.close()
                if hub:
                    await hub.close()
                if runner:
                    await runner.cleanup()
                if old_home is None:
                    os.environ.pop('BROWSER_VIEWER_HOME', None)
                else:
                    os.environ['BROWSER_VIEWER_HOME'] = old_home
                for proc in (daemon, viewer_browser, browser):
                    if proc and proc.poll() is None:
                        if proc in (browser, viewer_browser):
                            os.killpg(proc.pid, signal.SIGTERM)
                        else:
                            proc.terminate()
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            if proc in (browser, viewer_browser):
                                os.killpg(proc.pid, signal.SIGKILL)
                            else:
                                proc.kill()
                            proc.wait()
                    if proc in (browser, viewer_browser) and proc:
                        try:
                            os.killpg(proc.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass

                # Chromium children can finish writing after their parent exits. Retry only
                # removal of our isolated profiles; leave other cleanup errors visible.
                for profile_path in (Path(profile), Path(tmp) / 'viewer-profile'):
                    for attempt in range(50):
                        try:
                            shutil.rmtree(profile_path)
                            break
                        except FileNotFoundError:
                            break
                        except OSError:
                            if attempt == 49:
                                raise
                            await asyncio.sleep(.1)
