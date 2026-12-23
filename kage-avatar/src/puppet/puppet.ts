// One animated character: layered images (rig.json) + the shared motions (motions.json).
// Layers, bottom to top: idle life (breath, glances, blinks) -> state loop -> one action -> speech.
import { Live2DPhysicsEngine } from './engine/physics';
import type { AvatarModel, PhysicsOutputs, RigParams } from './engine/rig';
import { Live2DWebGL2Renderer, type RenderOptions } from './engine/webgl2Renderer';
import library from './motions.json';

type Key = [number, number];
interface Motion {
  label: string;
  duration: number;
  tracks: Partial<Record<keyof RigParams, Key[]>>;
  bounce?: number;
  needs?: string[];
  fallback?: string;
}
interface Layer { motion: Motion; loop: boolean; time: number; weight: number; leaving: boolean }

export const STATES = library.states as unknown as Record<string, Motion>;
export const ACTIONS = library.actions as unknown as Record<string, Motion>;

const REST: RigParams = {
  angleX: 0, angleY: 0, angleZ: 0, bodyAngleX: 0, bodyAngleY: 0, bodyAngleZ: 0, bodyPosY: 0, armL: 0, armR: 0, breath: 0.25,
  eyeLOpen: 1, eyeROpen: 1, eyeLSmile: 0, eyeRSmile: 0, eyeBallX: 0, eyeBallY: 0, eyeSparkle: 0.35,
  browLY: 0, browRY: 0, browLAngle: 0, browRAngle: 0, browLForm: 0, browRForm: 0,
  mouthOpenY: 0, mouthForm: 0.25, mouthFunnel: 0, mouthPucker: 0, mouthX: 0, cheekPuff: 0, cheekBlush: 0.08,
  physicsStrength: 1.08, hairStiffness: 0.94, airDamping: 0.72, eyeJellyStrength: 1.28, wind: 0.28,
};
const RENDER: RenderOptions = {
  showMesh: false, highlightedPartId: null, bangsShadow: true, eyeThroughBangs: true,
};
const FADE_SEC = 0.25;
const BLINK_SEC = 0.2;
const GAZE_MAX = 0.35;

export function sample(keys: Key[], t: number): number {
  if (t <= keys[0][0]) return keys[0][1];
  for (let i = 1; i < keys.length; i++) {
    const [t1, v1] = keys[i];
    if (t <= t1) {
      const [t0, v0] = keys[i - 1];
      const x = (t - t0) / Math.max(1e-6, t1 - t0);
      return v0 + (v1 - v0) * x * x * (3 - 2 * x);
    }
  }
  return keys[keys.length - 1][1];
}

export class Puppet {
  private renderer: Live2DWebGL2Renderer;
  private physics = new Live2DPhysicsEngine();
  private model: AvatarModel | null = null;
  private roles = new Set<string>();
  private layers: Layer[] = [];
  private clock = 0;
  private nextBlink = 2;
  private blinkAt = -1;
  private nextGlance = 1.5;
  private glance = { x: 0, y: 0, toX: 0, toY: 0 };
  private mouth = 0;
  private stateName = '';
  speaking = false;
  look: { x: number; y: number } | null = null; // -1..1, e.g. the mouse; null = glance around
  options: RenderOptions = { ...RENDER };
  zoom = 1;

  // `random` is a parameter so that a recording can be repeated exactly.
  constructor(private canvas: HTMLCanvasElement, private random: () => number = Math.random) {
    this.renderer = new Live2DWebGL2Renderer(canvas);
    // The system takes the canvas away when the GPU is short of memory, and only gives it back if asked to.
    canvas.addEventListener('webglcontextlost', (event) => event.preventDefault());
    canvas.addEventListener('webglcontextrestored', () => {
      this.renderer = new Live2DWebGL2Renderer(canvas);
      if (this.model) this.renderer.syncModel(this.model);
    });
  }

  async load(rigUrl: string): Promise<void> {
    const response = await fetch(rigUrl);
    if (!response.ok) throw new Error(`cannot load ${rigUrl}: ${response.status}`);
    const model = (await response.json()) as AvatarModel;
    const base = new URL(rigUrl, window.location.href);
    for (const part of model.parts) part.imageUrl = new URL(part.imageUrl, base).href;
    // Not image.decode(): it never settles while the page is not painting (hidden window).
    await Promise.all(model.parts.map((part) => new Promise<void>((resolve, reject) => {
      const image = new Image();
      image.crossOrigin = 'anonymous';
      image.onload = () => resolve();
      image.onerror = () => reject(new Error(`cannot load ${part.imageUrl}`));
      image.src = part.imageUrl;
    })));
    this.model = model;
    this.roles = new Set(model.parts.map((p) => p.role));
    this.renderer.syncModel(model);
    this.physics.reset();
    this.layers = [];
    this.stateName = '';
    this.setState('idle');
  }

