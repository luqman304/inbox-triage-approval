// Builds the n8n part: the Gmail trigger, the health watch and the error alerts.
//   node n8n/build.mjs [--env .env] [--out build]     for a client: workflows with their addresses, plus credentials.json (secrets, git ignored)
//   node n8n/build.mjs --sample                       writes n8n/workflows with dummy values, to read or import by hand
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('..', import.meta.url));
export const IDS = { errors: 'triageErrors0001', gmail: 'triageGmail00001', health: 'triageHealth0001' };
const CRED = {
  google: { id: 'triCredGoogle001', name: 'Triage: Gmail, read only', type: 'oAuth2Api' },
  service: { id: 'triCredService01', name: 'Triage: intake key', type: 'httpHeaderAuth' },
  slack: { id: 'triCredSlack0001', name: 'Triage: Slack bot token', type: 'httpHeaderAuth' },
};

class Flow {
  constructor(key, name, errors = true) {
    this.doc = { id: IDS[key], name, active: false, nodes: [], connections: {}, pinData: {}, settings: { executionOrder: 'v1', timezone: 'Europe/Paris', ...(errors ? { errorWorkflow: IDS.errors } : {}) } };
  }
  node(name, type, typeVersion, parameters, extra = {}) {
    const n = this.doc.nodes.length;
    this.doc.nodes.push({ id: `${this.doc.id}-${n + 1}`, name, type: `n8n-nodes-base.${type}`, typeVersion, position: [220 * n, 0], parameters, ...extra });
    return this;
  }
  every(expression) { return this.node('Schedule', 'scheduleTrigger', 1.2, { rule: { interval: [{ field: 'cronExpression', expression }] } }); }
  code(name, js) { return this.node(name, 'code', 2, { jsCode: js.trim() }); }
  http(name, credential, parameters, extra = {}) {
    const c = CRED[credential];
    return this.node(name, 'httpRequest', 4.2, { ...(c ? { authentication: 'genericCredentialType', genericAuthType: c.type } : {}), options: { timeout: 60000 }, ...parameters },
      { ...(c ? { credentials: { [c.type]: { id: c.id, name: c.name } } } : {}), retryOnFail: true, maxTries: 3, waitBetweenTries: 2000, ...extra });
  }
  link(...names) { for (let i = 0; i < names.length - 1; i++) this.wire(names[i], 0, names[i + 1]); return this; }
  wire(from, output, to) {
    const main = (this.doc.connections[from] ||= { main: [] }).main;
    while (main.length <= output) main.push([]);
    main[output].push({ node: to, type: 'main', index: 0 });
    return this;
  }
}
const query = (o) => ({ sendQuery: true, queryParameters: { parameters: Object.entries(o).map(([name, value]) => ({ name, value })) } });
const json = (expression) => ({ sendBody: true, specifyBody: 'json', jsonBody: `={{ JSON.stringify(${expression}) }}` });
// One bad file must not hold back the others, so its item leaves by the second output.
const carryOn = { onError: 'continueErrorOutput' };

/** Runs last. Whatever failed is still unknown to the service, so the next run finds it again. */
function reportFailures(f, ...from) {
  f.code('Report failures', `
const first = $input.first().json;
const reason = typeof first.error === 'string' ? first.error : (first.error && first.error.message) || 'unknown reason';
throw new Error($input.all().length + ' email(s) could not be handed over and will be tried again. First reason: ' + reason);`);
  f.doc.nodes.at(-1).position = [220 * 4, 400];
  for (const [name, output] of from) f.wire(name, output, 'Report failures');
  return f;
}

