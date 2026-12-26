"""Who may use the local port: Kage's own window, and programs on this Mac.

Every web page can open a WebSocket to 127.0.0.1, and CORS does not stop it. Without this a page could type a request
and its "确认". A browser always says which page is asking (Origin); a script on this Mac says nothing, and could do
whatever it wants without Kage anyway. The Host check stops a site whose name is pointed at 127.0.0.1.
"""
from __future__ import annotations

import logging
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

ORIGINS = ('tauri://localhost', 'http://localhost:1420')           # the app; the same window in development
HOSTS = {'127.0.0.1', 'localhost'}


class OwnWindowOnly:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] in ('http', 'websocket') and not self._allowed(scope):
            if scope['type'] == 'websocket':
                await receive()
                await send({'type': 'websocket.close', 'code': 1008})
            else:
                await send({'type': 'http.response.start', 'status': 403, 'headers': []})
                await send({'type': 'http.response.body', 'body': b''})
            return
        await self.app(scope, receive, send)

    @staticmethod
    def _allowed(scope) -> bool:
        headers = {name: value.decode('latin-1') for name, value in scope['headers'] if name in (b'host', b'origin')}
        host, origin = headers.get(b'host', ''), headers.get(b'origin')
        try:
            local = urlsplit(f'//{host}').hostname in HOSTS
        except ValueError:
            local = False
        if local and (origin is None or origin in ORIGINS):
            return True
        logger.warning('refused %s: origin %r, host %r', scope.get('path'), origin, host)
        return False
