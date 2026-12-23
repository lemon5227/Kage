"""Make a Kage character, start to finish. Two commands, because the user picks a picture before paying to split it.

  python make_character.py draw ID "look" ["another look" ...]        # US$0.05 a picture
  python make_character.py build ID "Label in the launcher" PICTURE   # US$0.5, then local

draw   writes artifacts/avatar/ID/picture-N.png.
build  splits PICTURE into 13 layers (Nano Banana 3), assembles kage-avatar/public/characters/ID, writes
       artifacts/avatar/ID/check.png (original | rebuilt from the parts) and lists the character in the launcher.
Everything finished is kept: running a command again pays only for what is missing.
Then look at the motions: http://localhost:1420/puppet.html?characters=ID
"""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import sys

from PIL import Image

import banana
import build_rig
import split_character

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / 'artifacts/avatar'
CHARACTERS = ROOT / 'kage-avatar/public/characters'

# Style, pose and framing are fixed: the splitter and the shared motions depend on them. Only the look changes.
PICTURE = '''High-quality Japanese anime character illustration, refined modern visual-novel style, clean line art, soft cel shading, detailed eyes and hair. One person, everyday clothing.
{look}
Pose: standing upright, perfectly front view, head straight and level, looking at the viewer, both arms hanging relaxed at the sides slightly away from the body, hands empty, mouth closed. Framed from just above the top of the hair down to mid-thigh, all hair inside the frame, centred. Even lighting, no props, no text, no shadow on the ground, plain transparent background.'''


def draw(name, *looks):
    folder = WORK / name
    folder.mkdir(parents=True, exist_ok=True)

    def one(job):
        number, look = job
        path = folder / f'picture-{number}.png'
        if path.exists():
            return f'{path} (kept)'
        images, _, usd = banana.generate(PICTURE.format(look=look), run_id=f'avatar-draw-{name}', aspect='3:4')
        path.write_bytes(images[0])
        return f'{path} US${usd:.3f}'
    with ThreadPoolExecutor(4) as pool:
        print(*pool.map(one, enumerate(looks, 1)), f'US${banana.left():.2f} left in the ledger', sep='\n')


def build(name, label, picture):
    layers, out = WORK / name / 'layers', CHARACTERS / name
    split_character.main(picture, layers)
    build_rig.build(layers, out, name)
    check(layers, out, WORK / name / 'check.png')
    register(name, label)


def check(layers, character, path):
    """Stack the parts in their rest position next to the original: a missing or shifted part shows at once."""
    rig = json.loads((character / 'rig.json').read_text())
    size = (rig['width'], rig['height'])
    rebuilt = Image.new('RGBA', size, 'white')
    for part in rig['parts']:
        if re.search('closed$', part['role']) and part['role'] != 'mouth_closed' or part['role'] == 'mouth_cavity':
            continue                                    # expressions, hidden at rest
        b = part['bounds']
        image = Image.open(character / part['imageUrl']).resize((max(1, round(b['w'])), max(1, round(b['h']))))
        layer = Image.new('RGBA', size)
        layer.paste(image, (round(b['x']), round(b['y'])))
        rebuilt = Image.alpha_composite(rebuilt, layer)
    sheet = Image.new('RGB', (size[0] * 2, size[1]), 'white')
    sheet.paste(Image.open(layers / 'source.png').resize(size), (0, 0))
    sheet.paste(rebuilt.convert('RGB'), (size[0], 0))
    sheet.save(path)
    print('compare', path)


def register(name, label):
    path = CHARACTERS / 'index.json'
    entries = json.loads(path.read_text()) if path.exists() else []
    entries = [e for e in entries if e['id'] != name] + [{'id': name, 'label': label}]
    path.write_text(json.dumps(entries, ensure_ascii=False, indent=1) + '\n')


if __name__ == '__main__':
    commands = {'draw': draw, 'build': build}
    if len(sys.argv) < 4 or sys.argv[1] not in commands or not re.fullmatch(r'[a-z0-9-]+', sys.argv[2]):
        sys.exit(__doc__)
    commands[sys.argv[1]](*sys.argv[2:])
