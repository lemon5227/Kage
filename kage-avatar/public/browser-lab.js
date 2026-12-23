/* The browser experiment panel of the console. Uses qs, fetchJson and API_URL from console.js. */
let _browserCatalog = null;
let _browserRunId = null;
let _browserPoll = null;
let _browserGeneration = 0;
let _browserPollIssued = 0;
let _browserPollApplied = 0;
let _browserTerminal = false;

function browserStatusLabel(status, result = {}) {
  if (status === 'failed')
    return result.check_available === true && result.check_passed === false ? '未通过检查' : '执行失败，目标未确认';
  return ({ queued: '排队中', running: '运行中', completed: '检查通过',
    unknown: '待确认', stopped: '已停止' })[status] || String(status || '未知');
}

function browserField(label, value) {
  return `${label}: ${value === null || value === undefined || value === '' ? '未知' : value}`;
}

function browserSelectJob(job) {
  if (!job || !job.run_id) return;
  _browserGeneration++;
  _browserRunId = job.run_id;
  _browserTerminal = false;
  _browserPollIssued = 0;
  _browserPollApplied = 0;
  if (_browserPoll) { clearInterval(_browserPoll); _browserPoll = null; }
  browserRenderJob(job);
}

function browserRenderJob(job) {
  if (!job || job.run_id !== _browserRunId) return;
  const status = String(job.status || 'unknown');
  const active = status === 'queued' || status === 'running';
  if (_browserTerminal && active) return;
  if (!active) _browserTerminal = true;
  const result = job.result || {};
  const usage = result.usage || {};
  const reserve = result.reservation || {};
  const cost = result.cost || {};
  const check = result.check_available === false ? '未提供' : result.check_passed === true ? '通过' : result.check_passed === false ? '未通过' : '未确认';
  const lines = [browserField('运行 ID', job.run_id), browserField('状态', browserStatusLabel(status, result)),
    browserField('检查', check), browserField('错误', result.error || job.error),
    browserField('执行器', result.executor || job.executor), browserField('实际模型', result.model_name),
    browserField('停止原因', result.stop_reason), browserField('模型请求', usage.api_calls),
    browserField('报告输入 tokens', usage.reported_input_tokens ?? usage.input_tokens),
    browserField('报告输出 tokens', usage.reported_output_tokens ?? usage.output_tokens),
    browserField('用量状态', result.usage_status),
    browserField('费用 USD', cost.amount_usd), browserField('费用来源', cost.source),
    browserField('保守预留', `${reserve.api_calls ?? '?'} 请求 / ${reserve.input_tokens ?? '?'} 输入 / ${reserve.output_tokens ?? '?'} 输出 tokens`),
    browserField('Bundle digest', result.workflow_digest || '未加载（未晋级）'),
    browserField('模型文字', result.final_text)];
  const statusBox = qs('browser-job-status');
  statusBox.textContent = lines.join('\n');
  const artifacts = qs('browser-artifacts');
  artifacts.replaceChildren();
  for (const item of result.artifacts || []) {
    if (typeof item.name !== 'string' || typeof item.url !== 'string' || !item.url.startsWith(`/api/browser/tasks/${encodeURIComponent(job.run_id)}/artifacts/`)) continue;
    const link = document.createElement('a');
    link.href = API_URL + item.url.slice(4);
    link.target = '_blank';
    link.rel = 'noopener';
    link.textContent = item.name;
    artifacts.appendChild(link);
  }
  qs('browser-stop').disabled = !active;
  if (!active && _browserPoll) { clearInterval(_browserPoll); _browserPoll = null; }
  if (active && !_browserPoll) _browserPoll = setInterval(browserPollStatus, 1200);
}

async function browserPollStatus() {
  if (!_browserRunId) return;
  const runId = _browserRunId;
  const generation = _browserGeneration;
  const sequence = ++_browserPollIssued;
  try {
    const job = await fetchJson(`/browser/tasks/${encodeURIComponent(runId)}`, {}, 1);
    if (generation !== _browserGeneration || runId !== _browserRunId || sequence < _browserPollApplied) return;
    _browserPollApplied = sequence;
    browserRenderJob(job);
  } catch (error) {
    if (generation === _browserGeneration && runId === _browserRunId && !_browserTerminal)
      qs('browser-job-status').textContent = `状态读取失败：${error}`;
  }
}

