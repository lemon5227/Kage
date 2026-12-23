/* The console: the character and the start button on the left, everything to choose on the right. */
const BACKEND = 'http://127.0.0.1:12345';
const API_URL = BACKEND + '/api';
const DEFAULT_AVATAR = 'onee';
const HARU = { id: 'haru', label: 'Haru', note: 'Live2D 官方示例' };
const VOICES = {
  'zh-CN-XiaoxiaoNeural': ['晓晓', '温柔的女声'],
  'zh-CN-XiaoyiNeural': ['晓伊', '活泼的女声'],
  'zh-CN-YunxiNeural': ['云希', '年轻的男声'],
};
const TRAITS = {
  气质: ['成熟', '知性', '温柔', '冷淡', '开朗', '神秘'],
  性别: ['女性', '男性'],
  头发: ['黑色长直发', '棕色大波浪', '银色短发', '金色长发', '深红色低马尾', '黑色短发'],
  眼睛: ['紫色眼睛', '琥珀色眼睛', '蓝色眼睛', '绿色眼睛', '红色眼睛'],
  衣服: ['高领毛衣', '白衬衫配长裙', '西装', '和服', '针织开衫', '风衣'],
};
const SINGLE = new Set(['性别', '头发', '眼睛']);

const qs = (id) => document.getElementById(id);
const show = (id, on) => { qs(id).hidden = !on; };
const usd = (usd) => '$' + usd.toFixed(2);
const size = (bytes) => (bytes >= 1e9 ? (bytes / 1e9).toFixed(1) + ' GB' : Math.max(1, Math.round(bytes / 1e6)) + ' MB');
function make(tag, props = {}, ...children) {
  const el = Object.assign(document.createElement(tag), props);
  el.append(...children);
  return el;
}

/* -- backend and desktop shell -- */

async function fetchJson(path, options = {}, attempts = 1) {
  for (let i = 1; ; i++) {
    const abort = new AbortController();
    const timer = setTimeout(() => abort.abort(), 15000);
    try {
      const reply = await fetch(API_URL + path, { ...options, signal: abort.signal });
      const body = await reply.json().catch(() => ({}));
      if (!reply.ok) throw Object.assign(new Error(body.error || `HTTP ${reply.status}`), { answered: true });
      return body;
    } catch (error) {
      if (error.answered || i >= attempts) throw error;
      await new Promise((resolve) => setTimeout(resolve, 400));
    } finally {
      clearTimeout(timer);
    }
  }
}
const post = (path, body = {}) => fetchJson(path, {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
});
const reason = (error) => (error.answered ? error.message : 'Kage 的后台没有回应，稍等几秒再试');

const shell = window.__TAURI__;
const invoke = (command) => (shell?.core ? shell.core.invoke(command) : Promise.resolve());

function ask({ title, text = '', yes, value }) {
  qs('ask-title').textContent = title;
  qs('ask-text').textContent = text;
  qs('ask-yes').textContent = yes;
  show('ask-input', value !== undefined);
  qs('ask-input').value = value ?? '';
  const dialog = qs('ask');
  dialog.returnValue = 'no';
  dialog.showModal();
  return new Promise((resolve) => {
    dialog.addEventListener('close', () => {
      const ok = dialog.returnValue === 'yes';
      resolve(value === undefined ? ok : ok && qs('ask-input').value.trim());
    }, { once: true });
  });
}
qs('ask-input').addEventListener('keydown', (e) => { if (e.key === 'Enter') qs('ask').close('yes'); });

/* -- pages -- */

const PAGES = { characters: loadCharacters, models: loadModels, voice: loadVoices, logs: () => { qs('log').scrollTop = qs('log').scrollHeight; }, lab: null, make: null };
function openPage(page) {
  if (!(page in PAGES)) page = 'characters';
  for (const section of document.querySelectorAll('.page')) section.hidden = section.id !== 'page-' + page;
  const tab = page === 'make' ? 'characters' : page;
  for (const button of document.querySelectorAll('.tabs button')) button.setAttribute('aria-selected', button.dataset.page === tab);
  if (location.hash !== '#' + page) history.replaceState(null, '', '#' + page);
  PAGES[page]?.();
}
for (const button of document.querySelectorAll('.tabs button')) button.addEventListener('click', () => openPage(button.dataset.page));
addEventListener('hashchange', () => openPage(location.hash.slice(1)));

