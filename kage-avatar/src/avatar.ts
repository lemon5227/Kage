/** What the window needs from a character. */
export interface AvatarView {
  onMessage(message: any): void;
}

// 'haru' is the Live2D sample; any other value is a folder in public/characters.
export const AVATAR_STORAGE_KEY = 'kage.avatar';
export const DEFAULT_AVATAR = 'onee';

export function chosenAvatar(): string {
  try {
    return localStorage.getItem(AVATAR_STORAGE_KEY) || DEFAULT_AVATAR;
  } catch {
    return DEFAULT_AVATAR;
  }
}
