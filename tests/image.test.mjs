// The published image is LiteLLM with the estate's routes built in. These tests build the image,
// start it the way deploy/litellm.project.yml runs it (read-only root, only its writable paths
// writable, no database) with every upstream pointed at a stub on this host, and talk to it over
// HTTP. IMAGE skips the build and tests an image that already exists.
import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { execFileSync, spawnSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { fileURLToPath } from 'node:url'

const ROOT = fileURLToPath(new URL('..', import.meta.url))
const IMAGE = process.env.IMAGE || 'litellm-image-test:local'
const NAME = `litellm-image-test-${process.pid}`
const PROJECT = readFileSync(`${ROOT}/deploy/litellm.project.yml`, 'utf8')
const WRITABLE = PROJECT.match(/writablePaths: \[([^\]]*)\]/)[1].split(',').map((path) => path.trim())
const MASTER = 'sk-image-test-master'
const SSO_AUTHORIZE = 'https://auth.example.test/api/oauth2/authorize'
const PROMPT = 'PROMPT-TEXT-MUST-NOT-BE-LOGGED'
const ANSWER = 'ANSWER-TEXT-MUST-NOT-BE-LOGGED'
// route -> the upstream key it must be called with, and the stub standing in for its provider.
const ROUTES = {
  vibe: { key: 'upstream-vibe', env: 'MISTRAL_API_BASE' },
  'vibe-study': { key: 'upstream-vibe-study', env: 'MISTRAL_API_BASE' },
  'vibe-api': { key: 'upstream-vibe-api', env: 'MISTRAL_API_BASE' },
  'vibe-study-api': { key: 'upstream-vibe-study-api', env: 'MISTRAL_API_BASE' },
  'opencode-go': { key: 'upstream-opencode-go', env: 'OPENCODE_GO_API_BASE' },
  local: { key: 'none', env: 'LOCAL_LLM_API_BASE' },
}
const stubs = {} // env name -> { server, port, seen: [] }
const spans = [] // request bodies the OTLP receiver got
let base
let metrics
let otlpPort

