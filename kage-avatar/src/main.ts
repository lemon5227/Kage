import './style.css';
import { getCurrentWindow } from '@tauri-apps/api/window';
import { AVATAR_STORAGE_KEY, DEFAULT_AVATAR, chosenAvatar, type AvatarView } from './avatar';
import { caption, handleProactive, initNotices, showTurnReview } from './notices';
import { showOffline, showStatus } from './status';
import { SIZE_STORAGE_KEY, applySize } from './size';

const canvas = document.createElement('canvas');
// CRITICAL: Apply drag region to the canvas itself so clicks on it trigger drag
canvas.setAttribute('data-tauri-drag-region', 'true');
canvas.style.cssText = 'position:fixed;left:0;top:0;width:100%;height:100%;cursor:grab';
// Make canvas focusable so it can receive key events reliably.
canvas.tabIndex = 0;
document.getElementById('app')?.appendChild(canvas);

// Click anywhere on the canvas to drag the window
canvas.addEventListener('mousedown', () => {
  getCurrentWindow().startDragging();
});
canvas.addEventListener('pointerdown', () => canvas.focus());

showOffline();
const resize = () => applySize().catch((error) => console.error('cannot resize the window', error));
resize();

// The console changes the character or its size.
window.addEventListener('storage', (e) => {
  if (e.key === AVATAR_STORAGE_KEY) location.reload();
  if (e.key === SIZE_STORAGE_KEY) resize();
});

// Debug log collector for on-screen display
const debugLogs: string[] = [];
function addLog(msg: string) {
  const timestamp = new Date().toLocaleTimeString();
  const logMsg = `[${timestamp}] ${msg}`;
  console.log(logMsg);
  debugLogs.push(logMsg);
  if (debugLogs.length > 100) {
    debugLogs.shift();
  }
}

function showFatalError(title: string, error: any) {
  console.error(`❌ ${title}:`, error);
  const errorDisplay = document.getElementById('error-display');
  const errorMessage = document.getElementById('error-message');
  if (errorDisplay && errorMessage) {
    let errorText = `${title}\n\n`;
    errorText += `错误详情: ${error?.message || error}\n\n`;
    errorText += `调试日志:\n${debugLogs.slice(-20).join('\n')}\n\n`;
    errorText += `环境信息:\n`;
    errorText += `- URL: ${window.location.href}\n`;
    errorText += `- UserAgent: ${navigator.userAgent}\n`;
    errorText += `- Live2DCubismCore: ${typeof (window as any).Live2DCubismCore !== 'undefined' ? '✅ 已加载' : '❌ 未加载'}\n`;
    errorMessage.textContent = errorText;
    errorDisplay.style.display = 'block';
  }
}

async function main() {
  let name = chosenAvatar();
  addLog(`📦 加载角色: ${name}`);
  try {
    const avatar = name === 'haru'
      ? await (await import('./haru')).startHaru(canvas, addLog)
      : await (await import('./puppet/window')).startPuppet(canvas, name).catch(async (error) => {
        if (name === DEFAULT_AVATAR) throw error;
        name = DEFAULT_AVATAR;                       // a deleted character must not leave an empty window
        return (await import('./puppet/window')).startPuppet(canvas, name);
      });
    addLog('✅ 角色加载完成');
    setupWebSocket(avatar);
  } catch (e) {
    showFatalError('角色加载失败', e);
  }
}

let reconnectTimer: number | undefined;

function setupWebSocket(avatar: AvatarView) {
  if (reconnectTimer) {
    window.clearTimeout(reconnectTimer);
    reconnectTimer = undefined;
  }
  const socket = new WebSocket("ws://127.0.0.1:12345/ws");

  socket.onopen = () => console.log("🔌 Connected to Brain");
  initNotices((payload) => {
    if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify(payload));
  });

  socket.onerror = () => {
    try {
      socket.close();
    } catch (e) {
      console.error('Socket Close Error', e);
    }
  };

  socket.onmessage = (event) => {
    try {
      const data = JSON.parse(event.data);

      showStatus(data);

      // Handle Speaking State
      if (data.type === "state") {
        console.log("State:", data.state, data.dialog_phase || "", data.pending_kind || "");
        try {
          window.dispatchEvent(new CustomEvent('kage:state', {
            detail: {
              state: data.state,
              dialogPhase: data.dialog_phase || '',
              pendingKind: data.pending_kind || '',
            }
          }));
        } catch (e) {
          console.error('State Event Error', e);
        }
      }

      // What Kage hears, word by word, so a wrong word is seen at once
      if (data.type === "hearing") caption(String(data.text || ''));
      if (data.type === "transcription") caption(String(data.text || ''), 2500);

      // Handle Speech Text
      if (data.type === "speech") {
        console.log("Kage Says: " + data.text);
      }

      if (data.type === "proactive") {
        handleProactive(data);
      }

      if (data.type === "turn_review" && data.turn_id) {
        showTurnReview(String(data.turn_id));
      }

      if (data.type === "job") {
        console.log("Job Event:", data.event, data.job);
        try {
          window.dispatchEvent(new CustomEvent('kage:job', {
            detail: {
              event: data.event || '',
              job: data.job || {},
              dialogPhase: data.dialog_phase || '',
              pendingKind: data.pending_kind || '',
            }
          }));
        } catch (e) {
          console.error('Job Event Error', e);
        }
      }

      if (data.type === "audio") {
        console.log("Audio Event:", data.event, data.source || "");
        try {
          window.dispatchEvent(new CustomEvent('kage:audio', {
            detail: {
              event: data.event || '',
              source: data.source || '',
              dialogPhase: data.dialog_phase || '',
              pendingKind: data.pending_kind || '',
              textLen: Number(data.text_len || 0),
            }
          }));
        } catch (e) {
          console.error('Audio Event Error', e);
        }
      }

      avatar.onMessage(data);

    } catch (e) {
      console.error("WS Parse Error", e);
    }
  };

  socket.onclose = () => {
    console.log("Disconnected. Retrying in 3s...");
    showOffline();
    if (reconnectTimer) {
      return;
    }
    reconnectTimer = window.setTimeout(() => {
      reconnectTimer = undefined;
      setupWebSocket(avatar);
    }, 3000);
  };
}

// 启动主函数
main().catch((e) => {
  console.error("未捕获的错误:", e);
  showFatalError("未捕获的启动错误", e);
});
