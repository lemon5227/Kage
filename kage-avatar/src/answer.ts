// What Kage says, to read: with the sound off, after an interruption, or when a name or number went by too fast.
const SHORTEST_MS = 5000, LONGEST_MS = 60_000, MS_PER_CHARACTER = 180;

let bubble: HTMLDivElement | null = null;
let timer: number | undefined;
let speaking = false;

function create(): HTMLDivElement {
  const style = document.createElement('style');
  style.textContent = `
    .kage-answer { position: fixed; left: 50%; bottom: 92px; transform: translateX(-50%); box-sizing: border-box;
      width: max-content; max-width: calc(100vw - 20px); max-height: 38vh; overflow-y: auto; padding: 9px 13px;
      border-radius: 14px; background: rgba(255,255,255,0.95); color: #1f2329; white-space: pre-wrap; overflow-wrap: anywhere;
      font: 13px/1.55 -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif; cursor: pointer; user-select: text;
      box-shadow: 0 4px 14px rgba(0,0,0,0.22); z-index: 7900; }
    @media (prefers-color-scheme: dark) { .kage-answer { background: rgba(32,34,38,0.95); color: #eceef1; } }`;
  document.head.appendChild(style);
  const element = document.createElement('div');
  element.className = 'kage-answer';
  element.title = '点一下关掉';
  element.addEventListener('click', () => { if (!String(getSelection())) hide(); });
  return element;
}

function hide(): void {
  window.clearTimeout(timer);
  bubble?.remove();
}

function hideLater(ms: number): void {
  window.clearTimeout(timer);
  timer = window.setTimeout(() => (speaking || bubble?.matches(':hover') ? hideLater(2000) : hide()), ms);
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function showAnswer(message: any): void {
  if (message.type === 'state') speaking = message.state === 'SPEAKING';
  if (message.type !== 'speech' || !message.text) return;
  const text = String(message.text);
  bubble ??= create();
  bubble.textContent = text;
  document.body.appendChild(bubble);
  bubble.scrollTop = 0;
  hideLater(Math.min(LONGEST_MS, Math.max(SHORTEST_MS, text.length * MS_PER_CHARACTER)));
}
