"""Split one front-facing half-body picture into named layers with Nano Banana 3 (3 calls, about US$0.5).

  python split_character.py PICTURE OUT_DIR

Finished layers are kept, so a rerun only pays for what is missing. Next step: build_rig.py.
"""
from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import sys

from PIL import Image

import banana

CANVAS = (864, 1152)     # what the model returns for 3:4 at 1K
FACE_SIZE = 1024
SAME = ('Every layer keeps the same canvas, position, scale, colors and line art as the original image. '
        'Each layer shows only the named parts; everything else is fully transparent. ')
BODY = (['back_hair', 'body', 'arm_r', 'arm_l', 'head', 'front_hair'], '''Decompose this anime character into exactly 6 separate full-canvas layers on a transparent background, so that stacking them rebuilds the character. ''' + SAME + '''Drop whatever is behind the character. Paint in the parts that other layers hide.
1. Back hair: everything behind the head and body, including long tails and their ties.
2. Body: neck (extended up behind the chin), clothes, torso, hips and legs, without arms, head or hair.
3. The arm on the left side of the image: whole sleeve from the shoulder, and hand.
4. The arm on the right side of the image: whole sleeve from the shoulder, and hand.
5. Bald head: face skin and ears with a full forehead, and no eyes, eyebrows, nose, mouth or hair.
6. Front hair: bangs, crown and side locks only.''')
FACE = (['eyewhites', 'irises', 'lashes', 'brows', 'mouth_closed'], '''Decompose the facial features of this anime close-up into exactly 5 separate full-canvas layers on a transparent background. ''' + SAME + '''Paint in the parts hidden by hair or eyelids.
1. Eye whites of both eyes: solid white-grey shapes with no iris and no lashes.
2. Irises of both eyes: two complete ovals with pupil and highlights, including the part hidden under the upper eyelid.
3. Eyelashes of both eyes: upper lash lines, eyelid creases and lower lash lines, with an empty hole where the eye is.
4. Both eyebrows, complete, without the hair in front of them.
5. Nose mark and closed mouth line.''')
EXTRA = (['eyes_closed', 'mouth_open'], '''Make exactly 2 separate full-canvas expression layers for this anime close-up on a transparent background, drawn in the same line art and colors, to be placed over the same face. ''' + SAME + '''
1. Both eyes gently closed: only the two closed-eyelid lash lines, curved downward, each at the position and width of the original eye. No skin, no eyeball.
2. An open smiling mouth at the position of the original mouth, about twice as wide: lip line, dark red inside, tongue. No skin, no face.''')


def request(out, picture, group, aspect):
    names, prompt = group
    if all((out / f'{n}.png').exists() for n in names):
        return 0.0
    data = io.BytesIO()
    picture.save(data, 'PNG')
    images, _, usd = banana.generate(prompt, [data.getvalue()], run_id='avatar-split', max_images=len(names) + 1,
                                     aspect=aspect)
    if len(images) != len(names):
        raise RuntimeError(f'asked for {len(names)} layers, got {len(images)} (US${usd:.2f} spent); run again')
    for name, image in zip(names, images):
        (out / f'{name}.png').write_bytes(image)
    return usd


def main(picture_path, out_dir):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    picture = Image.open(picture_path).convert('RGBA')
    picture = Image.alpha_composite(Image.new('RGBA', picture.size, 'white'), picture).convert('RGB')
    width, height = picture.size
    crop_w = min(width, height * 3 // 4)       # 3:4, centred, from the top
    left = (width - crop_w) // 2
    picture = picture.crop((left, 0, left + crop_w, min(height, crop_w * 4 // 3)))
    picture.save(out / 'source.png')
    usd = request(out, picture, BODY, '3:4')

    head = Image.open(out / 'head.png').getchannel('A').point(lambda a: 255 if a > 128 else 0).getbbox()
    size = (head[3] - head[1]) * 1.115
    cx, cy = (head[0] + head[2]) / 2, (head[1] + head[3]) / 2
    box = [cx - size / 2, cy - size / 2, cx + size / 2, cy + size / 2]    # in CANVAS pixels
    (out / 'face_box.json').write_text(json.dumps(box))
    k = picture.width / CANVAS[0]
    face = picture.crop([round(v * k) for v in box]).resize((FACE_SIZE, FACE_SIZE), Image.LANCZOS)
    face.save(out / 'face_source.png')
    with ThreadPoolExecutor(2) as pool:
        usd += sum(pool.map(lambda group: request(out, face, group, '1:1'), (FACE, EXTRA)))
    print(f'layers in {out}; US${usd:.2f} spent now, US${banana.left():.2f} left in the ledger')


if __name__ == '__main__':
    main(*sys.argv[1:])
