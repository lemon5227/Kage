// The Live2D sample character "Haru": random motions and preset expressions chosen by the backend.
import * as PIXI from 'pixi.js';
import { Live2DModel } from 'pixi-live2d-display';
import type { AvatarView } from './avatar';

const MOTION_COOLDOWN_MS = 4000;
const EXPRESSION_NEUTRAL = 'f05';

// Expose PIXI to window (Required by plugin)
(window as any).PIXI = PIXI;

// Register Ticker
Live2DModel.registerTicker(PIXI.Ticker);

// --- Avatar crop (WebView-level clip, reliable) ---
const CROP_STORAGE_KEY = 'kage.cropBottomPx';
const DEFAULT_CROP_BOTTOM_PX = 190;

function clampInt(v: unknown, min: number, max: number, fallback: number): number {
  const n = typeof v === 'number' ? v : Number(String(v ?? '').trim());
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(max, Math.round(n)));
}

function getCropBottomPx(): number {
  try {
    const raw = localStorage.getItem(CROP_STORAGE_KEY);
    return clampInt(raw, 0, 500, DEFAULT_CROP_BOTTOM_PX);
  } catch {
    return DEFAULT_CROP_BOTTOM_PX;
  }
}

let cropBottomPx = getCropBottomPx();

function applyCrop(canvas: HTMLCanvasElement, px: number) {
  cropBottomPx = clampInt(px, 0, 500, DEFAULT_CROP_BOTTOM_PX);
  // Ensure the canvas covers the whole window so clipping is deterministic.
  canvas.style.position = 'fixed';
  canvas.style.left = '0';
  canvas.style.top = '0';
  canvas.style.width = '100%';
  canvas.style.height = '100%';

  const clip = `inset(0px 0px ${(cropBottomPx / 5.5).toFixed(2)}% 0px)`;
  canvas.style.clipPath = clip;
  // Safari/WebKit
  (canvas.style as any).webkitClipPath = clip;
}

function followCrop(canvas: HTMLCanvasElement) {
  applyCrop(canvas, cropBottomPx);
  // Listen for cross-window updates from the launcher
  try {
    const bc = new BroadcastChannel('kage-settings');
    bc.addEventListener('message', (ev) => {
      const msg = ev.data || {};
      if (msg.type === 'crop' && msg.value != null) applyCrop(canvas, msg.value);
    });
  } catch {
    // BroadcastChannel not available
  }
  window.addEventListener('storage', (e) => {
    if (e.key === CROP_STORAGE_KEY) applyCrop(canvas, getCropBottomPx());
  });
}

