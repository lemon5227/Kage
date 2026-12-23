---
name: make-character
description: Make a new animated character for Kage's desktop window (draw with Nano Banana 3, split into layers, assemble, check motions, list in the launcher). Use when the user wants a new or different character, 角色, 立绘, 模型形象, 换形象, 拆图, or gives a picture to animate.
---

# Make a Kage character

Users can do this themselves in the console (角色 → 做一个新角色); those characters live in `~/.kage/characters/`.
For a character that ships with Kage, one tool does the work: `scripts/avatar/make_character.py` (code in `core/characters/`). Run it with `/Users/wenbo/miniconda3/bin/python3`.
Always use Nano Banana 3 (the user's Gemini key, already in place). Do not switch to another model or GPU service;
if the key or the budget is missing, stop and say so. Never print the key.

## 1. Agree on the look
Turn the user's words into short English looks: age, hair, eyes, face, build, clothes. Offer up to 4 different ones.
Characters are clearly adults, in clothes that cover them. If the user already has a picture, go to step 3.

## 2. Draw, then let the user pick (about US$0.05 each)
```
python scripts/avatar/make_character.py draw ID "look 1" "look 2" ...
```
Show the pictures side by side and ask which one. Do not split before the user has picked: splitting costs ten times
more. A change of mind here is a cheap redraw: use a new ID, finished pictures are kept.
A good picture: front view, arms free of the body, all hair inside the frame, hands empty, mouth closed.
Closed clothes split more cleanly than open coats and jackets.

## 3. Build the picked one (about US$0.5)
```
python scripts/avatar/make_character.py build ID "启动器里显示的名字" artifacts/avatar/ID/picture-N.png
```
If the model returns the wrong number of layers it stops; tell the user before paying again. Finished layers are
never paid for twice, so rerunning after a code fix is free.

## 4. Check
- `artifacts/avatar/ID/check.png`: original on the left, rebuilt on the right (closer up). Look at the neck, eyes,
  shoulders and hair for gaps, stripes and shifts. Fix these in `core/characters/rig.py`, not by splitting again.
- Motions: open `/puppet.html?characters=ID&still` on the `kage-avatar` dev server. In the console, `puppets[0].setState(name)`
  / `.play(name)` / `.speaking = true`, then `step(1)`. Look at every state and action in `src/puppet/motions.json`,
  and at the head turned fully left and right (`shake`): no gap at the ears, no second neck.
- The real frame: `localStorage['kage.avatar'] = 'ID'`, then `/` at 350×550.

## 5. Finish
The launcher lists the character by itself (`public/characters/index.json`). To make it the default, change
`DEFAULT_AVATAR` in `kage-avatar/src/avatar.ts` and the same fallback in `public/console.js`.
Log the cost and what was checked in `docs/worklog/`. Do not edit `motions.json` for one character: it is shared by all.
