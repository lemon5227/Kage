"""Draw candidate pictures of a character. The user picks one before the expensive split."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core.characters import banana

# Style, pose, framing and "clothed adult" are fixed: the splitter and the shared motions depend on them, and the
# rest is the rule for every character. Only the look changes.
PICTURE = '''High-quality Japanese anime character illustration, refined modern visual-novel style, clean line art, soft cel shading, detailed eyes and hair. One person, a grown adult clearly over 20, in everyday clothing that covers the body.
{look}
Pose: standing upright, perfectly front view, head straight and level, looking at the viewer, both arms hanging relaxed at the sides slightly away from the body, hands empty, mouth closed. Framed from just above the top of the hair down to mid-thigh, all hair inside the frame, centred. Even lighting, no props, no text, no shadow on the ground, plain transparent background.'''


def draw(folder, looks, run_id):
    """Write picture-1.png, picture-2.png, ... Finished pictures are kept. Return (US$ spent, errors)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)

    def one(job):
        number, look = job
        path = folder / f'picture-{number}.png'
        if path.exists():
            return 0.0, None
        try:
            images, _, usd = banana.generate(PICTURE.format(look=look), run_id=run_id, aspect='3:4')
        except Exception as error:
            return 0.0, error
        path.write_bytes(images[0])
        return usd, None
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(one, enumerate(looks, 1)))
    return sum(usd for usd, _ in results), [error for _, error in results if error]
