import pytest


from core import activity_log, wechat_sender as ws


def test_parse():
    assert ws.parse('微信给文件传输助手发：测试一下') == ('文件传输助手', '测试一下')
    assert ws.parse('用微信给Wenbo yan发消息：晚上吃啥') == ('Wenbo yan', '晚上吃啥')
    assert ws.parse('给张三发个微信：明天开会') == ('张三', '明天开会')
    assert ws.parse('在微信上给 wenbo yan 说 你好') == ('wenbo yan', '你好')
    assert ws.parse('微信有什么未读消息') is None
    assert ws.parse('打开微信') is None


def test_confirm_first_except_allowlist(monkeypatch):
    sent = []
    monkeypatch.setattr(ws, 'send', lambda to, text: sent.append((to, text)) or f'已发给 {to}：{text}')
    monkeypatch.setattr(ws, 'lookup', lambda to: (True, []))
    ws._pending.clear()
    assert ws.answer('微信给文件传输助手发：hi').startswith('已发给') and sent == [('文件传输助手', 'hi')]
    assert ws.answer('微信给Wenbo Yan发：hi2').startswith('已发给')            # case/space-insensitive allowlist
    reply = ws.answer('给张三发个微信：明天开会')
    assert '说“确认”发送' in reply and len(sent) == 2                          # nothing sent yet
    assert ws.answer('取消') == '好，不发了。' and len(sent) == 2
    assert ws.answer('确认').startswith('现在没有等你确认')                      # nothing pending any more
    ws.answer('给张三发个微信：明天开会')
    assert ws.answer('确认').startswith('已发给') and sent[-1] == ('张三', '明天开会')


def test_count_and_log_status():
    assert ws._count(['Kage D4b 测试2，来自小助手', '别的'], 'Kage D4b 测试 2，来自小助手') == 1
    assert activity_log.classify('wechat_send', '已发给 张三：x', [])[0] == 'ok'
    assert activity_log.classify('wechat_send', '要用微信发给“张三”：x', [])[0] == 'chat'
    assert activity_log.classify('wechat_send', '没有发送：微信搜索里没找到', [])[0] == 'failed'
    assert activity_log.classify('wechat_send', '现在没有等你确认的微信消息，什么都没发。', [])[0] == 'chat'


def test_unknown_name_suggests_similar(monkeypatch):
    sent = []
    monkeypatch.setattr(ws, 'send', lambda to, text: sent.append((to, text)) or f'已发给 {to}：{text}')
    monkeypatch.setattr(ws, 'lookup', lambda to: (False, ['Wenbo yan', 'wenbo2']) if 'wenbo' in to else (False, []))
    ws._pending.clear()
    reply = ws.answer('微信给wenbo yen发：hi')
    assert '没有叫“wenbo yen”的人' in reply and '“Wenbo yan”' in reply and not sent     # never sent unasked
    assert ws.answer('发给 wenbo2').startswith('好，改成发给“wenbo2”')
    assert ws.answer('确认') == '已发给 wenbo2：hi'
    assert '名字是不是说错了' in ws.answer('微信给查无此人发：hi') and len(sent) == 1


def test_bare_confirm_after_wechat_turn_is_not_left_to_the_model(monkeypatch):
    monkeypatch.setattr(ws, 'lookup', lambda to: (False, []))
    ws._pending.clear()
    assert '名字是不是说错了' in ws.answer('微信给查无此人发：hi')
    assert ws.answer('确认') == '现在没有等你确认的微信消息，什么都没发。'
    ws._last_reply['time'] = 0
    assert ws.answer('确认') is None                      # long after: not ours


def test_unverified_send_claim_is_flagged():
    assert activity_log.classify('agentic_loop', '已发给 Wenbo yan：x', [])[0] == 'unverified'


