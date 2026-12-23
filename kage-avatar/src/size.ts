// The size of the character's desktop window, chosen in the console (percent of the full size).
import { LogicalSize, PhysicalPosition, getCurrentWindow } from '@tauri-apps/api/window';

export const SIZE_STORAGE_KEY = 'kage.size';
const FULL = { width: 350, height: 550 };
const DEFAULT = 75, MIN = 60, MAX = 120;           // the same numbers as the slider in launcher.html

function chosenSize(): number {
  try {
    const percent = Number(localStorage.getItem(SIZE_STORAGE_KEY)) || DEFAULT;
    return Math.min(MAX, Math.max(MIN, percent));
  } catch {
    return DEFAULT;
  }
}

let running = false;
let again = false;

/** Resize the window; the character's feet stay where they are. Safe to call for every step of a slider. */
export async function applySize(): Promise<void> {
  again = true;
  if (running) return;
  running = true;
  try {
    while (again) {
      again = false;
      const window = getCurrentWindow();
      const [scale, before, at] = await Promise.all([window.scaleFactor(), window.innerSize(), window.outerPosition()]);
      const factor = chosenSize() / 100;
      const size = new LogicalSize(Math.round(FULL.width * factor), Math.round(FULL.height * factor));
      const after = size.toPhysical(scale);
      if (Math.abs(after.width - before.width) < 2 && Math.abs(after.height - before.height) < 2) continue;
      await window.setSize(size);
      await window.setPosition(new PhysicalPosition(
        Math.round(at.x + (before.width - after.width) / 2), Math.round(at.y + before.height - after.height)));
    }
  } finally {
    running = false;
  }
}