/* -- characters -- */

let shipped = [];        // in the app
let made = [];           // by the user, from the backend
let budget = null;
let stageShows = null;

const chosen = () => { try { return localStorage.getItem('kage.avatar') || DEFAULT_AVATAR; } catch { return DEFAULT_AVATAR; } };
const allCharacters = () => [
  ...made.filter((c) => c.status === 'ready').map((c) => ({ ...c, portrait: `${API_URL}/characters/${c.id}/rig/portrait.png`, note: '你做的' })),
  ...shipped.map((c) => {
    const [label, note] = c.label.split(' · ');
    return { id: c.id, label, note, portrait: `characters/${c.id}/portrait.png` };
  }),
  HARU,
];

function choose(id) {
  try { localStorage.setItem('kage.avatar', id); } catch { /* private window */ }   // the character's window listens to this
  renderCharacters();
}

function showOnStage() {
  const id = chosen();
  qs('name').textContent = allCharacters().find((c) => c.id === id)?.label ?? 'Kage';
  if (stageShows === id) return;
  stageShows = id;
  show('motions-box', false);
  show('stage', id !== 'haru');
  show('stage-empty', id === 'haru');
  qs('stage-empty').textContent = 'Haru 在这里没有预览，启动后在桌面上看她。';
  if (id !== 'haru') qs('stage').src = `stage.html?character=${encodeURIComponent(id)}`;
}
const act = (message) => qs('stage').contentWindow?.postMessage(message, '*');

addEventListener('message', ({ source, data }) => {
  if (source !== qs('stage').contentWindow || data?.from !== 'kage-stage' || data.character !== stageShows) return;
  if (data.note) return log('角色画面：' + data.note);
  if (data.failed) {
    show('stage', false);
    show('stage-empty', true);
    qs('stage-empty').textContent = '这个角色现在打不开，换一个试试。';
    stageShows = null;
    log('角色打不开：' + data.failed, true);
    return;
  }
  log(`角色画面：准备好了，${qs('stage').clientWidth}×${qs('stage').clientHeight}`);
  qs('motions').replaceChildren(...data.actions.map(({ name, label }) => make('button', { type: 'button', textContent: label, onclick: () => act({ play: name }) })));
  show('motions-box', true);
  act({ state: launch?.status === 'working' ? 'think' : 'idle' });
});

function renderCharacters() {
  const current = chosen();
  const cards = allCharacters().map((c) => {
    const portrait = make('div', { className: 'portrait' });
    portrait.append(c.portrait ? make('img', { src: c.portrait, alt: '', loading: 'lazy' }) : make('span', { className: 'quiet', textContent: '没有缩略图' }));
    const card = make('button', { type: 'button', onclick: () => choose(c.id) }, portrait, make('b', { textContent: c.label }), make('small', { textContent: c.note ?? '' }));
    card.setAttribute('aria-pressed', c.id === current);
    return card;
  });
  const STATUS = { drawing: '正在画图', picking: '等你挑图', splitting: '正在制作', failed: '出错了，点开看看', stopped: '做到一半' };
  const unfinished = made.filter((c) => c.status !== 'ready').map((c) => {
    const portrait = make('div', { className: 'portrait' });
    const picture = c.picked || c.pictures[0];
    portrait.append(picture ? make('img', { src: `${API_URL}/characters/${c.id}/${picture}`, alt: '' }) : make('span', { textContent: STATUS[c.status] }));
    return make('button', { type: 'button', onclick: () => openMaking(c.id) }, portrait, make('b', { textContent: c.label }), make('small', { textContent: STATUS[c.status] ?? '' }));
  });
  const fresh = make('button', { type: 'button', className: 'new', onclick: () => openMaking(null) },
    make('div', { className: 'portrait' }, make('span', { textContent: '做一个新角色' })), make('b', { textContent: '按你的描述画' }), make('small', { textContent: budget ? `约 ${usd(4 * budget.picture_usd + budget.split_usd)}` : '' }));
  qs('cast').replaceChildren(...unfinished, ...cards, fresh);
  show('owned', made.some((c) => c.id === current && c.status === 'ready'));
  show('crop-box', current === 'haru');
  showOnStage();
}