function docker(...args) {
  return execFileSync('docker', args, { cwd: ROOT, encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim()
}

function listen(handler) {
  return new Promise((resolve) => {
    const server = createServer(handler)
    server.listen(0, '0.0.0.0', () => resolve({ server, port: server.address().port }))
  })
}

async function startStub(envName) {
  const seen = []
  const failAuth = new Set() // upstream keys this stub answers with 429 (a limited route)
  const stub = await listen((req, res) => {
    let raw = ''
    req.on('data', (chunk) => (raw += chunk))
    req.on('end', () => {
      const body = raw ? JSON.parse(raw) : {}
      seen.push({ method: req.method, path: req.url, auth: req.headers.authorization, model: body.model })
      res.setHeader('content-type', 'application/json')
      if (req.method === 'POST' && failAuth.has(req.headers.authorization)) {
        res.statusCode = 429
        return res.end(JSON.stringify({ error: { message: 'rate limited', type: 'rate_limit_error' } }))
      }
      if (req.method === 'GET') return res.end(JSON.stringify({ object: 'list', data: [{ id: 'listed-one' }, { id: 'listed-two' }] }))
      res.end(JSON.stringify({
        id: 'stub', object: 'chat.completion', created: 1, model: body.model,
        choices: [{ index: 0, message: { role: 'assistant', content: ANSWER }, finish_reason: 'stop' }],
        usage: { prompt_tokens: 7, completion_tokens: 3, total_tokens: 10 },
      }))
    })
  })
  stubs[envName] = { ...stub, seen, failAuth }
}

async function waitForLive(url, timeoutMs) {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    try {
      if ((await fetch(`${url}/health/liveliness`)).status === 200) return
    } catch {
      // not listening yet
    }
    await new Promise((resolve) => setTimeout(resolve, 2000))
  }
  throw new Error(`LiteLLM was not live within ${timeoutMs} ms:\n${docker('logs', NAME)}`)
}

function hostPort(port) {
  return `http://127.0.0.1:${docker('port', NAME, `${port}/tcp`).split('\n')[0].split(':').pop()}`
}

async function chat(model) {
  const res = await fetch(`${base}/v1/chat/completions`, {
    method: 'POST',
    headers: { 'x-litellm-api-key': `Bearer ${MASTER}`, 'content-type': 'application/json' },
    body: JSON.stringify({ model, messages: [{ role: 'user', content: PROMPT }] }),
  })
  assert.equal(res.status, 200, await res.clone().text())
  return res.json()
}

function runLitellm(name, extra = []) {
  const upstream = (envName) => `http://host.docker.internal:${stubs[envName].port}/v1`
  docker(
    'run', '-d', '--name', name, '--add-host', 'host.docker.internal:host-gateway',
    '-p', '127.0.0.1::4000', '-p', '127.0.0.1::4001', '--read-only',
    ...WRITABLE.flatMap((path) => ['--tmpfs', path]),
    '-e', `LITELLM_MASTER_KEY=${MASTER}`, '-e', 'LITELLM_SALT_KEY=sk-image-test-salt',
    '-e', 'VIBE_API_KEY=upstream-vibe', '-e', 'VIBE_STUDY_API_KEY=upstream-vibe-study',
    '-e', 'VIBE_API_GENERAL_KEY=upstream-vibe-api', '-e', 'VIBE_STUDY_API_GENERAL_KEY=upstream-vibe-study-api',
    '-e', 'OPENCODE_GO_API_KEY=upstream-opencode-go', '-e', 'OPENROUTER_API_KEY=upstream-openrouter',
    '-e', 'GEMINI_API_KEY=upstream-google', '-e', 'ANTHROPIC_API_KEY=upstream-anthropic', '-e', 'GOOGLE_API_BASE=https://google.example.test/v1', '-e', 'ANTHROPIC_API_BASE=https://anthropic.example.test/v1',
    '-e', 'LOCAL_LLM_API_KEY=none',
    // The free-only credentials of config.yaml; their routes have no wildcard, so nothing calls them.
    ...Object.entries({
      GROQ: 'groq', CLOUDFLARE: 'cloudflare', NVIDIA_NIM: 'nvidia', ZAI: 'zai', REQUESTY: 'requesty', AXFORGE: 'axforge',
      NAGA: 'naga', ROUTEWAY: 'routeway', INFERBASE: 'inferbase',
    }).flatMap(([name, route]) => ['-e', `${name}_API_KEY=upstream-${route}`]),
    // The second wave's credentials (litellm#64). Cohere and watsonx carry a key and no base; BazaarLink's base is unset in the files.
    ...['BAZAARLINK', 'ELECTRONHUB', 'UNOROUTER', 'COHERE', 'AIRFORCE', 'PLUGSKY', 'POE', 'VERCEL_AI_GATEWAY', 'WATSONX', 'NOVITA', 'TOGETHER',
      'TYPHOON', 'SEALION', 'GONKA', 'LONGCAT', 'NEOSANTARA'].flatMap((name) => ['-e', `${name}_API_KEY=upstream-${name.toLowerCase()}`]),
    ...['ELECTRONHUB', 'UNOROUTER', 'AIRFORCE', 'PLUGSKY', 'POE', 'VERCEL_AI_GATEWAY', 'NOVITA', 'TOGETHER', 'TYPHOON', 'SEALION', 'GONKA',
      'LONGCAT', 'NEOSANTARA'].flatMap((name) => ['-e', `${name}_API_BASE=https://${name.toLowerCase()}.example.test/v1`]),
    '-e', 'ANONYMOUS_UPSTREAM_KEY=anonymous', '-e', 'CLOUDFLARE_ACCOUNT_ID=image-test',
    ...['GROQ', 'NVIDIA_NIM', 'ZAI', 'KILO', 'OVHCLOUD', 'REQUESTY', 'AXFORGE', 'NAGA', 'ROUTEWAY', 'INFERBASE']
      .flatMap((name) => ['-e', `${name}_API_BASE=https://${name.toLowerCase()}.example.test/v1`]),
    '-e', `MISTRAL_API_BASE=${upstream('MISTRAL_API_BASE')}`, '-e', `OPENCODE_GO_API_BASE=${upstream('OPENCODE_GO_API_BASE')}`,
    '-e', 'OPENROUTER_API_BASE=https://openrouter.example.test/v1', '-e', `LOCAL_LLM_API_BASE=${upstream('LOCAL_LLM_API_BASE')}`,
    // The runtime profile hands the collector's gRPC endpoint in production; the test receives HTTP.
    '-e', `OTEL_EXPORTER_OTLP_ENDPOINT=http://host.docker.internal:${otlpPort}`,
    '-e', 'OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf', '-e', 'OTEL_SERVICE_NAME=litellm',
    '-e', 'LITELLM_TELEMETRY=False', '-e', 'LITELLM_MODE=PRODUCTION', '-e', 'PROXY_BASE_URL=https://litellm.example.test', '-e', 'GENERIC_CLIENT_ID=litellm', '-e', 'GENERIC_CLIENT_SECRET=image-test-oidc',
    '-e', `GENERIC_AUTHORIZATION_ENDPOINT=${SSO_AUTHORIZE}`, '-e', 'GENERIC_TOKEN_ENDPOINT=https://auth.example.test/api/oauth2/token',
    '-e', 'GENERIC_USERINFO_ENDPOINT=https://auth.example.test/api/userinfo', '-e', 'GENERIC_SCOPE=openid email profile',
    '-e', 'GENERIC_CLIENT_USE_PKCE=true', '-e', 'GENERIC_INCLUDE_TOKEN_CLAIMS=true',
    '-e', 'GENERIC_ROLE_MAPPINGS_GROUP_CLAIM=roles', '-e', "GENERIC_ROLE_MAPPINGS_ROLES={'proxy_admin':['ROLE_ADMIN']}",
    '-e', 'GENERIC_ROLE_MAPPINGS_DEFAULT_ROLE=internal_user_viewer',
    // The public-host settings of deploy/env/litellm/base.env.
    '-e', 'AUTO_REDIRECT_UI_LOGIN_TO_SSO=true', '-e', 'NO_DOCS=true', '-e', 'NO_REDOC=true', '-e', 'NO_OPENAPI=true',
    ...extra,
    IMAGE,
  )
}

before(async () => {
  for (const envName of new Set(Object.values(ROUTES).map((route) => route.env))) await startStub(envName)
  const otlp = await listen((req, res) => {
    const chunks = []
    req.on('data', (chunk) => chunks.push(chunk))
    req.on('end', () => {
      spans.push(Buffer.concat(chunks).toString('latin1'))
      res.statusCode = 200
      res.end()
    })
  })
  otlpPort = otlp.port
  stubs.otlp = otlp
  if (!process.env.IMAGE) docker('build', '-t', IMAGE, '.')
  runLitellm(NAME)
  base = hostPort(4000)
  metrics = hostPort(4001)
  await waitForLive(base, 240_000)
})

after(() => {
  try {
    docker('rm', '-f', NAME)
  } catch {
    // already gone
  }
  for (const stub of Object.values(stubs)) stub.server.close()
})

test('the models list is for the master key only, and lists what the live providers offer', async () => {
  const denied = await fetch(`${base}/v1/models`)
  assert.equal(denied.status, 401)
  const res = await fetch(`${base}/v1/models`, { headers: { 'x-litellm-api-key': `Bearer ${MASTER}` } })
  assert.equal(res.status, 200)
  const ids = (await res.json()).data.map((model) => model.id)
  // OpenAI-compatible routes are listed from the provider's own /models.
  for (const id of ['opencode-go/listed-one', 'opencode-go/listed-two', 'local/listed-one']) assert.ok(ids.includes(id), id)
})

test('a key is read from a standard Authorization bearer, and x-litellm-api-key still wins when both are sent', async () => {
  const bearer = await fetch(`${base}/v1/models`, { headers: { authorization: `Bearer ${MASTER}` } })
  assert.equal(bearer.status, 200)
  const both = await fetch(`${base}/v1/models`, { headers: { authorization: 'Bearer an-edge-token', 'x-litellm-api-key': `Bearer ${MASTER}` } })
  assert.equal(both.status, 200)
  const wrong = await fetch(`${base}/v1/models`, { headers: { authorization: 'Bearer sk-not-a-key' } })
  // No database in this test: an unknown key is refused as 400 (cannot look it up) or 401.
  assert.ok([400, 401].includes(wrong.status), `an unknown bearer answered ${wrong.status}`)
  // The schema of every route is not served on the public host.
  assert.equal((await fetch(`${base}/openapi.json`)).status, 404)
  assert.equal((await fetch(`${base}/docs`)).status, 404)
  // The UI is told to go straight to the SSO sign-in.
  const ui = await (await fetch(`${base}/.well-known/litellm-ui-config`)).json()
  assert.equal(ui.auto_redirect_to_sso, true)
})

test('a wildcard route passes any model id to its provider with that route\'s own key', async () => {
  // vibe/* and vibe-api/* hold two accounts each, the first at order 1: they answer with the first account's key.
  const first = { vibe: 'vibe-study', 'vibe-api': 'vibe-study-api' }
  for (const [route, { env }] of Object.entries(ROUTES)) {
    const { key } = ROUTES[first[route] ?? route]
    const id = 'brand-new-model-1'
    await chat(`${route}/${id}`)
    const call = stubs[env].seen.filter((seen) => seen.method === 'POST').at(-1)
    assert.equal(call.model, id, route)
    assert.equal(call.auth, `Bearer ${key}`, route)
    assert.equal(call.path, '/v1/chat/completions', route)
  }
})

test('the tier names load and are served: an alias with ordered fallbacks, through the budgeted deployments', async () => {
  // The proxy started with config.yaml's router_settings tier block (model_group_alias and fallbacks).
  // tier-go-cheap: the steps without a deployment are skipped by the router, and the first step the generated
  // catalogue does deploy serves, with the opencode-go key, at the Go stub.
  const routing = JSON.parse(readFileSync(`${ROOT}/catalog/routing.json`, 'utf8'))
  const generated = readFileSync(`${ROOT}/config/models.generated.yaml`, 'utf8')
  const deployed = routing.tier_groups['tier-go-cheap'].steps.map((step) => step.model).find((name) => generated.includes(`"model_name": "${name}"`))
  if (deployed) {
    await chat('tier-go-cheap')
    const go = stubs.OPENCODE_GO_API_BASE.seen.filter((seen) => seen.method === 'POST').at(-1)
    assert.equal(go.model, deployed.split('/')[1])
    assert.equal(go.auth, 'Bearer upstream-opencode-go')
  } else {
    // Go lists none of the tier's models (a model OpenCode Go dropped): there is nothing to serve, and the call fails.
    assert.notEqual((await chatStatus('tier-go-cheap')).status, 200)
  }
  // tier-vibe starts on Vibe Flash: the Vibe copy answers at the Mistral stub with the vibe key.
  await chat('tier-vibe')
  const vibe = stubs.MISTRAL_API_BASE.seen.filter((seen) => seen.method === 'POST').at(-1)
  assert.equal(vibe.model, 'deepseek-v4-1-flash-1017')
  assert.equal(vibe.auth, 'Bearer upstream-vibe')
  // tier-review and tier-strong-open skip their absent steps the same way and are served by a paid copy.
  for (const tier of ['tier-review', 'tier-strong-open']) await chat(tier)
  // tier-free starts on free/hy4-flash. OpenCode Go's own free id is no longer deployed (OpenCode Zen serves it), and
  // the free routes' hosts are unreachable here, so nothing answers it: no Mistral call and no Go call at all.
  const mistralBefore = stubs.MISTRAL_API_BASE.seen.length
  const goBefore = stubs.OPENCODE_GO_API_BASE.seen.length
  const free = await fetch(`${base}/v1/chat/completions`, {
    method: 'POST',
    headers: { 'x-litellm-api-key': `Bearer ${MASTER}`, 'content-type': 'application/json' },
    body: JSON.stringify({ model: 'tier-free', messages: [{ role: 'user', content: 'x' }] }),
  })
  assert.notEqual(free.status, 200)
  assert.equal(stubs.OPENCODE_GO_API_BASE.seen.length, goBefore)
  assert.equal(stubs.MISTRAL_API_BASE.seen.length, mistralBefore)
})

async function chatStatus(model) {
  const res = await fetch(`${base}/v1/chat/completions`, {
    method: 'POST',
    headers: { 'x-litellm-api-key': `Bearer ${MASTER}`, 'content-type': 'application/json' },
    body: JSON.stringify({ model, messages: [{ role: 'user', content: PROMPT }] }),
  })
  return { status: res.status, body: await res.text() }
}

const posts = (envName) => stubs[envName].seen.filter((seen) => seen.method === 'POST')

// The Vibe plan accounts serve only the Vibe CLI, so paid/ starts at opencode-go and never reaches them
// (config/account_budget.py VIBE_CLI_ONLY). With opencode-go and the first API key limited, the second key serves.
const apiKeys = ['Bearer upstream-vibe-study-api', 'Bearer upstream-vibe-api']
// LiteLLM's "no deployments" message lists every deployment cooling down anywhere, free copies included; leave it out.
const withoutCooldownList = (body) => body.replace(/cooldown_list=\[[^\]]*\]/g, '')

