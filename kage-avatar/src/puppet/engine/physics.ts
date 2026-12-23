import type { PhysicsOutputs, RigParams } from './rig';

interface PendulumSegmentConfig {
  length: number;
  reaction: number;
  damping: number;
  stiffness: number;
  scale: number;
}

interface PendulumNode {
  angle: number;
  vel: number;
  prevAngle: number;
}

/**
 * Multi-segment chained damped pendulum (Live2D Cubism style 2-step & 3-step physics).
 * Each downstream segment inherits delayed angular velocity from its parent segment,
 * producing authentic S-curve flowing hair and soft eye-jelly recoil.
 */
class PendulumChain {
  private configs: PendulumSegmentConfig[];
  private nodes: PendulumNode[];

  constructor(configs: PendulumSegmentConfig[]) {
    this.configs = configs;
    this.nodes = configs.map(() => ({ angle: 0, vel: 0, prevAngle: 0 }));
  }

  public reset(): void {
    for (const n of this.nodes) {
      n.angle = 0;
      n.vel = 0;
      n.prevAngle = 0;
    }
  }

  public step(
    dt: number,
    targetAngle: number,
    impulse: number,
    stiffnessMul = 1,
    dampingMul = 1
  ): number[] {
    const outputs = new Array<number>(this.nodes.length);
    let currentImpulse = impulse;
    let currentTarget = targetAngle;

    for (let i = 0; i < this.nodes.length; i++) {
      const cfg = this.configs[i];
      const node = this.nodes[i];
      node.prevAngle = node.angle;

      const k = (cfg.stiffness * stiffnessMul) / Math.max(0.35, cfg.length);
      const damp = cfg.damping * dampingMul;
      const acc = (currentTarget - node.angle) * k + currentImpulse * cfg.reaction;

      node.vel += acc * dt;
      node.vel *= Math.exp(-damp * dt);
      node.angle += node.vel * dt;

      if (node.angle > 1.4) {
        node.angle = 1.4;
        node.vel *= -0.22;
      } else if (node.angle < -1.4) {
        node.angle = -1.4;
        node.vel *= -0.22;
      }

      const deltaVel = (node.angle - node.prevAngle) / Math.max(0.001, dt);
      currentImpulse = currentImpulse * 0.45 + deltaVel * 0.95;
      currentTarget = node.angle * 0.85 + targetAngle * 0.15;
      outputs[i] = Math.max(-1.3, Math.min(1.3, node.angle * cfg.scale));
    }

    return outputs;
  }
}

export class Live2DPhysicsEngine {
  private hairFrontChain = new PendulumChain([
    { length: 0.78, reaction: 0.95, damping: 6.4, stiffness: 54, scale: 1.0 },
  ]);
  private hairSideChain = new PendulumChain([
    { length: 0.92, reaction: 1.0, damping: 5.5, stiffness: 46, scale: 0.85 },
    { length: 1.25, reaction: 1.18, damping: 4.3, stiffness: 36, scale: 1.15 },
  ]);
  private hairBackChain = new PendulumChain([
    { length: 1.12, reaction: 0.92, damping: 4.9, stiffness: 38, scale: 0.85 },
    { length: 1.45, reaction: 1.12, damping: 3.9, stiffness: 30, scale: 1.18 },
  ]);
  private twinTailLChain = new PendulumChain([
    { length: 1.02, reaction: 1.08, damping: 4.6, stiffness: 42, scale: 0.9 },
    { length: 1.42, reaction: 1.25, damping: 3.5, stiffness: 31, scale: 1.25 },
  ]);
  private twinTailRChain = new PendulumChain([
    { length: 1.06, reaction: 1.05, damping: 4.4, stiffness: 40, scale: 0.9 },
    { length: 1.46, reaction: 1.22, damping: 3.4, stiffness: 29, scale: 1.25 },
  ]);
  private ahogeChain = new PendulumChain([
    { length: 0.62, reaction: 1.5, damping: 3.5, stiffness: 72, scale: 1.2 },
  ]);
  private accessoryChain = new PendulumChain([
    { length: 0.9, reaction: 1.2, damping: 4.2, stiffness: 52, scale: 1.05 },
  ]);
  private eyeJellyXChain = new PendulumChain([
    { length: 0.52, reaction: 1.4, damping: 4.2, stiffness: 96, scale: 1.0 },
  ]);
  private eyeJellyYChain = new PendulumChain([
    { length: 0.52, reaction: 1.48, damping: 4.0, stiffness: 98, scale: 1.0 },
  ]);
  private lashWiggleChain = new PendulumChain([
    { length: 0.44, reaction: 1.5, damping: 5.8, stiffness: 120, scale: 1.0 },
  ]);
  private armLChain = new PendulumChain([
    { length: 1.18, reaction: 0.85, damping: 5.2, stiffness: 28, scale: 0.88 },
  ]);
  private armRChain = new PendulumChain([
    { length: 1.24, reaction: 0.82, damping: 5.0, stiffness: 26, scale: 0.88 },
  ]);