def test_title_ignores_icons(monkeypatch, tmp_path):
    from pathlib import Path
    image = tmp_path / 'x.png'
    pytest.importorskip('PIL.Image').new('RGB', (2000, 1400)).save(image)
    boxes = [{'text': 'Wenbo yan', 'x': 700, 'y': 40, 'w': 150, 'h': 30}, {'text': '●••', 'x': 1900, 'y': 44, 'w': 30, 'h': 17},
             {'text': 'く', 'x': 640, 'y': 40, 'w': 20, 'h': 30}, {'text': '你好', 'x': 900, 'y': 600, 'w': 60, 'h': 30}]
    monkeypatch.setattr(ws, '_main_window', lambda: 1)
    monkeypatch.setattr(ws.wechat_reader, 'capture', lambda wid: image)
    monkeypatch.setattr(ws.wechat_reader, 'ocr', lambda img: (boxes, 2000, 1400))
    assert ws._read_pane() == ('Wenbo yan', ['你好'])


def _boxes(*texts):
    """Pictures of the message box holding these texts."""
    Image = pytest.importorskip('PIL.Image')
    for text in texts:
        image = Image.new('L', (400, 200), 30)
        image.paste(200, (0, 0, 40 * len(text), 40))
        yield image


def test_focus_change_stops_before_return(monkeypatch, tmp_path):
    """Checks: before the paste, before Return — the second fails, so Return is never sent."""
    keys, fronts = [], iter([None, ws.FocusLost('前台变成了 访达')])
    monkeypatch.setattr(ws, 'Path', lambda p: tmp_path / 'lock')
    monkeypatch.setattr(ws, '_clipboard', lambda: [])
    monkeypatch.setattr(ws, '_restore_clipboard', lambda saved: None)
    monkeypatch.setattr(ws, '_set_clipboard', lambda text: None)
    monkeypatch.setattr(ws, '_front', lambda: None)
    monkeypatch.setattr(ws, '_search', lambda q: ({'id': 1, 'x': 0, 'y': 0, 'scale': 2}, [{'text': '张三', 'x': 0, 'y': 0, 'w': 2, 'h': 2}]))
    monkeypatch.setattr(ws, '_open_result', lambda popup, name: True)
    monkeypatch.setattr(ws, '_input_box', lambda box=iter(_boxes('', 'hi')): next(box))
    monkeypatch.setattr(ws, '_read_pane', lambda: ('张三', []))
    monkeypatch.setattr(ws, '_keys', lambda *steps: keys.extend(steps))

    def front():
        step = next(fronts)
        if step:
            raise step
    monkeypatch.setattr(ws, '_ensure_front', front)
    monkeypatch.setattr(ws.time, 'sleep', lambda s: None)
    reply = ws.send('张三', 'hi')
    assert reply.startswith('没有发送：前台变成了 访达') and 'return' not in keys


def test_who_without_what_asks_for_the_text(monkeypatch):
    """"给路普方发消息" used to become a message that says "消息"."""
    sent = []
    monkeypatch.setattr(ws, 'send', lambda to, text: sent.append((to, text)) or f'已发给 {to}：{text}')
    monkeypatch.setattr(ws, 'lookup', lambda to: (True, []))
    ws._pending.clear()
    assert ws.parse('打开微信给陆普方发消息') == ('陆普方', '') and ws.parse('给张三发微信') == ('张三', '')
    assert ws.answer('打开微信给张三发消息').startswith('要发什么给“张三”') and ws.wants_text()
    assert ws.answer('就说我晚点到') == '要用微信发给“张三”：我晚点到\n说“确认”发送，说“取消”不发。' and not sent
    assert ws.answer('确认').startswith('已发给') and sent == [('张三', '我晚点到')]
    ws.answer('微信给张三发消息')
    assert ws.answer('取消') == '好，不发了。' and not ws.wants_text()
    ws.answer('微信给文件传输助手发消息')                     # may be sent to without asking, but not a sentence just overheard
    assert ws.answer('在干嘛').startswith('要用微信发给') and len(sent) == 1


