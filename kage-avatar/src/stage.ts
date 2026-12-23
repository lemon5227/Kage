// The live character inside the console. The console talks to it with postMessage.
import { chosenAvatar, rigUrl } from './avatar';
import { ACTIONS, Puppet, STATES } from './puppet/puppet';

const character = new URLSearchParams(location.search).get('character') || chosenAvatar();
const canvas = document.getElementById('stage') as HTMLCanvasElement;
const puppet = new Puppet(canvas);
for (const type of ['webglcontextlost', 'webglcontextrestored']) canvas.addEventListener(type, () => tell({ note: type }));
const tell = (message: object) => parent.postMessage({ from: 'kage-stage', character, ...message }, '*');

addEventListener('message', (event) => {
  if (event.source !== parent) return;
  const { state, play } = event.data ?? {};
  if (state in STATES) puppet.setState(state);
  if (play in ACTIONS) puppet.play(play);
});

async function start() {
  await puppet.load(rigUrl(character));
  let last = performance.now();
  const tick = (now: number) => {
    requestAnimationFrame(tick);
    if (!puppet.busy && now - last < 31) return;
    // Fill the height; the body runs out of the bottom edge behind the dialogue box.
    puppet.zoom = innerHeight / Math.min(innerHeight, innerWidth / 0.75);
    puppet.frame((now - last) / 1000, innerWidth, innerHeight);
    last = now;
  };
  requestAnimationFrame(tick);
  puppet.play('greet');
  tell({ ready: true, actions: Object.entries(ACTIONS).map(([name, motion]) => ({ name, label: motion.label })) });
}

start().catch((error) => tell({ failed: String(error) }));
