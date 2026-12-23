"""Make a character that ships with Kage. (Users make their own in the app; both use core/characters.)

  python make_character.py draw ID "look" ["another look" ...]        # US$0.05 a picture
  python make_character.py build ID "Label in the console" PICTURE    # US$0.5, then local

draw   writes artifacts/avatar/ID/picture-N.png.
build  splits PICTURE into 13 layers (Nano Banana 3), assembles kage-avatar/public/characters/ID, writes
       artifacts/avatar/ID/check.png (original | rebuilt from the parts) and lists the character in the console.
Everything finished is kept: running a command again pays only for what is missing.
Then look at the motions: http://localhost:1420/puppet.html?characters=ID
"""
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from core.characters import banana, rig, split  # noqa: E402
from core.characters.draw import draw as draw_pictures  # noqa: E402

WORK = ROOT / 'artifacts/avatar'
CHARACTERS = ROOT / 'kage-avatar/public/characters'


def draw(name, *looks):
    usd, errors = draw_pictures(WORK / name, looks, run_id=f'avatar-draw-{name}')
    print(*sorted((WORK / name).glob('picture-*.png')), *errors,
          f'US${usd:.2f} spent now, US${banana.left():.2f} left in the ledger', sep='\n')


def build(name, label, picture):
    layers, out = WORK / name / 'layers', CHARACTERS / name
    usd = split.split(picture, layers)
    rig.build(layers, out, name)
    rig.finish(layers, out, WORK / name / 'check.png')
    register(name, label)
    print(f'US${usd:.2f} spent now, US${banana.left():.2f} left in the ledger', f'compare {WORK / name}/check.png', sep='\n')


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