export function buildWorkflows(c) {
  const flows = [];

  const errors = new Flow('errors', 'Triage: Error alerts', false).node('On error', 'errorTrigger', 1, {})
    .code('Once per half hour', `
const e = $input.first().json, run = e.execution || {};
const reason = String((run.error && run.error.message) || (e.trigger && e.trigger.error && e.trigger.error.message) || 'unknown error').slice(0, 400);
const seen = $getWorkflowStaticData('global'), key = e.workflow.id, now = Date.now();
if (seen[key] && now - seen[key] < 30 * 60 * 1000) return [];
seen[key] = now;
const clean = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
return [{ json: { text: ':warning: *' + clean(e.workflow.name) + '* stopped at "' + clean(run.lastNodeExecuted || 'start') + '": ' + clean(reason) } }];`)
    .http('Post to Slack', 'slack', { method: 'POST', url: `${c.slack}/api/chat.postMessage`, ...json(`{ channel: ${JSON.stringify(c.channel)}, text: $json.text }`) })
    .code('Check Slack', `if (!$input.first().json.ok) throw new Error('Slack refused the alert: ' + $input.first().json.error);\nreturn [];`)
    .link('On error', 'Once per half hour', 'Post to Slack', 'Check Slack');
  flows.push(errors.doc);

  const inbox = new Flow('gmail', 'Triage: New emails').every(c.poll)
    // Only ids are listed. The service answers which ones it has not seen, so nothing is missed after a stop and nothing is read twice.
    .http('List the inbox', 'google', { url: `${c.gmail}/users/me/messages`, ...query({ labelIds: 'INBOX', q: 'newer_than:7d', maxResults: '500' }) })
    .http('Which are new', 'service', { method: 'POST', url: `${c.service}/intake/unseen`, ...json('{ ids: ($json.messages || []).map((m) => m.id) }') })
    // Oldest first, and at most 30 per run.
    .code('One item per email', `return $input.first().json.ids.reverse().slice(0, 30).map((id) => ({ json: { id } }));`)
    .http('Read the email', 'google', { url: `=${c.gmail}/users/me/messages/{{ $json.id }}`, ...query({ format: 'full' }) }, carryOn)
    .http('Hand to the service', 'service', { method: 'POST', url: `${c.service}/intake/email`, ...json('{ message: $json }') }, carryOn)
    .link('Schedule', 'List the inbox', 'Which are new', 'One item per email', 'Read the email', 'Hand to the service');
  flows.push(reportFailures(inbox, ['Read the email', 1], ['Hand to the service', 1]).doc);

  const health = new Flow('health', 'Triage: Health check').every('*/5 * * * *')
    .http('Ask the service', '', { url: `${c.service}/health`, options: { timeout: 15000, response: { response: { neverError: true } } } })
    .code('Speak up if it is failing', `
const h = $input.first().json;
if (h.status !== 'ok') throw new Error('The triage service reports a problem: ' + JSON.stringify(h).slice(0, 300));
return [];`).link('Schedule', 'Ask the service', 'Speak up if it is failing');
  flows.push(health.doc);
  return flows;
}

export function readEnv(file) {
  if (!fs.existsSync(file)) return {};
  return Object.fromEntries(fs.readFileSync(file, 'utf8').split('\n').map((l) => /^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$/.exec(l)).filter(Boolean).map(([, k, v]) => [k, v.replace(/^(['"])(.*)\1$/, '$2')]).filter(([, v]) => v !== ''));
}

export const settings = (env) => ({
  poll: env.POLL_CRON || '* * * * *', service: env.SERVICE_URL || 'http://app:8000', gmail: env.GMAIL_URL || 'https://gmail.googleapis.com/gmail/v1',
  slack: env.SLACK_URL || 'https://slack.com', channel: env.SLACK_CHANNEL || 'YOUR_CHANNEL_ID',
});

export const missing = (env) => ['INTAKE_KEY', 'SLACK_BOT_TOKEN', 'SLACK_CHANNEL', 'GOOGLE_OAUTH_CLIENT_ID', 'GOOGLE_OAUTH_CLIENT_SECRET'].filter((k) => !env[k]);

export function credentials(env) {
  const make = (key, data) => ({ id: CRED[key].id, name: CRED[key].name, type: CRED[key].type, data });
  return [
    make('google', {
      grantType: 'authorizationCode', clientId: env.GOOGLE_OAUTH_CLIENT_ID, clientSecret: env.GOOGLE_OAUTH_CLIENT_SECRET,
      authUrl: 'https://accounts.google.com/o/oauth2/v2/auth', accessTokenUrl: env.GOOGLE_TOKEN_URL || 'https://oauth2.googleapis.com/token',
      scope: 'https://www.googleapis.com/auth/gmail.readonly', authQueryParameters: 'access_type=offline&prompt=consent', authentication: 'body',
      ...(env.GOOGLE_TOKEN_DATA ? { oauthTokenData: JSON.parse(env.GOOGLE_TOKEN_DATA) } : {}),
    }),
    make('service', { name: 'X-Intake-Key', value: env.INTAKE_KEY }),
    make('slack', { name: 'Authorization', value: 'Bearer ' + env.SLACK_BOT_TOKEN }),
  ];
}

export function write(folder, flows) {
  fs.rmSync(folder, { recursive: true, force: true });
  fs.mkdirSync(folder, { recursive: true });
  for (const f of flows) fs.writeFileSync(path.join(folder, f.name.replace(/^Triage: /, '').toLowerCase().replace(/\W+/g, '-') + '.json'), JSON.stringify(f, null, 2) + '\n');
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const arg = (name, fallback) => { const i = process.argv.indexOf('--' + name); return path.resolve(i > 0 ? process.argv[i + 1] : fallback); };
  if (process.argv.includes('--sample')) {
    write(path.join(root, 'n8n/workflows'), buildWorkflows(settings({})));
  } else {
    const env = readEnv(arg('env', path.join(root, '.env'))), out = arg('out', path.join(root, 'build')), not = missing(env);
    if (not.length) { console.error('Not set yet: ' + not.join(', ')); process.exit(1); }
    const flows = buildWorkflows(settings(env));
    write(path.join(out, 'workflows'), flows);
    fs.writeFileSync(path.join(out, 'workflow-ids.txt'), flows.map((f) => f.id).join('\n') + '\n');
    fs.writeFileSync(path.join(out, 'credentials.json'), JSON.stringify(credentials(env)), { mode: 0o600 });
    console.log(`${flows.length} workflows written`);
  }
}