def test_a_misheard_name_is_found_by_its_sound(monkeypatch):
    pytest.importorskip('Foundation')
    searched = []

    def search(query):
        searched.append(query)
        return None, [{'text': name} for name in (['路普方'] if query in ('lupufang', 'lu') else [])]
    monkeypatch.setattr(ws, '_front', lambda: None)
    monkeypatch.setattr(ws, '_close_search', lambda: None)
    monkeypatch.setattr(ws, '_search', search)
    monkeypatch.setattr(ws.people, '_names', [])
    assert ws._lookup('陆普方') == (False, ['路普方']) and searched == ['陆普方', 'lupufang']
    assert ws._lookup('陆方') == (False, ['路普方'])            # a syllable was lost
    assert ws._lookup('王芳') == (False, [])
    searched.clear()
    monkeypatch.setattr(ws.people, '_names', ['路普方'])       # written to before: one search is enough
    assert ws._lookup('陆普方') == (False, ['路普方']) and searched == ['lupufang']
    monkeypatch.setattr(ws, 'lookup', ws._lookup)
    ws._pending.clear()
    assert '你是不是想发给“路普方”' in ws.answer('打开微信给陆普方发消息')
    assert ws.answer('对') == '好，要发什么给“路普方”？'
    assert ws.answer('明天见').startswith('要用微信发给“路普方”：明天见')


def test_missing_permission_names_the_switch(monkeypatch):
    services, quartz = pytest.importorskip('ApplicationServices'), pytest.importorskip('Quartz')
    monkeypatch.setattr(services, 'AXIsProcessTrustedWithOptions', lambda options: False)
    monkeypatch.setattr(quartz, 'CGPreflightScreenCaptureAccess', lambda: True)
    for version, name in (('26.1', '辅助功能'), ('27.4', '系统与 App 保护覆盖')):
        monkeypatch.setattr('platform.mac_ver', lambda version=version: (version, ('', '', ''), ''))
        with pytest.raises(RuntimeError, match=f'{name}”里允许 Kage'):
            ws._check_allowed()


def test_return_is_pressed_only_on_the_highlighted_name(monkeypatch, tmp_path):
    Image = pytest.importorskip('PIL.Image')
    names, at, keys = ['路普方', '路普方的群'], [0], []

    def capture(window):
        image = Image.new('RGB', (400, 300), (30, 30, 30))
        image.paste((42, 42, 42), (0, 60 + 100 * at[0], 400, 140 + 100 * at[0]))
        image.save(tmp_path / 'popup.png')
        return tmp_path / 'popup.png'

    def press(*pressed):
        keys.extend(pressed)
        at[0] += pressed == ('down',)
    boxes = [{'text': '联系人', 'x': 20, 'y': 10, 'w': 50, 'h': 20}] + [
        {'text': name, 'x': 100, 'y': 90 + 100 * i, 'w': 80, 'h': 20} for i, name in enumerate(names)]
    monkeypatch.setattr(ws.wechat_reader, 'capture', capture)
    monkeypatch.setattr(ws.wechat_reader, 'ocr', lambda path: (boxes, 400, 300))
    monkeypatch.setattr(ws, '_ensure_front', lambda: None)
    monkeypatch.setattr(ws, '_keys', press)
    monkeypatch.setattr(ws.time, 'sleep', lambda s: None)
    assert ws._open_result({'id': 1}, '路普方的群') and keys == ['down', 'return']
    keys.clear()
    assert not ws._open_result({'id': 1}, '别人') and 'return' not in keys


@pytest.mark.parametrize('list_width', [600, 900])
def test_the_title_is_found_at_any_width_of_the_chat_list(monkeypatch, tmp_path, list_width):
    Image = pytest.importorskip('PIL.Image')
    path = tmp_path / 'window.png'
    image = Image.new('RGB', (2358, 1400), (30, 30, 30))
    image.paste((45, 45, 45), (0, 0, list_width, 1400))
    image.save(path)
    boxes = [{'text': '搜索', 'x': 157, 'y': 43, 'w': 60, 'h': 20},
             {'text': '路普方', 'x': list_width + 27, 'y': 41, 'w': 90, 'h': 30}]
    monkeypatch.setattr(ws, '_main_window', lambda: 1)
    monkeypatch.setattr(ws.wechat_reader, 'capture', lambda window: path)
    monkeypatch.setattr(ws.wechat_reader, 'ocr', lambda p: (boxes, 2358, 1400))
    assert ws._read_pane()[0] == '路普方'


