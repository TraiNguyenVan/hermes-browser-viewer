"""Opt-in, local POSIX browser-harness selection polling."""
import asyncio
import json
import os
import socket
import stat

from cdp_identity import browser_identity


async def query(path, browser_url, owner=None):
    """Return selected target only from a same-user private Unix socket."""
    identity = browser_identity(browser_url)
    if identity is None or not isinstance(owner, str) or not owner or not owner.strip() or not hasattr(socket, 'SO_PEERCRED'):
        return None
    try:
        if not os.path.isabs(path) or os.path.normpath(path) != path:
            return None
        parent = os.path.dirname(path)
        while True:
            directory = os.lstat(parent)
            if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid not in (0, os.geteuid())
                    or directory.st_mode & 0o022):
                return None
            next_parent = os.path.dirname(parent)
            if next_parent == parent:
                break
            parent = next_parent
        st = os.lstat(path)
        if not stat.S_ISSOCK(st.st_mode) or st.st_uid != os.geteuid() or st.st_mode & 0o077:
            return None
        reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(path, limit=8192), 2)
        try:
            current = os.lstat(path)
            if (current.st_dev, current.st_ino, current.st_mode, current.st_uid) != (st.st_dev, st.st_ino, st.st_mode, st.st_uid):
                return None
            import struct
            peer = writer.get_extra_info('socket').getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
            _, uid, _ = struct.unpack('3i', peer)
            if uid != os.geteuid():
                return None
            writer.write((json.dumps({'meta': 'viewer_selection', 'owner': owner}) + '\n').encode())
            await writer.drain()
            raw = await asyncio.wait_for(reader.readline(), 2)
            if not raw.endswith(b'\n'):
                return None
            result = json.loads(raw)
            if not isinstance(result, dict) or result.get('browser_identity') != identity:
                return None
            target = result.get('target_id')
            return target if isinstance(target, str) and 0 < len(target) <= 256 else None
        finally:
            writer.close()
            await writer.wait_closed()
    except (OSError, ValueError, TypeError, asyncio.TimeoutError):
        return None


def provider(path, browser_url, owner, interval=0.5):
    async def selections(name):
        while True:
            selected = await query(path, browser_url, owner)
            if selected:
                yield selected
            await asyncio.sleep(interval)
    return selections
