// Runs the real n8n workflows and the real service. Gmail, Slack and the AI are stand-ins.
//   N8N_BIN=/path/to/n8n PYTHON=/path/to/python node --test n8n/inbox.test.mjs
import { after, before, test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync, spawn } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { buildWorkflows, credentials, settings, write } from './build.mjs';

const root = fileURLToPath(new URL('..', import.meta.url));
const PORT = Number(process.env.TEST_PORT || 5800), APP = PORT + 1, BOX = PORT + 2;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const work = fs.mkdtempSync(path.join(process.env.TRIAGE_TMP || os.tmpdir(), 'triage-n8n-')), children = [];
const start = (cmd, args, env, log) => { const c = spawn(cmd, args, { cwd: root, env: { ...process.env, ...env }, stdio: ['ignore', fs.openSync(path.join(work, log), 'w'), fs.openSync(path.join(work, log), 'a')] }); children.push(c); return c; };
const page = async (p) => (await fetch(`http://127.0.0.1:${APP}${p}`, { headers: { authorization: 'Basic ' + Buffer.from('t:sandbox-admin').toString('base64') } })).text();

before(() => {
  start(process.env.PYTHON || 'python3', ['-m', 'sandbox.run'], { PORT: String(APP), VENDORS_PORT: String(BOX), EMPTY: '1', PYTHONPATH: path.join(root, 'src') }, 'app.log');
  const box = `http://127.0.0.1:${BOX}`;
  const env = {
    POLL_CRON: '*/4 * * * * *', SERVICE_URL: `http://127.0.0.1:${APP}`, GMAIL_URL: `${box}/gmail/v1`, SLACK_URL: `${box}/slack`, SLACK_CHANNEL: 'C1', INTAKE_KEY: 'sandbox-intake', SLACK_BOT_TOKEN: 'sandbox-slack', GOOGLE_OAUTH_CLIENT_ID: 'x', GOOGLE_OAUTH_CLIENT_SECRET: 'y',
    GOOGLE_TOKEN_DATA: JSON.stringify({ access_token: 'sandbox-gmail-good', token_type: 'Bearer', refresh_token: 'r', expires_in: 3600 }),
  };
  const flows = buildWorkflows(settings(env));
  write(path.join(work, 'workflows'), flows);
  fs.writeFileSync(path.join(work, 'credentials.json'), JSON.stringify(credentials(env)));
  const n8n = {
    N8N_USER_FOLDER: work, N8N_PORT: String(PORT), N8N_LISTEN_ADDRESS: '127.0.0.1', N8N_RUNNERS_BROKER_PORT: String(PORT + 3), N8N_ENCRYPTION_KEY: 'test-only-key', N8N_DIAGNOSTICS_ENABLED: 'false',
    N8N_VERSION_NOTIFICATIONS_ENABLED: 'false', N8N_TEMPLATES_ENABLED: 'false', N8N_LOG_LEVEL: 'warn',
  };
  const cli = (...args) => execFileSync(process.env.N8N_BIN, args, { env: { ...process.env, ...n8n }, stdio: 'pipe' });
  cli('import:credentials', '--input=' + path.join(work, 'credentials.json'));
  cli('import:workflow', '--separate', '--input=' + path.join(work, 'workflows'));
  for (const f of flows) cli('publish:workflow', '--id=' + f.id);
  start(process.env.N8N_BIN, ['start'], n8n, 'n8n.log');
});
after(() => children.forEach((c) => c.kill('SIGTERM')));

test('all 30 emails in the inbox reach the service once', async () => {
  let rows = 0;
  for (const end = Date.now() + 60_000; Date.now() < end && rows < 30; await sleep(500)) {
    try { rows = ((await page('/all')).match(/href='\/emails\//g) || []).length; } catch { /* not up yet */ }
  }
  assert.equal(rows, 30, 'see ' + work);
  await sleep(9000); // two more runs
  assert.equal(((await page('/all')).match(/href='\/emails\//g) || []).length, 30);
  const open = await page('/');
  assert.ok(open.includes('For a person (4)') && open.includes('Drafts to approve (21)'), open.slice(-500));
});
