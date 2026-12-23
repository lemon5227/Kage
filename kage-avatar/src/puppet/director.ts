// Turns what Kage really does (server messages, the user's verdict) into motions. Nothing here is random.
// Celebration needs evidence: a 👍, files that were really written, or a verified skill being enabled.
export interface Stage {
  setState(name: string): void;
  play(name: string): void;
  speaking: boolean;
}

const READING = /^(web_fetch|smart_search|search|tavily_search|tinyfish_search|opencli_read|doc_read|fs_preview|fs_search|memory_search|skills_(read|list|find_remote)|find_skills|shortcuts_(list|view)|system_capabilities|get_time|take_screenshot)$/;
const WAIT_AFTER_MS = 15_000;
const SLEEP_AFTER_MS = 5 * 60_000;
const TOOL_SHOWN_MS = 900; // a fast tool still gets a visible motion

export class Director {
  private timer: number | undefined;
  private thinking = false;
  private confirming = false;
  private toolSince = 0;

  constructor(private stage: Stage) {}

  verdict(value: string): void {
    this.stage.play(value === 'up' ? 'celebrate' : 'sorry');
  }

  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  handle(message: any): void {
    if (message.type === 'state') this.state(String(message.state), String(message.pending_kind || ''));
    else if (message.type === 'tool') this.tool(String(message.phase), String(message.name || ''));
    else if (message.type === 'turn_review') this.review(String(message.turn_id || ''), message.auto_check || {});
    else if (message.type === 'proactive') this.proactive(String(message.event), String(message.notification?.type || ''));
    else if (message.type === 'expression' && message.name === 'f02') this.stage.play('surprised');
  }

  private state(state: string, pending: string): void {
    this.thinking = state === 'THINKING';
    this.stage.speaking = state === 'SPEAKING';
    if (state === 'THINKING') this.show('think', 'wait', WAIT_AFTER_MS);
    else if (state === 'LISTENING') this.show('listen');
    else this.show('idle', state === 'IDLE' ? 'sleep' : undefined, SLEEP_AFTER_MS);
    const confirming = pending.startsWith('confirm_');
    if (confirming && !this.confirming) this.stage.play('confirm');
    this.confirming = confirming;
  }

  private tool(phase: string, name: string): void {
    if (!this.thinking) return;
    if (phase === 'start') {
      this.toolSince = Date.now();
      this.show(READING.test(name) ? 'read' : 'work', 'wait', WAIT_AFTER_MS);
    } else {
      this.later(Math.max(0, TOOL_SHOWN_MS - (Date.now() - this.toolSince)), () => this.show('think', 'wait', WAIT_AFTER_MS));
    }
  }

  private review(turnId: string, check: { all_tools_ok?: boolean; wrote_files?: string[] }): void {
    if (!check.all_tools_ok) this.stage.play('sorry');
    else if (turnId.endsWith('-teacher')) this.stage.play('learned');
    else this.stage.play(check.wrote_files?.length ? 'celebrate' : 'nod');
  }

  private proactive(event: string, kind: string): void {
    if (event === 'experience_used') this.stage.play('recall');
    else if (event === 'teacher_started' || event === 'teaching_started') this.stage.play('study');
    else if (event === 'skill_adopted') this.stage.play('celebrate');
    else if (event === 'teacher_failed' || event === 'skill_adoption_failed') this.stage.play('sorry');
    else if (event === 'heartbeat') this.stage.play(kind === 'help_request' || kind === 'adoption_confirm' ? 'confirm' : 'nod');
  }

  /** Show a state now and, if nothing else happens for `ms`, the next one. */
  private show(name: string, next?: string, ms = 0): void {
    this.stage.setState(name);
    this.later(ms, next ? () => this.stage.setState(next) : undefined);
  }

  private later(ms: number, run?: () => void): void {
    clearTimeout(this.timer);
    this.timer = run ? (setTimeout(run, ms) as unknown as number) : undefined;
  }
}