async function loadCharacters() {
  if (!shipped.length) shipped = await fetch('characters/index.json').then((r) => r.json()).catch(() => []);
  try {
    ({ characters: made, budget } = await fetchJson('/characters'));
    const id = chosen();
    if (id.startsWith('my-') && !made.some((c) => c.id === id && c.status === 'ready')) return choose(DEFAULT_AVATAR);
  } catch { /* the backend is still starting: the shipped characters are enough for now */ }
  renderCharacters();
}

async function removeCharacter(id, label) {
  if (!await ask({ title: `删除“${label}”？`, text: '角色和画过的图会一起移到废纸篓。', yes: '删除' })) return false;
  try {
    await fetchJson('/characters/' + id, { method: 'DELETE' });
  } catch (error) {
    await ask({ title: '没有删掉', text: reason(error), yes: '知道了' });
    return false;
  }
  await loadCharacters();
  return true;
}
qs('delete').addEventListener('click', () => removeCharacter(chosen(), qs('name').textContent));
qs('rename').addEventListener('click', async () => {
  const label = await ask({ title: '改名', yes: '保存', value: qs('name').textContent });
  if (label) await post(`/characters/${chosen()}/rename`, { label }).then(loadCharacters, (e) => log(reason(e), true));
});

/* -- making a character -- */

let making = null;       // the character on the bench; null = a new one
let pick = null;
let makingTimer = null;
const traits = new Map();

for (const [group, options] of Object.entries(TRAITS)) {
  const chips = make('div', { className: 'chips' });
  for (const option of options) {
    const chip = make('button', { type: 'button', textContent: option });
    chip.setAttribute('aria-pressed', false);
    chip.addEventListener('click', () => {
      const on = !traits.has(option);
      if (on && SINGLE.has(group)) for (const other of chips.children) { traits.delete(other.textContent); other.setAttribute('aria-pressed', false); }
      if (on) traits.set(option, group); else traits.delete(option);
      chip.setAttribute('aria-pressed', on);
    });
    chips.append(chip);
  }
  qs('traits').append(make('span', { className: 'quiet', textContent: group }), chips);
}

function openMaking(id) {
  making = made.find((c) => c.id === id) ?? null;
  pick = making?.picked ?? null;
  renderMaking();
  openPage('make');
  if (making) pollMaking();
  else fetchJson('/characters', {}, 3).then((reply) => { ({ characters: made, budget } = reply); if (!making) renderMaking(); }, (e) => problem(reason(e)));
}
function problem(text) {
  qs('make-problem').textContent = text || '';
  show('make-problem', !!text);
}

function renderMaking() {
  const status = making?.status ?? 'new';
  const assembling = !!making?.picked && status !== 'picking';
  const failedBeforePictures = making && !making.picked && !making.pictures.length && ['failed', 'stopped'].includes(status);
  const step = !making || failedBeforePictures ? 0 : assembling ? 2 : 1;
  [...qs('steps').children].forEach((li, i) => (i === step ? li.setAttribute('aria-current', 'step') : li.removeAttribute('aria-current')));
  problem(making?.error);
  show('make-key', step === 0 && budget?.has_key === false);
  show('make-describe', step === 0 && budget?.has_key !== false);
  show('make-pick', step === 1);
  show('make-assembly', step === 2);

  if (step === 0) {
    if (failedBeforePictures && !qs('look').value) { qs('look').value = making.look; qs('label').value = making.label; }
    renderCost();
  }
  if (step === 1) {
    const drawing = status === 'drawing';
    qs('takes').replaceChildren(...making.pictures.map((name, i) => {
      const button = make('button', { type: 'button', ariaLabel: `第 ${i + 1} 张`, onclick: () => { pick = name; renderMaking(); } },
        make('img', { src: `${API_URL}/characters/${making.id}/${name}`, alt: '' }));
      button.setAttribute('aria-pressed', name === pick);
      return button;
    }), ...(drawing ? Array.from({ length: making.count - making.pictures.length }, () => make('div', { className: 'waiting' })) : []));
    qs('build').disabled = drawing || !pick;
    qs('again').disabled = drawing;
    const short = budget && budget.left_usd < budget.split_usd;
    qs('pick-note').textContent = drawing ? '正在画，一般一分钟以内。可以先去别的页面，不影响。'
      : short ? `制作约需 ${usd(budget.split_usd)}，余额只剩 ${usd(budget.left_usd)}。图会留着，以后可以接着做。`
        : `制作约 ${usd(budget?.split_usd ?? 0.5)}，要几分钟。选手臂和身体分得开、头发完整的图，动起来最自然。`;
  }
  if (step === 2) {
    const working = status === 'splitting';
    const picture = `${API_URL}/characters/${making.id}/${making.picked}`;
    if (qs('assembly-picture').src !== picture) qs('assembly-picture').src = picture;
    qs('assembly-title').textContent = working ? `正在把${making.label}拆成可以动的部件` : `${making.label}还没做完`;
    qs('assembly-progress').max = making.layers_total;
    qs('assembly-progress').value = making.layers_done;
    qs('assembly-note').textContent = working
      ? `已拆好 ${making.layers_done} 层，共 ${making.layers_total} 层。要几分钟，可以先去别的页面。`
      : `已拆好的 ${making.layers_done} 层都留着，接着做只付剩下的。`;
    show('resume', !working);
  }
}

