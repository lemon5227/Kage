"""Nano Banana 3 client for character layers. Every call is booked in the global teacher ledger.

The key is read from ~/.config/kage/teachers/gemini.json ({"api_key": "..."}) and is never printed.
"""
import base64
import json
from pathlib import Path
import sys
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.evolution.teacher_budget import OUTPUT_USD_PER_M, global_teacher_budget, remaining_usd  # noqa: E402

URL = 'https://generativelanguage.googleapis.com/v1beta/interactions'
MODEL = 'gemini-nano-banana-3'
KEY_FILE = Path('~/.config/kage/teachers/gemini.json').expanduser()
IMAGE_USD = {'1K': 0.0336, '2K': 0.0504}   # per output image; press reports of the 2026-12 price list
INPUT_USD_PER_M, TEXT_USD_PER_M = 1.50, 7.50
OVERHEAD_USD = 0.03                         # reserved for input, thinking and text


def generate(prompt, images=(), *, run_id, max_images=1, size='1K', aspect=None, transparent=True, timeout=300):
    """Return (list of PNG bytes, usage dict, US$ booked). Raises when the ledger has no room."""
    budget = global_teacher_budget()
    reserve_usd = max_images * IMAGE_USD[size] + OVERHEAD_USD
    reservation = budget.reserve(1, _tokens(reserve_usd), call_type='banana', run_id=run_id)
    image_format = {'type': 'image', 'mime_type': 'image/png', 'image_size': size}
    if aspect:
        image_format['aspect_ratio'] = aspect
    if transparent:
        image_format['background'] = 'transparent'
    blocks = [{'type': 'image', 'mime_type': 'image/png', 'data': base64.b64encode(i).decode()} for i in images]
    body = {'model': MODEL, 'store': False, 'input': blocks + [{'type': 'text', 'text': prompt}],
            'response_format': image_format}
    request = urllib.request.Request(URL, json.dumps(body).encode(), {
        'Content-Type': 'application/json', 'x-goog-api-key': json.loads(KEY_FILE.read_text())['api_key']})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            reply = json.load(response)
    except urllib.error.HTTPError as error:
        _settle(budget, reservation, 0)     # a rejected request is not billed
        raise RuntimeError(f'HTTP {error.code}: {error.read().decode(errors="replace")[:600]}') from None
    # Any other failure (timeout, dropped connection) keeps the full reservation: it may have been billed.
    content = [b for s in reply.get('steps', []) if s.get('type') == 'model_output' for b in s.get('content', [])]
    out = [base64.b64decode(b['data']) for b in content if b.get('type') == 'image' and b.get('data')]
    usage = reply.get('usage', {})
    usd = (len(out) * IMAGE_USD[size] + usage.get('total_input_tokens', 0) * INPUT_USD_PER_M / 1e6
           + usage.get('total_thought_tokens', 0) * TEXT_USD_PER_M / 1e6)
    _settle(budget, reservation, usd)
    if not out:
        text = ' '.join(b.get('text', '') for b in content)
        raise RuntimeError(f'no image returned: {text[:300] or list(reply)}')
    return out, usage, usd


def left():
    return remaining_usd(global_teacher_budget())


def _tokens(usd):
    return max(1, round(usd / OUTPUT_USD_PER_M * 1_000_000))


def _settle(budget, reservation, usd):
    budget.settle(reservation, {'input_tokens': 0, 'output_tokens': _tokens(usd) if usd else 0, 'api_calls': 1})