  private bust = { offsetX: 0, velX: 0, offsetY: 0, velY: 0 };
  private bounce = { offsetY: 0, velY: 0 };

  private prevAngleX = 0;
  private prevAngleY = 0;
  private prevAngleZ = 0;
  private prevBodyX = 0;
  private prevBodyZ = 0;
  private prevBodyPosY = 0;
  private prevBreath = 0.25;
  private prevGazeX = 0;
  private prevGazeY = 0;
  private prevEyeOpen = 1;
  private windPhase = 0;

  public reset(): void {
    this.hairFrontChain.reset();
    this.hairSideChain.reset();
    this.hairBackChain.reset();
    this.twinTailLChain.reset();
    this.twinTailRChain.reset();
    this.ahogeChain.reset();
    this.accessoryChain.reset();
    this.eyeJellyXChain.reset();
    this.eyeJellyYChain.reset();
    this.lashWiggleChain.reset();
    this.armLChain.reset();
    this.armRChain.reset();
    this.bust = { offsetX: 0, velX: 0, offsetY: 0, velY: 0 };
    this.bounce = { offsetY: 0, velY: 0 };
  }

  public triggerBounce(strength = 1.0): void {
    this.bounce.velY = -1.78 * strength;
    this.bust.velY = 0.85 * strength;
  }