function renderCost() {
  const count = Number(qs('count').value);
  if (!budget) { qs('make-budget').textContent = ''; return; }
  qs('draw').textContent = `画 ${count} 张，约 ${usd(count * budget.picture_usd)}`;
  qs('make-budget').textContent = `挑好图之后，做成会动的角色再付约 ${usd(budget.split_usd)}。余额 ${usd(budget.left_usd)}。角色一律画成穿日常衣服的成年人。`;
}
qs('count').addEventListener('change', renderCost);

async function pollMaking() {
  clearTimeout(makingTimer);
  const id = making?.id;
  if (!id) return;
  try {
    const reply = await fetchJson('/characters');
    if (making?.id !== id) return;
    ({ characters: made, budget } = reply);
    const before = making.status;
    making = made.find((c) => c.id === id) ?? null;
    if (making?.status === 'ready' && before !== 'ready') {
      const visible = !qs('page-make').hidden;
      making = null;
      choose(id);
      if (visible) openPage('characters');
      return;
    }
    renderMaking();
  } catch { /* try again */ }
  if (['drawing', 'splitting'].includes(making?.status)) makingTimer = setTimeout(pollMaking, 1500);
}

async function makingRequest(button, path, body) {
  button.disabled = true;
  problem('');
  try {
    making = await post(path, body);
    renderMaking();
    pollMaking();
  } catch (error) {
    problem(reason(error));
  } finally {
    button.disabled = false;
  }
}
qs('make-describe').addEventListener('submit', (event) => {
  event.preventDefault();
  const look = [[...traits.keys()].join('，'), qs('look').value.trim()].filter(Boolean).join('。');
  if (!look) return problem('先选几个标签，或者写一句描述');
  pick = null;
  makingRequest(qs('draw'), '/characters', { label: qs('label').value, look, count: Number(qs('count').value) });
});
qs('make-key').addEventListener('submit', async (event) => {
  event.preventDefault();
  try {
    budget = await post('/characters/key', { key: qs('key').value });
    qs('key').value = '';
    renderMaking();
  } catch (error) { problem(reason(error)); }
});
qs('build').addEventListener('click', () => makingRequest(qs('build'), `/characters/${making.id}/build`, { picture: pick }));
qs('resume').addEventListener('click', () => makingRequest(qs('resume'), `/characters/${making.id}/resume`));
qs('again').addEventListener('click', () => {
  if (!qs('look').value && !traits.size) { qs('look').value = making.look; qs('label').value = making.label; }
  making = null;
  pick = null;
  renderMaking();
});
qs('make-close').addEventListener('click', () => openPage('characters'));

/* -- starting Kage -- */

let launch = null;
let launchTimer = null;
let online = false;

const LINES = {
  offline: '我还没醒。点启动叫我。',
  idle: '准备好了，点启动就能和我说话。',
  ready: '我在听。说“Hey Kage，今天天气怎么样”试试。',
};

