// Motion bench: every character on the page gets the same motion. Open /puppet.html?characters=a,b
// ?still stops the clock; then step(seconds) in the console draws exact, repeatable frames for a recording.
import { ACTIONS, Puppet, STATES } from './puppet';

const query = new URLSearchParams(location.search);
const names = (query.get('characters') || 'silver').split(',');
const still = query.has('still');
const stage = document.getElementById('stage')!;

function seeded(seed: number): () => number {
  return () => {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return seed / 2 ** 32;
  };
}

const puppets = await Promise.all(names.map(async (name, i) => {
  const canvas = stage.appendChild(document.createElement('canvas'));
  const puppet = new Puppet(canvas, still ? seeded(7 + i) : Math.random);
  await puppet.load(`/characters/${encodeURIComponent(name)}/rig.json`);
  return puppet;
}));
const draw = (dt: number) => {
  for (const p of puppets) p.frame(dt, p.canvasElement.clientWidth, p.canvasElement.clientHeight);
};

function button(nav: string, label: string, run: () => void): HTMLButtonElement {
  const b = document.getElementById(nav)!.appendChild(document.createElement('button'));
  b.textContent = label;
  b.onclick = run;
  return b;
}
const stateButtons = Object.entries(STATES).map(([name, motion]) => {
  const b = button('states', motion.label, () => {
    puppets.forEach((p) => p.setState(name));
    stateButtons.forEach((other) => other.classList.toggle('on', other === b));
  });
  return b;
});
stateButtons[0].classList.add('on');
const speech = button('states', '说话', () => {
  puppets.forEach((p) => { p.speaking = !p.speaking; });
  speech.classList.toggle('on', puppets[0].speaking);
});
for (const [name, motion] of Object.entries(ACTIONS)) button('actions', motion.label, () => puppets.forEach((p) => p.play(name)));

Object.assign(window, {
  puppets,
  step: (seconds: number) => { for (let t = 0; t < seconds - 1e-9; t += 1 / 60) draw(1 / 60); },
});
if (!still) {
  let last = performance.now();
  const tick = (now: number) => {
    draw((now - last) / 1000);
    last = now;
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}
