import pytest

from core import intent


@pytest.mark.parametrize('text', ['谁给我写信了', '有人给我写信吗', '最近有没有人给我来信', '收件箱有新信吗'])
def test_who_wrote_to_me_is_about_mail(text):
    assert intent.certain(text).name == 'mail_list' and intent.rules(text).name == 'mail_list'


@pytest.mark.parametrize('text', ['帮我写信给老板', '我给张三写了信', '给我写封信', '有信心吗', '谁给我发微信了'])
def test_writing_a_letter_or_wechat_is_not(text):
    assert intent.certain(text) is None and intent.rules(text).name != 'mail_list'
