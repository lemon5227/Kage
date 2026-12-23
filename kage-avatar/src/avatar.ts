/** What the window needs from a character. */
export interface AvatarView {
  onMessage(message: any): void;
}

// 'haru' is the Live2D sample; any other value is a folder in public/characters.
export const AVATAR_STORAGE_KEY = 'kage.avatar';
export const DEFAULT_AVATAR = 'onee';

// Characters the user made live with the backend; the others ship with the app.
export const MADE_BY_USER = /^my-\d{14}$/;
export const BACKEND = 'http://127.0.0.1:12345';

export function rigUrl(character: string): string {
  return MADE_BY_USER.test(character)
    ? `${BACKEND}/api/characters/${character}/rig/rig.json`
    : `./characters/${encodeURIComponent(character)}/rig.json`;
}

export function chosenAvatar(): string {
  try {
    return localStorage.getItem(AVATAR_STORAGE_KEY) || DEFAULT_AVATAR;
  } catch {
    return DEFAULT_AVATAR;
  }
}