test('paid/<model>: a limited first route falls through to the next paid route, and never to a free group', async () => {
  // deepseek-v4.1-flash is served on vibe-study, vibe (the Mistral stub, told apart by key), opencode-go and the two API keys.
  const mistral = stubs.MISTRAL_API_BASE
  const before = posts('MISTRAL_API_BASE').length
  mistral.failAuth.add(apiKeys[0])
  stubs.OPENCODE_GO_API_BASE.failAuth.add('Bearer upstream-opencode-go')
  try {
    const answered = await chat('paid/deepseek-v4.1-flash')
    assert.ok(answered.choices[0].message.content)
    const calls = posts('MISTRAL_API_BASE').slice(before)
    // Retries may ask the limited key more than once before the next one serves; only order and outcome are fixed.
    const auths = calls.map((call) => call.auth)
    assert.equal(auths[0], apiKeys[0], auths.join(', '))
    assert.equal(auths.at(-1), apiKeys[1], auths.join(', '))
    assert.ok(auths.every((auth) => apiKeys.includes(auth)), auths.join(', '))
    // Every paid route limited: the call fails, and a free copy (the free routes' hosts are unreachable here) is not tried.
    mistral.failAuth.add('Bearer upstream-vibe-study')
    mistral.failAuth.add('Bearer upstream-vibe')
    mistral.failAuth.add('Bearer upstream-vibe-study-api')
    mistral.failAuth.add('Bearer upstream-vibe-api')
    const failed = await chatStatus('paid/deepseek-v4.1-flash')
    assert.notEqual(failed.status, 200, failed.body)
    assert.doesNotMatch(withoutCooldownList(failed.body), /free\//)
    const plans = posts('MISTRAL_API_BASE').slice(before).filter((call) => /upstream-vibe(-study)?$/.test(call.auth))
    assert.deepEqual(plans, [], 'paid/ reached a Vibe plan account')
  } finally {
    mistral.failAuth.clear()
    stubs.OPENCODE_GO_API_BASE.failAuth.clear()
  }
})

test('auto/<model>: the free group first, then the paid group when no free copy answers', async () => {
  // The free copies' hosts are unreachable in this test (the free routes have no stub), so every free attempt fails
  // and the call falls back to paid/glm-5.3-flash, which the stubs answer: first route first.
  const firstPaid = 'OPENCODE_GO_API_BASE'
  const before = posts(firstPaid).length
  const answered = await chat('auto/glm-5.3-flash')
  assert.ok(answered.choices[0].message.content)
  const calls = posts(firstPaid).slice(before)
  assert.equal(calls.at(-1).auth, 'Bearer upstream-opencode-go')
  // The family alias walks the same chain.
  const viaFamily = posts(firstPaid).length
  await chat('auto/glm-flash')
  assert.equal(posts(firstPaid).length, viaFamily + 1)
  // free/ alone never reaches a paid deployment: with no free copy answering, it fails and no Mistral request goes out.
  const mistralBefore = posts('MISTRAL_API_BASE').length
  const free = await chatStatus('free/glm-5.3-flash')
  assert.notEqual(free.status, 200, free.body)
  assert.equal(posts('MISTRAL_API_BASE').length, mistralBefore)
})

test('OpenRouter has no wildcard: an id without a generated deployment is refused', async () => {
  const res = await fetch(`${base}/v1/chat/completions`, {
    method: 'POST',
    headers: { 'x-litellm-api-key': `Bearer ${MASTER}`, 'content-type': 'application/json' },
    body: JSON.stringify({ model: 'openrouter/vendor/paid-model', messages: [{ role: 'user', content: 'x' }] }),
  })
  assert.equal(res.status, 400)
})

test('a model outside every route is refused', async () => {
  const res = await fetch(`${base}/v1/chat/completions`, {
    method: 'POST',
    headers: { 'x-litellm-api-key': `Bearer ${MASTER}`, 'content-type': 'application/json' },
    body: JSON.stringify({ model: 'openai/gpt-4o', messages: [{ role: 'user', content: 'x' }] }),
  })
  assert.equal(res.status, 400)
})

test('metrics are served on their own port per key alias and model, with no message text', async () => {
  await chat('vibe/metrics-model')
  // The callbacks run after the response, so wait for the last series to appear.
  let text = ''
  for (const deadline = Date.now() + 30_000; Date.now() < deadline; await new Promise((resolve) => setTimeout(resolve, 1000))) {
    text = await (await fetch(`${metrics}/metrics/`)).text()
    if (/litellm_request_total_latency_metric_bucket\{[^}]*requested_model="vibe\/metrics-model"/.test(text) && /litellm_spend_metric_total/.test(text) && /litellm_tier_served_total/.test(text)) break
  }
  assert.match(text, /litellm_proxy_total_requests_metric_total\{[^}]*requested_model="vibe\/metrics-model"[^}]*status_code="200"/)
  assert.match(text, /litellm_total_tokens_metric_total\{[^}]*requested_model="vibe\/metrics-model"[^}]*\} 10\.0/)
  assert.match(text, /litellm_request_total_latency_metric_bucket\{[^}]*requested_model="vibe\/metrics-model"/)
  assert.match(text, /litellm_spend_metric_total/)
  // The tier telemetry callback loaded and exports requested tier against the serving deployment.
  assert.match(text, /litellm_tier_served_total\{api_key_alias="[^"]*",api_provider="mistral",fallback="false",model_id="[0-9a-f]+",outcome="success",priced="false",requested_group="vibe\/\*"\}/)
  assert.doesNotMatch(text, new RegExp(`${PROMPT}|${ANSWER}`))
  // Only the labels the config allows.
  assert.doesNotMatch(text, /user_email|client_ip|user_agent|end_user/)
})