  setState(name: string): void {
    const motion = this.pick(STATES, name);
    if (!motion || name === this.stateName) return;
    this.stateName = name;
    for (const layer of this.layers) if (layer.loop) layer.leaving = true;
    this.layers.unshift({ motion, loop: true, time: 0, weight: 0, leaving: false });
  }

  play(name: string): void {
    const motion = this.pick(ACTIONS, name);
    if (!motion) return;
    for (const layer of this.layers) if (!layer.loop) layer.leaving = true;
    this.layers.push({ motion, loop: false, time: 0, weight: 0, leaving: false });
    if (motion.bounce) this.physics.triggerBounce(motion.bounce);
  }

  private pick(set: Record<string, Motion>, name: string): Motion | undefined {
    const motion = set[name];
    if (motion?.needs?.some((role) => !this.roles.has(role))) return motion.fallback ? set[motion.fallback] : undefined;
    return motion;
  }

  frame(dt: number, width: number, height: number, dpr = window.devicePixelRatio || 1): void {
    if (!this.model) return;
    // Few frames (a busy Mac) must not slow the motions down: catch up in small steps, draw once.
    const total = Math.min(dt, 1);
    const steps = Math.max(1, Math.ceil(total / 0.034));
    let params!: RigParams;
    let springs!: PhysicsOutputs;
    for (let i = 0; i < steps; i++) {
      this.clock += total / steps;
      params = this.pose(total / steps);
      springs = this.physics.step(params, total / steps, true);
    }
    this.renderer.resize(width, height, dpr);
    this.renderer.render(this.model, params, springs, { panX: 0, panY: 0, zoom: this.zoom }, this.options);
  }

  private pose(dt: number): RigParams {
    const p: RigParams = { ...REST };
    p.breath = 0.5 + 0.5 * Math.sin(this.clock * 1.7);

    if (this.clock > this.nextGlance) {
      this.glance.toX = (this.random() - 0.5) * 0.7;
      this.glance.toY = (this.random() - 0.5) * 0.35;
      this.nextGlance = this.clock + 0.8 + this.random() * 2.6;
    }
    const target = this.look ?? { x: this.glance.toX, y: this.glance.toY };
    const ease = 1 - Math.exp(-dt * (this.look ? 9 : 26)); // eyes jump, then hold
    this.glance.x += (target.x - this.glance.x) * ease;
    this.glance.y += (target.y - this.glance.y) * ease;
    p.eyeBallX = this.glance.x;
    p.eyeBallY = this.glance.y;
    if (this.look) { p.angleX = this.glance.x * 12; p.angleY = this.glance.y * 14; }

    for (const layer of this.layers) {
      layer.time += dt;
      const { duration, tracks } = layer.motion;
      if (!layer.loop && layer.time > duration - FADE_SEC) layer.leaving = true;
      layer.weight = Math.max(0, Math.min(1, layer.weight + (layer.leaving ? -dt : dt) / FADE_SEC));
      const t = layer.loop ? layer.time % duration : Math.min(layer.time, duration);
      for (const [name, keys] of Object.entries(tracks) as Array<[keyof RigParams, Key[]]>) {
        p[name] += (sample(keys, t) - p[name]) * layer.weight;
      }
    }
    this.layers = this.layers.filter((l) => l.weight > 0 || !l.leaving);

    if (this.clock > this.nextBlink) {
      this.blinkAt = this.clock;
      this.nextBlink = this.clock + (this.random() < 0.15 ? 0.35 : 2 + this.random() * 3.5);
    }
    if (this.blinkAt >= 0) {
      const t = (this.clock - this.blinkAt) / BLINK_SEC;
      if (t >= 1) this.blinkAt = -1;
      else {
        const open = t < 0.35 ? 1 - t / 0.35 : t < 0.5 ? 0 : (t - 0.5) / 0.5;
        p.eyeLOpen *= open;
        p.eyeROpen *= open;
      }
    }

    const voice = this.speaking ? 0.15 + 0.6 * Math.abs(Math.sin(this.clock * 9) * Math.cos(this.clock * 3.1)) : 0;
    this.mouth += (voice - this.mouth) * (1 - Math.exp(-dt * 22));
    p.mouthOpenY = Math.max(p.mouthOpenY, this.mouth);
    // The irises never reach the corner of the eye: a sideways stare with much white showing is frightening.
    p.eyeBallX = GAZE_MAX * Math.tanh(p.eyeBallX / GAZE_MAX);
    p.eyeBallY = GAZE_MAX * Math.tanh(p.eyeBallY / GAZE_MAX);
    return p;
  }

  /** An action, speech or a state change is on screen: worth the full frame rate. */
  get busy(): boolean { return this.speaking || this.layers.some((l) => !l.loop || l.leaving); }

  get canvasElement(): HTMLCanvasElement { return this.canvas; }
}