function renderLaunch() {
  const status = online ? launch?.status ?? 'idle' : backendStarting ? 'connecting' : 'offline';
  const missing = launch?.missing ?? [];
  const bytes = missing.reduce((sum, m) => sum + m.size, 0);
  const line = qs('line');
  line.textContent = {
    connecting: '正在连接…',
    offline: LINES.offline,
    idle: missing.length ? `第一次用，要先下载 ${size(bytes)}，之后就在本机运行。` : LINES.idle,
    needs_download: LINES.idle,
    working: launch?.step + (launch?.total && launch.done ? `，${size(launch.done)} / ${size(launch.total)}` : ''),
    ready: LINES.ready,
    error: launch?.error,
  }[status];
  const progress = qs('launch-progress');
  progress.hidden = status !== 'working';
  if (launch?.total) { progress.max = launch.total; progress.value = launch.done; } else progress.removeAttribute('value');
  const main = qs('launch');
  main.disabled = status === 'connecting' || status === 'working';
  main.textContent = { working: '正在启动', ready: '显示在桌面上', error: '再试一次' }[status] ?? (missing.length ? '下载并启动' : '启动');
  const stop = qs('stop');
  stop.hidden = !(status === 'ready' || (status === 'working' && launch.can_cancel));
  stop.textContent = status === 'ready' ? '停止' : '取消';
}

let backendStarting = true;
let misses = 0;
async function pollLaunch() {
  clearTimeout(launchTimer);
  const before = launch?.status;
  try {
    launch = await fetchJson('/launch');
    if (!online) { online = true; loadCharacters(); }
    misses = 0;
  } catch {
    if (++misses > (backendStarting ? 40 : 3)) { online = false; backendStarting = false; launch = null; }
  }
  renderLaunch();
  if (before && launch && before !== launch.status) {
    act({ state: launch.status === 'working' ? 'think' : 'idle' });
    if (launch.status === 'error') { act({ play: 'sorry' }); log(launch.error, true); }
    if (launch.status === 'ready' && before === 'working') { act({ play: 'celebrate' }); invoke('show_main_window'); }
    if (!qs('page-models').hidden) loadModels();
  }
  launchTimer = setTimeout(pollLaunch, launch?.status === 'working' || !online ? 700 : 4000);
}

qs('launch').addEventListener('click', async () => {
  if (launch?.status === 'ready') return invoke('show_main_window');
  qs('launch').disabled = true;
  try {
    if (!online) {
      backendStarting = true;
      misses = 0;
      renderLaunch();
      await invoke('start_backend_cmd');
      launch = await fetchJson('/launch', {}, 40);
      online = true;
      if (launch.missing?.length) return;
    }
    const missing = launch?.missing ?? [];
    if (missing.length && !await ask({
      title: `下载 ${size(missing.reduce((s, m) => s + m.size, 0))}？`,
      text: missing.map((m) => `${m.name} ${size(m.size)}`).join('，') + '。只下载这一次，中途断了会接着下。', yes: '下载并启动',
    })) return;
    launch = await post('/launch', { download: missing.length > 0 });
  } catch (error) {
    log(reason(error), true);
    launch = { status: 'error', error: reason(error) };
    renderLaunch();
    launchTimer = setTimeout(pollLaunch, 4000);
    return;
  } finally {
    renderLaunch();
  }
  act({ state: 'think' });
  pollLaunch();
});

qs('stop').addEventListener('click', async () => {
  if (launch?.status === 'working') { launch = await post('/launch/cancel').catch(() => launch); return pollLaunch(); }
  clearTimeout(launchTimer);
  qs('stop').disabled = true;
  qs('line').textContent = '正在停下来…';
  await post('/models/llama/stop').catch(() => {});
  // A fresh backend in its light mode, so that the console keeps working. Without the shell there is nothing to restart.
  await invoke('stop_backend_cmd');
  await invoke('start_backend_cmd');
  online = false; backendStarting = true; misses = 0; launch = null;
  qs('stop').disabled = false;
  pollLaunch();
});

/* -- models -- */

