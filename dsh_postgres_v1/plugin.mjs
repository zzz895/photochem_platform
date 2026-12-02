import { spawn } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { dirname } from 'node:path';
import { mkdir, writeFile } from 'node:fs/promises';
import { randomUUID } from 'node:crypto';

export const name = 'photochemistry-literature';
export const inject = ['tools'];
const root = dirname(fileURLToPath(import.meta.url));

import { modelView } from './model_view.mjs';

// Fixed executable and argument array: no shell or model-controlled file paths.
async function retrieve(args, exec, catalog = false) {
  if (!catalog && (typeof args.question !== 'string' || !args.question.trim()))
    throw new Error('question 必须是用户问题原文；不要要求用户填写参数名。');
  if (args.paper != null && (typeof args.paper !== 'string' || !args.paper.trim()))
    throw new Error('paper 应省略或填写有效文献编号。');
  if (args.kind != null && !['text', 'reaction'].includes(args.kind))
    throw new Error('kind 只能为 text 或 reaction；不确定时省略。');
  if (exec.signal.aborted) throw new Error('检索尚未开始：调用已取消。');
  const argv = [`${root}/retrieve.py`];
  if (catalog) argv.push('--list');
  else {
    argv.push('--question', args.question);
    if (args.paper) argv.push('--paper', args.paper);
    if (args.kind) argv.push('--kind', args.kind);
  }
  const call = randomUUID();
  await mkdir(`${root}/tool_calls`, { recursive: true });
  const trace = `${root}/tool_calls/${call}.json`;
  const request = { call, tool: catalog ? 'literature_list' : 'literature_search', arguments: args,
    started_at: new Date().toISOString(), status: 'running' };
  await writeFile(trace, JSON.stringify(request, null, 2));
  const outcome = await new Promise(resolve => {
    let stdout = '', stderr = '', reason = null, killTimer;
    const child = spawn(process.env.RAG_PYTHON || `${root}/../dsh_retrieval_pilot_v1/.venv/bin/python`, argv, {
      cwd: root, shell: false, detached: process.platform !== 'win32',
      env: { ...process.env, PYTHONUNBUFFERED: '1', HF_HUB_OFFLINE: '1', TRANSFORMERS_OFFLINE: '1' },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    const kill = signal => {
      if (!child.pid) return;
      try {
        if (process.platform !== 'win32') process.kill(-child.pid, signal);
        else child.kill(signal);
      } catch (e) { if (e.code !== 'ESRCH') stderr += `\n${e.message}`; }
    };
    const stop = why => {
      if (reason) return;
      reason = why;
      kill('SIGTERM');
      killTimer = setTimeout(() => kill('SIGKILL'), 2000);
    };
    const abort = () => stop('cancelled_by_runtime');
    const timer = setTimeout(() => stop('bridge_timeout_650s'), 650000);
    exec.signal.addEventListener('abort', abort, { once: true });
    if (exec.signal.aborted) abort();
    child.stdout.setEncoding('utf8');
    child.stderr.setEncoding('utf8');
    child.stdout.on('data', data => {
      stdout += data.toString();
      if (stdout.length > 8000000) stop('output_limit_exceeded');
    });
    child.stderr.on('data', data => { stderr = (stderr + data.toString()).slice(-12000); });
    child.on('error', err => { reason = `spawn_error: ${err.message}`; });
    child.on('close', (code, signal) => {
      clearTimeout(timer); clearTimeout(killTimer);
      // Ensure cancellation does not leave the Python search descendant behind.
      if (reason) kill('SIGKILL');
      exec.signal.removeEventListener('abort', abort);
      resolve({ code, signal, reason, stdout, stderr });
    });
  });
  let payload;
  try {
    payload = JSON.parse(outcome.stdout);
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) throw new Error('invalid payload');
  }
  catch { payload = { status: 'invalid_bridge_output', stdout_tail: outcome.stdout.slice(-3000) }; }
  await writeFile(trace, JSON.stringify({ ...request, model_output: modelView(payload), status: outcome.reason || (outcome.code === 0 ? 'completed' : 'failed'),
    ended_at: new Date().toISOString(), ...outcome, payload }, null, 2));
  if (outcome.reason || outcome.code !== 0 || payload.status === 'invalid_bridge_output')
    throw new Error(JSON.stringify({ status: payload.status || 'tool_failed',
      message: payload.message || '工具执行失败，本次未取得有效证据。',
      failure: outcome.reason, exit_code: outcome.code, request_id: payload.request_id || call,
      next_action: '向用户说明失败；不要自行读取文件或修改环境。完整诊断已保存。' }));
  return modelView(payload);
}

export function apply(ctx) {
  ctx.tools.register({
    name: 'literature_search',
    description: '检索文献正文与结构化反应。把用户问题原文传入 question，paper 为明确的文献编号，kind 通常省略。返回的是可直接用于回答的证据，不是文件索引；成功后组织自然语言答案。缺失字段只说明当前记录或检索文本未提供，不能宣称整篇文献未报告，不补造数值。不得用文件读取或 bash 代替此工具，相同参数不重复调用。',
    parameters: { type: 'object', properties: {
      question: { type: 'string', description: '用户的完整自然语言问题；保留否定、图表编号和比较对象。' },
      paper: { type: 'string', description: '可选文献编号，例如 VIS09。' },
      kind: { type: 'string', enum: ['text', 'reaction'], description: '可省略；仅查正文时 text，仅查结构化反应时 reaction。' },
    }, required: ['question'], additionalProperties: false },
    output: { schema: { type: 'string' }, render: (_args, value) => [{ type: 'text', text: value }] },
    timeoutMs: 670000,
    execute: (args, exec) => retrieve(args, exec),
  });
  ctx.tools.register({
    name: 'literature_list', description: '列出已入库文献编号和标题。返回清单就是完整结果，取得后直接回答用户，不需要进一步搜索文件或重复调用。本工具无参数。',
    parameters: { type: 'object', properties: {}, additionalProperties: false },
    output: { schema: { type: 'string' }, render: (_args, value) => [{ type: 'text', text: value }] },
    timeoutMs: 30000,
    execute: (args, exec) => retrieve(args, exec, true),
  });
}
