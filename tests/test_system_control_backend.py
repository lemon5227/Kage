"""A change is reported only after the Mac itself says it happened."""
import json

import pytest

from core import system_control as sc


@pytest.fixture
def mac(monkeypatch):
    """A Mac whose commands are answered from a table; unknown commands succeed and say nothing."""
    class Mac:
        answers, calls = {}, []

        def run(self, cmd, timeout=15):
            self.calls.append(cmd)
            line = ' '.join(cmd)
            return next((a for key, a in self.answers.items() if key in line), (0, '', ''))
    m = Mac()
    m.calls = []
    m.answers = {'listallhardwareports': (0, 'Hardware Port: Wi-Fi\nDevice: en9\n', ''), 'shortcuts list': (1, '', '')}
    monkeypatch.setattr(sc, '_run', m.run)
    monkeypatch.setattr(sc, 'PATIENCE_S', 0.05)
    monkeypatch.setitem(sc._SHORTCUTS_CACHE, 'available', None)
    return m


def do(*args):
    return json.loads(sc.system_control(*args))


def test_volume_is_read_back(mac):
    mac.answers['osascript'] = (0, '60,false\n', '')
    assert do('volume', 'up')['data']['value'] == '60' and do('volume', 'set', '60')['success']
    assert not do('volume', 'set', '20')['success']                      # still 60
    assert not do('volume', 'mute')['success'] and do('volume', 'unmute')['success']
    mac.answers['osascript'] = (0, 'missing value,missing value\n', '')   # HDMI and some headsets have no volume of their own
    assert '不能' in do('volume', 'up')['message']


def test_wifi_is_read_back(mac):
    mac.answers['getairportpower'] = (0, 'Wi-Fi Power (en9): On\n', '')
    assert do('wifi', 'on')['success'] and ['networksetup', '-setairportpower', 'en9', 'on'] in mac.calls
    assert not do('wifi', 'off')['success']


def test_quitting_an_app_that_stays_open_is_not_done(mac):
    mac.answers['pgrep'] = (0, '123\n', '')
    assert '还开着' in do('app', 'close', 'TextEdit')['message']
    mac.answers['pgrep'] = (1, '', '')
    assert do('app', 'close', 'TextEdit')['success']
    do('app', 'close', 'x" to quit\ndo shell script "date')
    assert not any('do shell' in call[i + 1] for call in mac.calls for i, part in enumerate(call) if part == '-e')   # a name is never code


def test_brightness_uses_the_screen_itself(mac, monkeypatch):
    class Screen:
        level, stuck = 0.5, False

        def get(self):
            return self.level

        def set(self, level):
            self.level = self.level if self.stuck else level
    screen = Screen()
    monkeypatch.setattr(sc, '_screen', lambda: screen)
    assert do('brightness', 'up')['data']['value'] == '60' and do('brightness', 'set', '30')['data']['value'] == '30'
    screen.level = 0.05
    assert do('brightness', 'down')['data']['value'] == '1'                 # dark, never black
    screen.stuck = True
    assert not do('brightness', 'set', '80')['success']