export async function startHaru(canvas: HTMLCanvasElement, addLog: (msg: string) => void): Promise<AvatarView> {
  const app = new PIXI.Application({
    view: canvas,
    width: 350,
    height: 550,
    backgroundAlpha: 0,
    resolution: window.devicePixelRatio || 1, // Fix Blurring
    autoDensity: true, // Handle CSS scaling
    resizeTo: window,
    autoStart: true
  });
  followCrop(canvas);
  let isSpeaking = false;
  let lastMotionAt = 0;
  let expressionResetTimer: number | undefined;

  addLog("🔍 检查 Live2D SDK...");
  const cubismLoaded = typeof (window as any).Live2DCubismCore !== 'undefined';
  const pixiLoaded = typeof PIXI !== 'undefined';
  addLog(`  - Live2DCubismCore: ${cubismLoaded ? '✅' : '❌'}`);
  addLog(`  - PIXI: ${pixiLoaded ? '✅' : '❌'}`);

  if (!cubismLoaded) {
    throw new Error("Live2DCubismCore 未加载! 请检查 live2dcubismcore.min.js 是否正确加载");
  }
  if (!pixiLoaded) {
    throw new Error("PIXI 未加载!");
  }

  // 使用相对路径加载模型
  const modelPath = './models/haru/haru_greeter_t03.model3.json';
  addLog(`📦 加载模型: ${modelPath}`);
  
  let model: Live2DModel;
  try {
    model = await Live2DModel.from(modelPath);
    addLog("✅ Model 对象创建成功");
  } catch (modelError: any) {
    addLog(`❌ 模型加载失败: ${modelError}`);
    try {
      const response = await fetch(modelPath, { method: 'HEAD' });
      addLog(`  - 模型文件检查: ${response.status} ${response.statusText}`);
    } catch (fetchError: any) {
      addLog(`  - 无法访问模型文件: ${fetchError}`);
    }
    throw modelError;
  }

  // Put model into a dedicated container so masking is reliable.
  const avatarContainer = new PIXI.Container();
  app.stage.addChild(avatarContainer);
  avatarContainer.addChild(model);
  addLog("✅ Model added to stage");

  // Scale and Position (known-good framing)
  model.scale.set(0.13);
  model.x = -50;
  model.y = -20;

  // Crop is controlled via launcher and applied at the canvas level.

  addLog("✅ Model Loaded and positioned!");

  // --- 5. LipSync Animation Loop ---
  let mouthValue = 0;

  // Debug flag to print API structure once
  let hasLoggedApi = false;

  app.ticker.add((delta) => {
    if (!model || !model.internalModel) return;

    // DEBUG: Check what APIs are available
    if (!hasLoggedApi) {
      console.log("Model Type:", model.constructor.name);
      console.log("Internal Model:", model.internalModel);
      // @ts-ignore
      if (model.internalModel.coreModel) {
        const core = model.internalModel.coreModel;
        console.log("Core Model:", core);
        // @ts-ignore
        if (core._parameterIds) console.log("Core Indices:", core._parameterIds);
        // @ts-ignore
        if (core.parameters) console.log("Core Parameters:", core.parameters);
      }
      // @ts-ignore
      if (model.internalModel.parameters) console.log("High-level Params:", model.internalModel.parameters);

      hasLoggedApi = true;
    }

    if (isSpeaking) {
      const t = Date.now() / 150; // Slower sine wave
      mouthValue = (Math.sin(t) + 1) / 2 * 0.8; // 0 to 0.8
      // DEBUG: Visual Signal (kept inside crop)
      canvas.style.boxShadow = 'inset 0 0 0 4px rgba(255, 60, 60, 0.92)';
    } else {
      mouthValue = Math.max(0, mouthValue - 0.1 * delta);
      canvas.style.boxShadow = 'none';
    }

    // --- UNIVERSAL PARAMETER SETTER ---
    // Try all known ways to set ParamMouthOpenY for Pixi-Live2D v0.4 / Cubism 4

    try {
      const im = model.internalModel;
      const core = im.coreModel;
      const paramId = 'ParamMouthOpenY';

      // Method 1: High Level .parameters (If exists)
      // @ts-ignore
      if (im.parameters && im.parameters.ids) {
        // @ts-ignore
        const idx = im.parameters.ids.indexOf(paramId);
        if (idx >= 0) {
          // @ts-ignore
          im.parameters.values[idx] = mouthValue;
          // Note: Some versions require .setValue(id, val)
        }
      }

      // Method 2: Core Model Index (Standard Cubism 4)
      // @ts-ignore
      if (core && core._parameterIds) {
        // @ts-ignore
        const idx = core._parameterIds.indexOf(paramId);
        if (idx >= 0) {
          // @ts-ignore
          core.setParameterValueByIndex(idx, mouthValue, 1.0);
        }
      }

      // Method 3: Core Model Direct ID (Cubism 2/3 Legacy or Wrapper)
      // @ts-ignore
      if (core && core.setParameterValueById) {
        // @ts-ignore
        core.setParameterValueById(paramId, mouthValue);
      }

    } catch (e) {
      // Suppress errors to avoid console flood
    }
  });

  function setExpression(data: any) {
    model.expression(data.name);
    window.clearTimeout(expressionResetTimer);
    const durationMs = Math.max(0, Number(data.duration || 0) * 1000);
    if (durationMs > 0) {
      expressionResetTimer = window.setTimeout(() => model.expression(EXPRESSION_NEUTRAL), durationMs);
    }
  }

  return {
    onMessage(data) {
      if (data.type === 'state') {
        if (data.state === 'SPEAKING') isSpeaking = true;
        else if (data.state === 'IDLE' || data.state === 'LISTENING') isSpeaking = false;
      } else if (data.type === 'expression') {
        setExpression(data);
      } else if (data.type === 'motion' && Date.now() - lastMotionAt >= MOTION_COOLDOWN_MS) {
        lastMotionAt = Date.now();
        model.motion(data.group, data.index);
      }
    },
  };
}
