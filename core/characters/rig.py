"""Turn split layers into a character for the puppet engine (rig.json + cropped PNGs). Local, no network.

Every character is scaled so that the face has the same size and place on the canvas. That is what lets one set of
motions fit all of them. Left/right follow the engine: _r is the character's right, i.e. the viewer's left.
"""
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

W, H = 864, 1152
FACE_HALF_WIDTH, FACE_CENTRE = 121, (432, 286)     # engine units; its pixel offsets assume this size
GROUPS = {'hair': 'hair', 'arm': 'body', 'body': 'body', 'head': 'head'}


def load(path):
    image = np.array(Image.open(path).convert('RGBA')).astype(np.float32)
    image[..., 3] = np.clip((image[..., 3] - 24) * 255 / 215, 0, 255)      # the model leaves faint alpha noise
    return image


def bounds(image, threshold=40):
    ys, xs = np.nonzero(image[..., 3] > threshold)
    if len(xs) == 0:
        raise ValueError('empty layer')
    return xs.min(), ys.min(), xs.max() + 1, ys.max() + 1


def only(image, x0=0, y0=0, x1=None, y1=None):
    out = image.copy()
    keep = np.zeros(out.shape[:2], bool)
    keep[int(y0):None if y1 is None else int(y1), int(x0):None if x1 is None else int(x1)] = True
    out[~keep, 3] = 0
    return out