function browserRenderSelection() {
  const task = (_browserCatalog?.tasks || []).find(item => item.task_id === qs('browser-task-id').value);
  qs('browser-task-goal').textContent = task ? `${task.instruction} · ${task.check_available ? '有独立检查' : '无独立检查，结果待确认'}` : '';
}

async function browserLoadCatalogAndRuns() {
  const generation = _browserGeneration;
  try {
    const [catalog, jobs] = await Promise.all([fetchJson('/browser/catalog', {}, 1), fetchJson('/browser/tasks', {}, 1)]);
    _browserCatalog = catalog;
    const tasks = qs('browser-task-id');
    tasks.replaceChildren();
    for (const task of catalog.tasks || []) {
      const option = document.createElement('option'); option.value = task.task_id; option.textContent = task.title;
      tasks.appendChild(option);
    }
    const executors = qs('browser-executor');
    executors.replaceChildren();
    for (const executor of catalog.executors || []) {
      const option = document.createElement('option'); option.value = executor.id;
      option.disabled = !executor.configured;
      option.textContent = `${executor.id} — ${executor.model_name}${executor.teacher_model_name ? ' + ' + executor.teacher_model_name : ''}${executor.configured ? '' : '（未配置）'}`;
      executors.appendChild(option);
    }
    browserRenderSelection();
    if (generation === _browserGeneration && !_browserRunId && Array.isArray(jobs) && jobs.length)
      browserSelectJob(jobs[jobs.length - 1]);
  } catch (error) {
    if (generation === _browserGeneration && !_browserRunId)
      qs('browser-job-status').textContent = `浏览器实验不可用：${error}`;
  }
}

async function browserStart() {
  const button = qs('browser-start'); button.disabled = true;
  const generation = ++_browserGeneration;
  _browserRunId = null;
  _browserTerminal = false;
  if (_browserPoll) { clearInterval(_browserPoll); _browserPoll = null; }
  qs('browser-stop').disabled = true;
  try {
    const payload = { task_id: qs('browser-task-id').value, executor: qs('browser-executor').value,
      max_loop_steps: Number(qs('browser-steps').value) };
    const bundle = qs('browser-bundle').value.trim();
    if (bundle) payload.workflow_bundle = bundle;
    qs('browser-job-status').textContent = '正在提交实验…';
    const job = await fetchJson('/browser/tasks', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }, 1);
    if (generation === _browserGeneration) browserSelectJob(job);
  } catch (error) {
    if (generation === _browserGeneration) {
      qs('browser-job-status').textContent = `实验提交失败：${error}`;
      browserLoadCatalogAndRuns();
    }
  } finally { button.disabled = false; }
}

async function browserStop() {
  if (!_browserRunId) return;
  const runId = _browserRunId;
  const generation = _browserGeneration;
  const button = qs('browser-stop'); button.disabled = true;
  try {
    const job = await fetchJson(`/browser/tasks/${encodeURIComponent(runId)}/stop`, { method: 'POST' }, 1);
    if (generation === _browserGeneration && runId === _browserRunId) browserRenderJob(job);
  } catch (error) {
    if (generation === _browserGeneration && runId === _browserRunId) {
      qs('browser-job-status').textContent = `停止失败：${error}`;
      button.disabled = false;
    }
  }
}

window.addEventListener('kage:job', (event) => {
  const job = event.detail?.job || {};
  if (job.task_type === 'browser_experiment' && job.run_id === _browserRunId) browserRenderJob(job);
});
qs('browser-task-id').addEventListener('change', browserRenderSelection);
qs('browser-start').addEventListener('click', browserStart);
qs('browser-stop').addEventListener('click', browserStop);
window.KageBrowserDemonstrations.init({ request: (path, options = {}) => fetchJson(path, options, 1), apiUrl: API_URL });
browserLoadCatalogAndRuns();