  public step(params: RigParams, dtRaw: number, enabled: boolean): PhysicsOutputs {
    const dt = Math.min(Math.max(dtRaw, 0.001), 0.04);

    // Click bounce spring always runs smoothly
    {
      const acc = -170 * this.bounce.offsetY - 14.5 * this.bounce.velY;
      this.bounce.velY += acc * dt;
      this.bounce.offsetY += this.bounce.velY * dt;
      if (Math.abs(this.bounce.offsetY) < 0.0005 && Math.abs(this.bounce.velY) < 0.001) {
        this.bounce.offsetY = 0;
        this.bounce.velY = 0;
      }
    }

    const velX = (params.angleX - this.prevAngleX) / dt;
    const velY = (params.angleY - this.prevAngleY) / dt;
    const velZ = (params.angleZ - this.prevAngleZ) / dt;
    const velBodyX = (params.bodyAngleX - this.prevBodyX) / dt;
    const velBodyZ = (params.bodyAngleZ - this.prevBodyZ) / dt;
    const velBodyPosY = ((params.bodyPosY ?? 0) - this.prevBodyPosY) / dt;
    const velBreath = (params.breath - this.prevBreath) / dt;
    const velGazeX = (params.eyeBallX - this.prevGazeX) / dt;
    const velGazeY = (params.eyeBallY - this.prevGazeY) / dt;
    const avgEyeOpen = (params.eyeLOpen + params.eyeROpen) * 0.5;
    const velEyeOpen = (avgEyeOpen - this.prevEyeOpen) / dt;

    this.prevAngleX = params.angleX;
    this.prevAngleY = params.angleY;
    this.prevAngleZ = params.angleZ;
    this.prevBodyX = params.bodyAngleX;
    this.prevBodyZ = params.bodyAngleZ;
    this.prevBodyPosY = params.bodyPosY ?? 0;
    this.prevBreath = params.breath;
    this.prevGazeX = params.eyeBallX;
    this.prevGazeY = params.eyeBallY;
    this.prevEyeOpen = avgEyeOpen;

    if (!enabled || params.physicsStrength <= 0.001) {
      return {
        hairFront: 0,
        hairSide1: 0,
        hairSide2: 0,
        hairBack1: 0,
        hairBack2: 0,
        twinTailL1: 0,
        twinTailL2: 0,
        twinTailR1: 0,
        twinTailR2: 0,
        ahoge: 0,
        accessory: 0,
        eyeJellyX: 0,
        eyeJellyY: 0,
        lashWiggle: 0,
        bustOffsetX: 0,
        bustOffsetY: 0,
        armL: 0,
        armR: 0,
        bounceOffsetY: this.bounce.offsetY,
        bounceVelY: this.bounce.velY,
        windPhase: this.windPhase,
      };
    }

    this.windPhase += dt * (1.85 + params.wind * 1.4);
    const gustA =
      params.wind * (0.28 * Math.sin(this.windPhase) + 0.14 * Math.sin(this.windPhase * 2.3 + 0.7));
    const gustB =
      params.wind *
      (0.28 * Math.sin(this.windPhase * 0.93 + 0.5) + 0.14 * Math.sin(this.windPhase * 2.1 + 1.5));

    const strength = params.physicsStrength;
    const stiff = params.hairStiffness;
    const damp = params.airDamping;
    const jellyMul = params.eyeJellyStrength * strength;

    const gravityTilt = (-params.angleZ / 30) * 0.58;
    const headInertia = (-velX * 0.014 - velZ * 0.018 - velBodyX * 0.025) * strength;
    const bounceImpulse = (-this.bounce.velY * 0.55 + velBodyPosY * 0.24) * strength;

    const [hairFront] = this.hairFrontChain.step(
      dt,
      gravityTilt * 0.52 + gustA * 0.25 * strength,
      headInertia * 0.55,
      stiff,
      damp
    );
    const [hairSide1, hairSide2] = this.hairSideChain.step(
      dt,
      gravityTilt * 0.88 + gustA * 0.36 * strength,
      headInertia * 0.85 + bounceImpulse * 0.25,
      stiff,
      damp
    );
    const [hairBack1, hairBack2] = this.hairBackChain.step(
      dt,
      gravityTilt * 0.82 + gustB * 0.32 * strength,
      headInertia * 0.72 + bounceImpulse * 0.2,
      stiff,
      damp
    );
    const [twinTailL1, twinTailL2] = this.twinTailLChain.step(
      dt,
      gravityTilt + gustA * 0.45 * strength,
      headInertia * 1.0 + bounceImpulse * 0.4,
      stiff,
      damp
    );
    const [twinTailR1, twinTailR2] = this.twinTailRChain.step(
      dt,
      gravityTilt + gustB * 0.45 * strength,
      headInertia * 0.96 - bounceImpulse * 0.4,
      stiff,
      damp
    );
    const [ahoge] = this.ahogeChain.step(
      dt,
      gravityTilt * 0.7 + gustA * 0.42 * strength,
      headInertia * 1.25 - velY * 0.014 * strength + bounceImpulse * 0.65,
      stiff,
      damp
    );
    const [accessory] = this.accessoryChain.step(
      dt,
      gravityTilt * 0.75 + gustB * 0.38 * strength,
      headInertia * 0.9 + bounceImpulse * 0.45,
      stiff,
      damp
    );

    // Eye Jelly & Eyelash Micro-Wiggle Physics
    const [eyeJellyX] = this.eyeJellyXChain.step(
      dt,
      0,
      (velGazeX * 0.24 + velX * 0.008) * jellyMul,
      1,
      1
    );
    const [eyeJellyY] = this.eyeJellyYChain.step(
      dt,
      0,
      (-velGazeY * 0.24 + velEyeOpen * 0.36 - velY * 0.008) * jellyMul,
      1,
      1
    );
    const [lashWiggle] = this.lashWiggleChain.step(dt, 0, velEyeOpen * 0.28 * jellyMul, 1, 1);

    // Relaxed hanging arm pendulums driven by breathing lift, torso sway & hop impulse
    const armGravity = (-params.bodyAngleZ / 12) * 0.24;
    const armTorsoImpulse = (-velBodyX * 0.032 - velBodyZ * 0.024) * strength;
    const armBreathLag = (velBreath * 0.26 + velBodyPosY * 0.22 - this.bounce.velY * 0.42) * strength;
    const [armL] = this.armLChain.step(dt, armGravity, armTorsoImpulse - armBreathLag, stiff * 0.9, damp);
    const [armR] = this.armRChain.step(dt, armGravity, armTorsoImpulse + armBreathLag, stiff * 0.88, damp);

    // Torso / bust elastic spring with subtle thoracic breathing buoyancy
    {
      const targetY = (this.bounce.velY * 0.08 + velY * 0.0005 + params.breath * 0.032) * strength;
      const targetX = (-velBodyX * 0.0022 - velX * 0.0005) * strength;
      const accY = 125 * (targetY - this.bust.offsetY) - 9.5 * this.bust.velY;
      const accX = 125 * (targetX - this.bust.offsetX) - 9.5 * this.bust.velX;
      this.bust.velY += accY * dt;
      this.bust.offsetY += this.bust.velY * dt;
      this.bust.velX += accX * dt;
      this.bust.offsetX += this.bust.velX * dt;
    }

    return {
      hairFront,
      hairSide1,
      hairSide2,
      hairBack1,
      hairBack2,
      twinTailL1,
      twinTailL2,
      twinTailR1,
      twinTailR2,
      ahoge,
      accessory,
      eyeJellyX,
      eyeJellyY,
      lashWiggle,
      bustOffsetX: this.bust.offsetX,
      bustOffsetY: this.bust.offsetY,
      armL,
      armR,
      bounceOffsetY: this.bounce.offsetY,
      bounceVelY: this.bounce.velY,
      windPhase: this.windPhase,
    };
  }
}
