// The puppet in Kage's desktop window: framing, frame rate, gaze, and the director behind it.
import { MADE_BY_USER, rigUrl, type AvatarView } from '../avatar';
import { Director } from './director';
import { Puppet } from './puppet';

const IDLE_FRAME_MS = 1000 / 30;

export async function startPuppet(canvas: HTMLCanvasElement, character: string): Promise<AvatarView> {
  const puppet = new Puppet(canvas);
  for (;;) {
    try {
      await puppet.load(rigUrl(character));
      break;
    } catch (error) {
      // The user's own characters come from the backend, which may still be starting. (404 = deleted: give up.)
      if (!MADE_BY_USER.test(character) || String(error).includes('404')) throw error;
      await new Promise((resolve) => setTimeout(resolve, 1000));
    }
  }
  const director = new Director(puppet);
  window.addEventListener('kage:verdict', (e) => director.verdict((e as CustomEvent<string>).detail));
  window.addEventListener('mousemove', (e) => {
    puppet.look = { x: (e.clientX / innerWidth) * 2 - 1, y: 1 - (e.clientY / innerHeight) * 2 };
  });
  document.documentElement.addEventListener('mouseleave', () => { puppet.look = null; });

  let last = performance.now();
  const tick = (now: number) => {
    requestAnimationFrame(tick);
    if (!puppet.busy && now - last < IDLE_FRAME_MS - 2) return;
    const { innerWidth: w, innerHeight: h } = window;
    puppet.zoom = h / (0.94 * Math.min(h, w / 0.75)); // the drawing is 3:4; fill the window's height
    puppet.frame((now - last) / 1000, w, h);
    last = now;
  };
  requestAnimationFrame(tick);
  puppet.play('greet');
  return { onMessage: (message) => director.handle(message) };
}
