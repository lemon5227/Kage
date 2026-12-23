import pytest

pytest.importorskip('edge_tts')
pytest.importorskip('pygame')
from core.mouth import speakable  # noqa: E402


@pytest.mark.parametrize('text,spoken', [
    ('一共 1000 元，涨了 50%', '一共 1000 元，涨了 50%'),
    ('苹果、香蕉和《三体》', '苹果、香蕉和《三体》'),
    ('文件在 `/Users/me/Documents/会议/纪要.txt`。', '文件在 纪要.txt。'),
    ('在 ~/Documents/kage/ 里', '在 kage 里'),
    ('打开 https://www.example.com/a/b?c=1 看看', '打开 example.com 看看'),
    ('**好了**😄✨！！！！', '好了！'),
    ('有两件： - 开会 - 写稿', '有两件：开会，写稿'),
    ('今天 23°C', '今天 23摄氏度'),
    ('2026/12/23 见，每天 1/2 片', '2026/12/23 见，每天 1/2 片'),
])
def test_reads_like_a_person(text, spoken):
    assert speakable(text) == spoken