def bleed(image):
    """Give transparent pixels the colour of their neighbours, or the mesh shows dark edges."""
    alpha = image[..., 3:] / 255
    rgb, weight = image[..., :3] * alpha, alpha
    for radius in (2, 6, 16):
        blur = lambda a: np.array(Image.fromarray(a.clip(0, 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(radius)), np.float32)
        soft_w = blur(np.repeat(weight * 255, 3, 2)) / 255
        fill = np.where(soft_w > 0.02, blur(rgb) / np.maximum(soft_w, 0.02), 0)
        hole = weight < 0.02
        rgb = np.where(hole, fill * (soft_w > 0.02), rgb)
        weight = np.where(hole, (soft_w[..., :1] > 0.02) * 1.0, weight)
    out = image.copy()
    solid = np.maximum(alpha, 1e-3)
    out[..., :3] = np.where(alpha > 0.02, image[..., :3], rgb / np.where(alpha > 0.02, solid, 1))
    return out


def extend_neck(body, head_box):
    """Continue the neck up behind the chin, so that lifting the head opens no gap."""
    hx0, hy0, hx1, hy1 = head_box
    cx, half, height = (hx0 + hx1) / 2, (hx1 - hx0) / 2, hy1 - hy0
    tops = {}
    for x in range(int(cx - half * 0.6), int(cx + half * 0.6)):
        rows = np.nonzero(body[:, x, 3] > 200)[0]
        if len(rows) and rows[0] < hy1 + height * 0.12:
            tops[x] = rows[0] + 3
    if not tops:
        return body
    middle = min(tops, key=lambda x: abs(x - cx))
    skin = body[tops[middle], middle, :3].copy()
    for x, top in tops.items():
        here = body[top, x, :3]
        # Skin, not a collar or hood: close in brightness, and the same tint (a beige collar differs only in tint).
        if np.abs(here - skin).max() < 60 and np.abs(here / here.sum() - skin / skin.sum()).max() < 0.022:
            body[int(hy1 - height * 0.3):top, x] = body[top, x]
    return body


def trim_neck(head):
    """Drop a neck drawn below the chin: the body layer has its own, and this one would swing along with the head."""
    x0, y0, x1, y1 = bounds(head, 128)
    width, cx = x1 - x0, (x0 + x1) // 2
    solid = head[..., 3] > 128
    dark = (head[..., :3].mean(2) < 110) & (head[..., 3] > 200)
    jaw = {}                                            # x -> the lowest row of the jaw line, from the chin outwards
    for step in (1, -1):
        last = None
        for x in range(cx, cx + step * int(width * 0.4), step):
            rows = np.nonzero(solid[:, x])[0]
            line = np.nonzero(dark[:, x])[0]
            if last is not None:
                line = line[(line >= last - 3) & (line <= last)]
            if not len(line) or rows[-1] - line[-1] < (width * 0.03 if last is None else 3):
                break                                   # nothing below the jaw line: no neck, or past its side
            last = jaw[x] = line[-1]
    for end, step in ((min(jaw), -1), (max(jaw), 1)) if jaw else ():
        for k in range(1, 6):
            head[jaw[end] + 1 - k // 2:, end + step * k, 3] = 0                # the neck's own outline
    for x, row in jaw.items():
        head[row + 1, x, 3] *= 0.4                      # a soft edge, like the rest of the outline
        head[row + 2:, x, 3] = 0
    return head


def build(layer_dir, out_dir, name):
    src, out = Path(layer_dir), Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    big = {n: load(src / f'{n}.png') for n in ('back_hair', 'body', 'arm_r', 'arm_l', 'head', 'front_hair')}
    face = {n: load(src / f'{n}.png') for n in
            ('eyewhites', 'irises', 'lashes', 'brows', 'mouth_closed', 'eyes_closed', 'mouth_open')}
    big['head'] = trim_neck(big['head'])
    head_box = bounds(big['head'], 128)
    # Ears widen the head's box: measure the face at 45% of its height, above them.
    row = np.nonzero(big['head'][int(head_box[1] + (head_box[3] - head_box[1]) * 0.45), :, 3] > 128)[0]
    half = (row[-1] - row[0]) / 2
    scale = FACE_HALF_WIDTH / half
    hx, hy = (row[0] + row[-1]) / 2, (head_box[1] + head_box[3]) / 2
    to_x = lambda x: FACE_CENTRE[0] + (x - hx) * scale
    to_y = lambda y: FACE_CENTRE[1] + (y - hy) * scale
    fx0, fy0, fx1, _ = json.loads((src / 'face_box.json').read_text())
    face_px = face['irises'].shape[1]
    face_scale = (fx1 - fx0) / face_px * scale

    parts, boxes = [], {}

    def add(role, image, z, depth, pivot=None, mesh=(8, 6), close_up=False, clip=None, physics=0.0, head=True):
        x0, y0, x1, y1 = bounds(image)
        pad = 4
        x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
        x1, y1 = min(image.shape[1], x1 + pad), min(image.shape[0], y1 + pad)
        Image.fromarray(bleed(image[y0:y1, x0:x1]).clip(0, 255).astype(np.uint8)).save(out / f'{role}.png', optimize=True)
        k = face_scale if close_up else scale
        ox, oy = (to_x(fx0), to_y(fy0)) if close_up else (to_x(0), to_y(0))
        box = {'x': ox + x0 * k, 'y': oy + y0 * k, 'w': (x1 - x0) * k, 'h': (y1 - y0) * k}
        boxes[role] = box
        px, py = pivot or (box['x'] + box['w'] / 2, box['y'] + box['h'] / 2)
        parts.append({
            'id': role, 'name': role, 'role': role, 'group': next((g for k_, g in GROUPS.items() if k_ in role), 'face'),
            'imageUrl': f'{role}.png', 'zIndex': z, 'visible': True, 'opacity': 1, 'depth': depth,
            'pivot': {'x': px / W, 'y': py / H}, 'bounds': {k_: round(float(v), 2) for k_, v in box.items()},
            'meshCols': mesh[0], 'meshRows': mesh[1], 'physicsWeight': physics, 'followHead': int(head), 'source': 'nano-banana-3',
            **({'clipBy': clip} if clip else {})})

    rx, ry = FACE_HALF_WIDTH, (head_box[3] - head_box[1]) / 2 * scale
    chin = FACE_CENTRE[1] + ry
    crown = (FACE_CENTRE[0], FACE_CENTRE[1] - ry)
    add('back_hair', big['back_hair'], 12, -0.45, crown, (16, 28), physics=1.0)
    for side in ('r', 'l'):
        x0, y0, x1, _ = bounds(big[f'arm_{side}'])
        add(f'arm_{side}', big[f'arm_{side}'], 18, -0.08, (to_x((x0 + x1) / 2), to_y(y0) + 0.12 * ry), (10, 18), physics=0.55, head=False)
    add('body', extend_neck(big['body'], head_box), 20, -0.1, (FACE_CENTRE[0], chin + 0.3 * ry), (16, 24), physics=0.35, head=False)
    add('head_base', big['head'], 35, 0.05, (FACE_CENTRE[0], chin), (16, 16))

    middle = face_px / 2
    halves = {'r': (0, middle), 'l': (middle, face_px)}
    for i, (side, (a, b)) in enumerate(halves.items()):
        white = only(face['eyewhites'], a, 0, b)
        _, wy0, _, wy1 = bounds(white)
        lashes = only(face['lashes'], a, 0, b)
        lid = wy0 + (wy1 - wy0) * 0.75
        add(f'eye_{side}_sclera', white, 42 + i, 0.72, mesh=(8, 6), close_up=True)
        add(f'eye_{side}_iris', only(face['irises'], a, 0, b), 44 + i, 0.74, mesh=(6, 6), close_up=True, clip=f'eye_{side}_sclera')
        add(f'eye_{side}_lashes_upper', only(lashes, 0, 0, None, lid), 52 + i, 0.75, mesh=(10, 5), close_up=True)
        if (lashes[int(lid):, :, 3] > 40).any():
            add(f'eye_{side}_lashes_lower', only(lashes, 0, lid), 50 + i, 0.72, mesh=(8, 3), close_up=True)
        add(f'eye_{side}_closed', only(face['eyes_closed'], a, 0, b), 56 + i, 0.74, mesh=(10, 4), close_up=True)
        add(f'brow_{side}', only(face['brows'], a, 0, b), 68 + i, 0.76, mesh=(8, 3), close_up=True)

    # Nose and mouth share a layer: cut at the widest empty band between them.
    marks = face['mouth_closed']
    rows = np.nonzero((marks[..., 3] > 40).any(1))[0]
    gaps = np.diff(rows)
    if len(gaps) and gaps.max() > face_px * 0.03:
        cut = rows[gaps.argmax()] + gaps.max() / 2
        add('nose', only(marks, 0, 0, None, cut), 38, 0.88, mesh=(2, 2), close_up=True)
        marks = only(marks, 0, cut)
    add('mouth_closed', marks, 65, 0.76, mesh=(8, 4), close_up=True)
    add('mouth_cavity', face['mouth_open'], 60, 0.76, mesh=(10, 8), close_up=True)
    add('front_hair', big['front_hair'], 76, 0.88, crown, (18, 18), physics=0.55)

    rect = lambda b: {'x': (b['x'] + b['w'] / 2) / W, 'y': (b['y'] + b['h'] / 2) / H, 'w': b['w'] / W, 'h': b['h'] / H}
    point = lambda x, y: {'x': x / W, 'y': y / H}
    eyes = {s: rect(boxes[f'eye_{s}_sclera']) for s in 'rl'}
    mouth = rect(boxes['mouth_closed'])
    cheek_y = (eyes['r']['y'] + mouth['y']) / 2 * H
    landmarks = {
        'headPivot': point(FACE_CENTRE[0], chin - 0.12 * ry), 'neckPivot': point(FACE_CENTRE[0], chin + 0.24 * ry),
        'headCenter': point(*FACE_CENTRE), 'faceRadius': {'rx': rx / W, 'ry': ry / H},
        'eyeR': eyes['r'], 'eyeL': eyes['l'], 'nose': point(FACE_CENTRE[0], cheek_y), 'mouth': mouth,
        **{f'brow{s.upper()}': {k: v for k, v in rect(boxes[f'brow_{s}']).items() if k != 'h'} for s in 'rl'},
        'earR': point(FACE_CENTRE[0] - rx, cheek_y), 'earL': point(FACE_CENTRE[0] + rx, cheek_y),
        'cheekR': point(eyes['r']['x'] * W - 0.16 * rx, cheek_y), 'cheekL': point(eyes['l']['x'] * W + 0.16 * rx, cheek_y),
        'bustCenter': {'x': 0.5, 'y': (chin + 1.4 * ry) / H, 'w': 0.36, 'h': 0.22},
        'hairRootR': point(FACE_CENTRE[0] - rx, crown[1]), 'hairRootL': point(FACE_CENTRE[0] + rx, crown[1]), 'bangsRoot': point(*crown)}
    parts.sort(key=lambda p: p['zIndex'])
    rig = {'id': name, 'name': name, 'version': '1', 'sourceImageUrl': '', 'width': W, 'height': H, 'parts': parts,
           'landmarks': landmarks, 'createdWith': 'nano-banana-3', 'createdAt': 0}
    (out / 'rig.json').write_text(json.dumps(rig, indent=1, ensure_ascii=False) + '\n')


def rebuild(character):
    """The character in its rest position, put together from its parts: a missing or shifted part shows at once."""
    character = Path(character)
    rig = json.loads((character / 'rig.json').read_text())
    size = (rig['width'], rig['height'])
    out = Image.new('RGBA', size)
    for part in rig['parts']:
        if part['role'].endswith('closed') and part['role'] != 'mouth_closed' or part['role'] == 'mouth_cavity':
            continue                                    # expressions, hidden at rest
        b = part['bounds']
        image = Image.open(character / part['imageUrl']).convert('RGBA').resize((max(1, round(b['w'])), max(1, round(b['h']))))
        layer = Image.new('RGBA', size)
        layer.paste(image, (round(b['x']), round(b['y'])))
        out = Image.alpha_composite(out, layer)
    return out


def finish(layer_dir, character, sheet_path):
    """Portrait for the character list, and a sheet to compare: original | rebuilt."""
    rebuilt = rebuild(character)
    x, y = FACE_CENTRE
    rebuilt.crop((x - 210, y - 230, x + 210, y + 330)).save(Path(character) / 'portrait.png')
    white = Image.new('RGBA', rebuilt.size, 'white')
    sheet = Image.new('RGB', (W * 2, H), 'white')
    sheet.paste(Image.open(Path(layer_dir) / 'source.png').convert('RGB').resize((W, H)), (0, 0))
    sheet.paste(Image.alpha_composite(white, rebuilt).convert('RGB'), (W, 0))
    sheet.save(sheet_path)