def test_a_search_that_never_opened_is_not_reported_as_an_unknown_name(monkeypatch):
    for name in ('_front', '_ensure_front', '_restore_clipboard'):
        monkeypatch.setattr(ws, name, lambda *a: None)
    monkeypatch.setattr(ws, '_clipboard', lambda: None)
    monkeypatch.setattr(ws, '_set_clipboard', lambda text: None)
    monkeypatch.setattr(ws, '_keys', lambda *names: None)
    monkeypatch.setattr(ws, '_popup', lambda: None)
    monkeypatch.setattr(ws.time, 'sleep', lambda s: None)
    reply = ws.request('路普方', '你好')
    assert '搜索没有出来' in reply and '没有叫' not in reply and not ws.has_draft()


def test_the_request_said_again_is_not_taken_as_the_message():
    ws._pending.clear()
    ws._pending.update({'to': '路普方', 'text': '', 'time': ws.time.time()})
    assert ws.follow_up('打开微信给陆普方发消息') is None
    for said, meant in (('发你好', '你好'), ('发货了吗', '发货了吗'), ('晚上见', '晚上见')):
        ws._pending.update({'to': '路普方', 'text': '', 'time': ws.time.time()})
        assert f'发给“路普方”：{meant}\n' in ws.follow_up(said)
    ws._pending.clear()


@pytest.mark.parametrize('said, cursor, searches', [
    ('张三', 'message', ['张三']), ('张山', 'message', ['zhangshan']),
    ('张三', 'elsewhere', ['张三', '张三'])])                      # the user clicked away: find the chat again
def test_the_name_is_searched_only_once(monkeypatch, tmp_path, said, cursor, searches):
    pytest.importorskip('Foundation')
    searched, keys, at = [], [], {'title': '别人', 'cursor': 'message', 'box': '', 'clip': '', 'sent': []}

    def search(query):
        searched.append(query)
        return {'id': 1}, [{'text': '张三'}]

    def opened(popup, name):
        at.update(title=name, cursor=cursor if len(searched) == 1 else 'message')
        return True

    def press(*names):
        keys.extend(names)
        if names == ('cmd+v',) and at['cursor'] == 'message':
            at['box'] = at['clip']
        if names == ('return',):
            at['sent'].append(at['box'])
            at['box'] = ''
    monkeypatch.setattr(ws, 'Path', lambda p: tmp_path / 'lock')
    monkeypatch.setattr(ws, '_clipboard', lambda: [])
    for name in ('_front', '_ensure_front', '_close_search'):
        monkeypatch.setattr(ws, name, lambda: None)
    monkeypatch.setattr(ws, '_restore_clipboard', lambda saved: None)
    monkeypatch.setattr(ws, '_set_clipboard', lambda text: at.update(clip=text))
    monkeypatch.setattr(ws, '_search', search)
    monkeypatch.setattr(ws, '_open_result', opened)
    monkeypatch.setattr(ws, '_keys', press)
    monkeypatch.setattr(ws, '_input_box', lambda: next(_boxes(at['box'])))
    monkeypatch.setattr(ws, '_read_pane', lambda: (at['title'], list(at['sent'])))
    monkeypatch.setattr(ws.time, 'sleep', lambda s: None)
    monkeypatch.setattr(ws.people, 'remember', lambda name: None)
    monkeypatch.setattr(ws.people, '_names', ['张三'])
    monkeypatch.setattr(ws, 'allowlist', lambda: set())
    if said == '张山':
        monkeypatch.setattr(ws.people, 'sound', lambda name: 'zhangshan')
    ws._pending.clear()
    assert '确认' in ws.request(said, '明天见') and at['sent'] == [] and 'return' not in keys
    assert ws.follow_up('确认') == '已发给 张三：明天见'
    assert at['sent'] == ['明天见'] and searched == searches