async function loadModels() {
  let reply;
  try {
    reply = await fetchJson('/launch/models', {}, 3);
  } catch (error) {
    return qs('models').replaceChildren(make('div', { className: 'problem', textContent: reason(error) }));
  }
  qs('models-folder').textContent = reply.folder;
  qs('models').replaceChildren(...reply.models.map((m) => make('div', {},
    make('div', { className: 'grow' }, make('b', { textContent: m.label }), make('p', { className: 'quiet', textContent: `${m.description}。${size(m.size)}` })),
    m.active ? make('span', { textContent: '正在用' })
      : make('button', { type: 'button', className: 'button', textContent: m.installed ? '用这个' : '下载并使用', disabled: launch?.status === 'working', onclick: () => selectModel(m) }))));
}
async function selectModel(model) {
  if (!model.installed && !await ask({ title: `下载 ${model.label}？`, text: `共 ${size(model.size)}，进度显示在左边。`, yes: '下载并使用' })) return;
  try {
    launch = await post('/launch/models', { id: model.id, download: true });
  } catch (error) { log(reason(error), true); }
  pollLaunch();
  loadModels();
}

/* -- voice -- */

let audio = null;
async function loadVoices() {
  let voice;
  try {
    ({ voice } = await fetchJson('/config', {}, 3));
  } catch (error) {
    return voiceProblem(reason(error));
  }
  voiceProblem('');
  qs('voices').replaceChildren(...voice.available_voices.map((id) => {
    const [name, note] = VOICES[id] ?? [id, ''];
    const listen = make('button', { type: 'button', className: 'button', textContent: '试听', onclick: () => preview(id, listen) });
    return make('div', {}, make('div', { className: 'grow' }, make('b', { textContent: name }), make('p', { className: 'quiet', textContent: note })), listen,
      id === voice.tts_voice ? make('span', { textContent: '正在用' })
        : make('button', { type: 'button', className: 'button', textContent: '用这个', onclick: () => post('/config', { voice: { tts_voice: id } }).then(loadVoices, (e) => voiceProblem(reason(e))) }));
  }));
}
function voiceProblem(text) { qs('voice-problem').textContent = text; show('voice-problem', !!text); }
async function preview(id, button) {
  audio?.pause();
  button.disabled = true;
  voiceProblem('');
  try {
    const reply = await fetch(`${API_URL}/voice/preview?voice=${encodeURIComponent(id)}`);
    if (!reply.ok) throw new Error();
    audio = new Audio(URL.createObjectURL(await reply.blob()));
    audio.addEventListener('ended', () => URL.revokeObjectURL(audio.src));
    await audio.play();
  } catch {
    voiceProblem('试听不了，检查一下网络再试');
  } finally {
    button.disabled = false;
  }
}

/* -- logs -- */

const MAX_LOG_LINES = 2000;
function log(text, bad = false) {
  const box = qs('log');
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
  box.append(make('div', { textContent: `${new Date().toLocaleTimeString('zh-CN')} ${text}`, className: bad ? 'bad' : '' }));
  while (box.childElementCount > MAX_LOG_LINES) box.firstElementChild.remove();
  if (atEnd) box.scrollTop = box.scrollHeight;
}
qs('copy-log').addEventListener('click', async () => {
  await navigator.clipboard.writeText(qs('log').innerText);
  qs('copy-log').textContent = '已复制';
  setTimeout(() => { qs('copy-log').textContent = '复制全部'; }, 1500);
});
(async () => {
  if (!shell?.core) return;
  const recent = await invoke('get_recent_logs').catch(() => []);
  recent.forEach((line) => log(line));
  shell.event.listen('backend-log', ({ payload }) => log(payload?.line ?? ''));
})();

/* -- size on the desktop -- */

{
  const slider = qs('size');
  const label = () => { qs('size-value').textContent = slider.value + '%'; };
  try { slider.value = localStorage.getItem('kage.size') ?? 75; } catch { slider.value = 75; }
  label();
  slider.addEventListener('input', () => {
    label();
    try { localStorage.setItem('kage.size', slider.value); } catch { /* private window */ }   // the character's window listens to this
  });
}

/* -- Haru's crop -- */

(() => {
  const slider = qs('crop');
  const apply = () => {
    qs('crop-value').textContent = slider.value + ' 像素';
    try { localStorage.setItem('kage.cropBottomPx', slider.value); } catch { /* private window */ }
  };
  try { slider.value = localStorage.getItem('kage.cropBottomPx') ?? 190; } catch { slider.value = 190; }
  qs('crop-value').textContent = slider.value + ' 像素';
  slider.addEventListener('input', apply);
})();

openPage(location.hash.slice(1) || 'characters');
renderLaunch();
pollLaunch();
