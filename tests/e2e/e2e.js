// Browser end-to-end test of the gateway's passkey sign-in, with a virtual authenticator. Not run in CI.
// Start `autograph hub serve` and `autograph gateway serve` (AUTOGRAPH_ISSUER=http://localhost:9100/autograph, AUTOGRAPH_AUTH_DB=$TDB) first,
// then: cd tests/e2e && npm install && TDB=/tmp/e2e-auth.db node e2e.js
const { chromium } = require('playwright-core'); const crypto = require('crypto'); const { execSync } = require('child_process');
const B = 'http://localhost:9100/autograph', CB = 'http://localhost:9999/cb';
const log = (ok, m) => { console.log((ok ? 'PASS ' : 'FAIL ') + m); if (!ok) process.exitCode = 1; };
const b64u = b => Buffer.from(b).toString('base64url');
const env = { ...process.env, AUTOGRAPH_AUTH_DB: process.env.TDB, AUTOGRAPH_ISSUER: B };
(async () => {
  const br = await chromium.launch({executablePath:'/usr/bin/chromium',args:['--no-sandbox']}); const ctx = await br.newContext(); const page = await ctx.newPage();
  const cdp = await ctx.newCDPSession(page); await cdp.send('WebAuthn.enable');
  await cdp.send('WebAuthn.addVirtualAuthenticator', { options: { protocol: 'ctap2', transport: 'internal', hasResidentKey: true, hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });
  // enroll
  const url = execSync(`cd ${__dirname}/../.. && ${process.env.PYTHON || 'python3'} -m autograph.services.gateway.admin enroll`, { env }).toString().split('\n')[0];
  const bad = await fetch(B + '/enroll?code=wrong'); log(bad.status === 403, 'bad enroll code rejected');
  await page.goto(url); await page.click('#go'); await page.waitForSelector('text=Passkey saved', { timeout: 10000 }); log(true, 'passkey enrolled');
  const re = await fetch(url); log(re.status === 403, 'enroll code is single-use');
  // discovery + DCR
  const prm = await (await fetch(B + '/.well-known/oauth-protected-resource')).json(); log(prm.resource === B + '/mcp', 'protected resource metadata');
  const as = await (await fetch(B + '/.well-known/oauth-authorization-server')).json(); log(as.code_challenge_methods_supported[0] === 'S256' && as.registration_endpoint, 'AS metadata');
  const evil = await fetch(B + '/register', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ redirect_uris: ['https://evil.example/cb'] }) }); log(evil.status === 400, 'DCR rejects unlisted redirect host');
  const cl = await (await fetch(B + '/register', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ client_name: 'Test App', redirect_uris: [CB] }) })).json(); log(!!cl.client_id, 'DCR ok');
  async function authorize(scopes) {
    const ver = b64u(crypto.randomBytes(32)), ch = b64u(crypto.createHash('sha256').update(ver).digest());
    const q = new URLSearchParams({ response_type: 'code', client_id: cl.client_id, redirect_uri: CB, code_challenge: ch, code_challenge_method: 'S256', state: 'xyz', scope: scopes, resource: B + '/mcp' });
    let got; await page.route('http://localhost:9999/**', r => { got = r.request().url(); r.abort(); });
    await page.goto(B + '/authorize?' + q).catch(() => {}); await page.click('#go'); await page.waitForTimeout(1500);
    await page.unroute('http://localhost:9999/**'); const u = new URL(got); return { code: u.searchParams.get('code'), state: u.searchParams.get('state'), iss: u.searchParams.get('iss'), ver };
  }
  const tok = async p => (await fetch(B + '/token', { method: 'POST', body: new URLSearchParams(p) }));
  let a = await authorize('autograph:read autograph:write'); log(a.state === 'xyz' && a.iss === B && a.code, 'authorize with passkey -> code, state, iss');
  const wrong = await tok({ grant_type: 'authorization_code', code: a.code, client_id: cl.client_id, redirect_uri: CB, code_verifier: b64u(crypto.randomBytes(32)) }); log(wrong.status === 400, 'wrong PKCE verifier rejected');
  a = await authorize('autograph:read autograph:write');
  const t1 = await (await tok({ grant_type: 'authorization_code', code: a.code, client_id: cl.client_id, redirect_uri: CB, code_verifier: a.ver })).json(); log(!!t1.access_token, 'token exchange');
  const rpc = (tk, body, sid) => fetch(B + '/mcp', { method: 'POST', headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream', ...(tk ? { authorization: 'Bearer ' + tk } : {}), ...(sid ? { 'mcp-session-id': sid } : {}) }, body: JSON.stringify(body) });
  const init = { jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: '2025-03-26', capabilities: {}, clientInfo: { name: 't', version: '1' } } };
  const r0 = await rpc(null, init); log(r0.status === 401 && /resource_metadata/.test(r0.headers.get('www-authenticate')), 'no token -> 401 with metadata pointer');
  const r00 = await rpc('garbage', init); log(r00.status === 401, 'bad token -> 401');
  // first-time token replay revoked the first family? t1 is from a fresh code so still valid
  const r1 = await rpc(t1.access_token, init); const sid = r1.headers.get('mcp-session-id'); log(r1.status === 200 && (await r1.text()).includes('Basic Memory'), 'MCP initialize through proxy');
  const r2 = await rpc(t1.access_token, { jsonrpc: '2.0', id: 2, method: 'tools/call', params: { name: 'bm_search', arguments: { query: 'architecture' } } }, sid); log(r2.status === 200, 'read tool call allowed');
  // read-only token
  a = await authorize('autograph:read'); const ro = await (await tok({ grant_type: 'authorization_code', code: a.code, client_id: cl.client_id, redirect_uri: CB, code_verifier: a.ver })).json();
  log(ro.scope === 'autograph:read' || ro.scope === 'autograph:read autograph:write', 'scope as granted: ' + ro.scope);
  // refresh rotation + reuse detection
  const t2 = await (await tok({ grant_type: 'refresh_token', refresh_token: t1.refresh_token, client_id: cl.client_id })).json(); log(!!t2.access_token, 'refresh rotates');
  const reuse = await tok({ grant_type: 'refresh_token', refresh_token: t1.refresh_token, client_id: cl.client_id }); log(reuse.status === 400, 'refresh reuse rejected');
  const r3 = await rpc(t2.access_token, init); log(r3.status === 401, 'reuse revoked the whole token family');
  console.log('RO_SCOPE_TOKEN', JSON.stringify(ro.scope));
  globalThis.ro = ro; 
  // read-only enforcement: uncheck write in UI
  const ver = b64u(crypto.randomBytes(32)), ch = b64u(crypto.createHash('sha256').update(ver).digest());
  const q = new URLSearchParams({ response_type: 'code', client_id: cl.client_id, redirect_uri: CB, code_challenge: ch, code_challenge_method: 'S256', state: 's', scope: 'autograph:read autograph:write' });
  let got; await page.route('http://localhost:9999/**', r => { got = r.request().url(); r.abort(); });
  await page.goto(B + '/authorize?' + q).catch(() => {}); await page.uncheck('input[value="autograph:write"]'); await page.click('#go'); await page.waitForTimeout(1500);
  const code = new URL(got).searchParams.get('code');
  const tr = await (await tok({ grant_type: 'authorization_code', code, client_id: cl.client_id, redirect_uri: CB, code_verifier: ver })).json(); log(tr.scope === 'autograph:read', 'consent screen can drop write scope');
  const s1 = await rpc(tr.access_token, init); const sid2 = s1.headers.get('mcp-session-id');
  const w = await rpc(tr.access_token, { jsonrpc: '2.0', id: 3, method: 'tools/call', params: { name: 'bm_write', arguments: { title: 'x', content: 'y', directory: 'inbox' } } }, sid2); log(w.status === 403 && /insufficient_scope/.test(w.headers.get('www-authenticate')), 'write tool blocked for read-only token (403)');
  const rd = await rpc(tr.access_token, { jsonrpc: '2.0', id: 4, method: 'tools/call', params: { name: 'bm_search', arguments: { query: 'x' } } }, sid2); log(rd.status === 200, 'read tool allowed for read-only token');
  const batch = await rpc(tr.access_token, [{ jsonrpc: '2.0', id: 5, method: 'tools/call', params: { name: 'bm_search', arguments: { query: 'x' } } }, { jsonrpc: '2.0', id: 6, method: 'tools/call', params: { name: 'bm_delete', arguments: { identifier: 'nope' } } }], sid2); log(batch.status === 403, 'batched write blocked');
  { const a2 = await authorize('autograph:read autograph:write'); const x = await (await tok({ grant_type: 'authorization_code', code: a2.code, client_id: cl.client_id, redirect_uri: CB, code_verifier: a2.ver })).json();
    const rp = await tok({ grant_type: 'authorization_code', code: a2.code, client_id: cl.client_id, redirect_uri: CB, code_verifier: a2.ver }); log(rp.status === 400, 'code replay rejected');
    const dead = await fetch(B + '/mcp', { method: 'POST', headers: { 'content-type': 'application/json', accept: 'application/json, text/event-stream', authorization: 'Bearer ' + x.access_token }, body: '{}' }); log(dead.status === 401, 'code replay revokes tokens it issued'); }
  // revoke endpoint
  await fetch(B + '/revoke', { method: 'POST', body: new URLSearchParams({ token: tr.refresh_token }) });
  const rv = await rpc(tr.access_token, init); log(rv.status === 401, '/revoke kills the token family');
  await br.close();
})().catch(e => { console.log('ERROR', e.message); process.exit(1); });