test('no prompt or response text reaches the logs, the traces or the metrics', async () => {
  await chat('opencode-go/privacy-check')
  const deadline = Date.now() + 40_000
  while (Date.now() < deadline && !spans.some((body) => body.includes('chat_completion'))) {
    await new Promise((resolve) => setTimeout(resolve, 1000))
  }
  // Traces were exported, so the absence below is not vacuous.
  assert.ok(spans.some((body) => body.includes('chat_completion')), 'no span was exported')
  assert.ok(spans.some((body) => body.includes('gen_ai.usage.total_tokens')), 'spans carry token counts')
  for (const body of spans) assert.doesNotMatch(body, new RegExp(`${PROMPT}|${ANSWER}`))
  // Python logging writes to stderr, so read both streams.
  const logs = spawnSync('docker', ['logs', NAME], { encoding: 'utf8' })
  assert.doesNotMatch(logs.stdout + logs.stderr, new RegExp(`${PROMPT}|${ANSWER}`))
  assert.doesNotMatch(await (await fetch(`${metrics}/metrics/`)).text(), new RegExp(`${PROMPT}|${ANSWER}`))
})

test('the admin UI is served, and key creation needs the master key', async () => {
  const ui = await fetch(`${base}/ui/`, { redirect: 'manual' })
  assert.ok([200, 301, 302, 307, 308].includes(ui.status), `GET /ui/ answered ${ui.status}`)
  assert.doesNotMatch(await ui.text(), /UI is disabled|DISABLE_ADMIN_UI/i)
  // The test has no database, so only the refusal is checkable here: no credential, no key.
  const anonymous = await fetch(`${base}/key/generate`, { method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}' })
  assert.equal(anonymous.status, 401)
})

test('the main port does not serve the metrics', async () => {
  const res = await fetch(`${base}/metrics/`, { redirect: 'manual' })
  assert.ok([401, 404, 307, 308].includes(res.status), `GET /metrics/ answered ${res.status}`)
  assert.doesNotMatch(await res.text(), /litellm_spend_metric|# HELP/)
})

test('the admin UI signs in through auth-api (pinned callback, PKCE, fresh state) and never by password', async () => {
  // SSO needs a database (the free tier counts its users there), so this runs a second proxy
  // against a throwaway Postgres.
  const pg = `${NAME}-pg`
  const proxy = `${NAME}-db`
  try {
    docker('run', '-d', '--name', pg, '-e', 'POSTGRES_PASSWORD=image-test', '-e', 'POSTGRES_DB=litellm', '-p', '5432', 'postgres:16-alpine')
    const pgPort = docker('port', pg, '5432/tcp').split('\n')[0].split(':').pop()
    for (const deadline = Date.now() + 60_000; ; await new Promise((resolve) => setTimeout(resolve, 1000))) {
      if (spawnSync('docker', ['exec', pg, 'pg_isready', '-U', 'postgres', '-d', 'litellm']).status === 0) break
      assert.ok(Date.now() < deadline, 'postgres did not start')
    }
    runLitellm(proxy, ['-e', `DATABASE_URL=postgresql://postgres:image-test@host.docker.internal:${pgPort}/litellm`])
    const sso = `http://127.0.0.1:${docker('port', proxy, '4000/tcp').split('\n')[0].split(':').pop()}`
    const stop = Date.now() + 280_000
    for (; Date.now() < stop; await new Promise((resolve) => setTimeout(resolve, 3000))) {
      try {
        if ((await fetch(`${sso}/health/liveliness`)).status === 200) break
      } catch {
        // not listening yet
      }
    }
    const live = await fetch(`${sso}/health/liveliness`).then((r) => r.status === 200, () => false)
    assert.ok(live, `the proxy with a database was not live:\n${spawnSync('docker', ['logs', proxy], { encoding: 'utf8' }).stderr.slice(-6000)}`)
    const start = () => fetch(`${sso}/sso/key/generate`, { redirect: 'manual' })
    const first = await start()
    assert.ok([302, 303, 307].includes(first.status), `GET /sso/key/generate answered ${first.status}: ${await first.clone().text()}`)
    const url = new URL(first.headers.get('location'))
    assert.equal(`${url.origin}${url.pathname}`, SSO_AUTHORIZE)
    assert.equal(url.searchParams.get('client_id'), 'litellm')
    assert.equal(url.searchParams.get('redirect_uri'), 'https://litellm.example.test/sso/callback')
    assert.equal(url.searchParams.get('response_type'), 'code')
    assert.equal(url.searchParams.get('code_challenge_method'), 'S256')
    assert.ok(url.searchParams.get('code_challenge'))
    assert.ok(url.searchParams.get('state'))
    const second = new URL((await start()).headers.get('location'))
    assert.notEqual(second.searchParams.get('state'), url.searchParams.get('state'))
    // No password login either: neither the master key nor a guessed password signs in.
    for (const password of [MASTER, 'admin', 'password']) {
      const res = await fetch(`${sso}/login`, {
        method: 'POST',
        headers: { 'content-type': 'application/x-www-form-urlencoded' },
        body: new URLSearchParams({ username: 'admin', password }),
        redirect: 'manual',
      })
      assert.ok(res.status >= 400 && res.status < 500 && res.status !== 404, `password login answered ${res.status}`)
      assert.equal(res.headers.get('set-cookie'), null)
    }
  } finally {
    for (const name of [proxy, pg]) {
      try {
        docker('rm', '-f', name)
      } catch {
        // already gone
      }
    }
  }
})
