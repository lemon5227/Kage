// Always on screen under the character: whether Kage waits for her name, listens, thinks or speaks, and whether the
// microphone hears anything at all. The bars follow the sound the backend really received, not an animation.
const LABELS: Record<string, string> = {
  offline: '没连上，正在重试',
  starting: '正在打开麦克风',
  trouble: '听不到，检查麦克风权限',
  waiting: '喊“Hey Kage”叫我',
  listening: '在听，请说',
  thinking: '听到了，在想',
  speaking: '在说',
};
const STATES: Record<string, string> = { LISTENING: 'listening', THINKING: 'thinking', SPEAKING: 'speaking' };
const BARS = 4;

let element: HTMLDivElement | null = null;
let label: HTMLSpanElement;
let state = 'offline';
let level: number | null = null;              // 0..4, -1: the microphone gives nothing, null: not opened yet

function create(): HTMLDivElement {
  const style = document.createElement('style');
  style.textContent = `
    .kage-status { position: fixed; left: 50%; bottom: 10px; transform: translateX(-50%); box-sizing: border-box;
      display: flex; align-items: center; gap: 8px; width: max-content; max-width: calc(100vw - 16px);
      padding: 5px 12px; border-radius: 999px; background: rgba(31,35,41,0.82); color: #d5d9df; pointer-events: none;
      font: 12px/18px -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif; z-index: 8000; }
    .kage-status[data-now=listening] { background: #13795b; color: white; font-size: 14px; font-weight: 600; }
    .kage-status[data-now=thinking] { background: #2456b8; color: white; }
    .kage-status[data-now=trouble], .kage-status[data-now=offline] { background: #a8322a; color: white; }
    .kage-status .bars { display: none; align-items: center; gap: 2px; height: 16px; }
    .kage-status[data-now=waiting] .bars, .kage-status[data-now=listening] .bars { display: flex; }
    .kage-status .bars i { width: 3px; height: 4px; border-radius: 2px; background: currentColor; opacity: 0.4;
      transition: height 80ms linear; }
    .kage-status .bars i.on { opacity: 1; }`;
  document.head.appendChild(style);
  const box = document.createElement('div');
  box.className = 'kage-status';
  const bars = document.createElement('span');
  bars.className = 'bars';
  bars.setAttribute('aria-hidden', 'true');
  for (let i = 0; i < BARS; i++) bars.append(document.createElement('i'));
  label = document.createElement('span');
  label.setAttribute('role', 'status');
  box.append(bars, label);
  document.body.appendChild(box);
  return box;
}

function now(): string {
  if (state !== 'waiting' && state !== 'listening') return state;
  return level === null ? 'starting' : level < 0 ? 'trouble' : state;
}

function render(): void {
  element ??= create();
  element.dataset.now = now();
  if (label.textContent !== LABELS[now()]) label.textContent = LABELS[now()];
  element.querySelectorAll<HTMLElement>('.bars i').forEach((bar, i) => {
    const on = i < (level ?? 0);
    bar.classList.toggle('on', on);
    bar.style.height = on ? `${7 + i * 3}px` : '4px';
  });
}

export function showOffline(): void {
  state = 'offline';
  level = null;
  render();
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function showStatus(message: any): void {
  if (message.type === 'state') state = STATES[message.state] ?? 'waiting';
  else if (message.type === 'mic') level = message.level;
  else return;
  render();
}
