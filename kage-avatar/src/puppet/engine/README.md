# Puppet engine

Taken from [NanoLive2D Studio](https://github.com/Return7-T/nano-live2d-studio) (MIT, see `LICENSE`), commit `ca352758f5fc292deae8e3564612df1d5452d144`.

- `webgl2Renderer.ts`: mesh warping, clipping, draw order. Unchanged except the import path and one unused variable.
- `physics.ts`: hair, sleeve and bounce springs. The built-in motions were removed; Kage's are data in `../motions.json`.
- `rig.ts`: types. UI-only types were removed.

The example characters of that project are not included.
