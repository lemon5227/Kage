"""The local port gives orders to this Mac. A web page the user happens to open must not reach it."""
import os

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from core import server
from core.own_window import OwnWindowOnly


@pytest.fixture
def client():
    app = FastAPI()
    app.add_middleware(OwnWindowOnly)

    @app.websocket('/ws')
    async def ws(socket: WebSocket):
        await socket.accept()
        await socket.send_text('hello')

    @app.post('/do')
    async def do():
        return 'done'

    @app.get('/memories')
    async def memories():
        return 'secret'
    return TestClient(app, base_url='http://127.0.0.1:12345')


FOREIGN = ['https://evil.example', 'http://localhost.evil.example', 'http://localhost:3000', 'null', '']


@pytest.mark.parametrize('origin', FOREIGN)
def test_a_foreign_page_can_neither_talk_nor_post(client, origin):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect('/ws', headers={'Origin': origin}) as ws:
            ws.receive_text()
    assert client.post('/do', headers={'Origin': origin}).status_code == 403


@pytest.mark.parametrize('host', ['evil.example', 'evil.example:12345', '127.0.0.1.evil.example', ''])
def test_a_name_that_was_pointed_at_this_mac_is_refused(client, host):
    assert client.get('/memories', headers={'Host': host}).status_code == 403


@pytest.mark.parametrize('origin', ['tauri://localhost', 'http://localhost:1420', None])
def test_the_window_and_local_scripts_get_in(client, origin):
    headers = {'Origin': origin} if origin else {}
    with client.websocket_connect('/ws', headers=headers) as ws:
        assert ws.receive_text() == 'hello'
    assert client.post('/do', headers=headers).status_code == 200
    assert client.get('/memories', headers={'Host': 'localhost:12345', **headers}).status_code == 200


def test_the_real_server_has_this_door_outermost():
    assert server.app.user_middleware[0].cls is OwnWindowOnly


def test_what_kage_keeps_is_closed_to_other_accounts(tmp_path, monkeypatch):
    import main
    monkeypatch.setenv('HOME', str(tmp_path))
    (tmp_path / '.kage').mkdir(mode=0o755)
    main._single_instance().close()
    assert os.stat(tmp_path / '.kage').st_mode & 0o777 == 0o700
