// Runs the QQ project's real event pump and routing code with its own offline DSH/QQ fixture.
import assert from 'node:assert/strict';
import { copyFileSync, existsSync, readFileSync, unlinkSync } from 'node:fs';
import path from 'node:path';
import { setTimeout as sleep } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';

const [peer, mode, key] = process.argv.slice(2);
const { bridgeHarness } = await import(pathToFileURL(path.join(peer, 'scripts/audit-bridge-harness.mjs')));
const roleCard = await import(pathToFileURL(path.join(peer, 'src/role-card.js')));
const [kind, recipient] = key.split(':');
const nativeRole = 'NATIVE-ROLE-TEAL';
const nativeMemory = 'NATIVE-MEMORY-AMBER';
const tableText = 'From the table only';
const qqText = 'From QQ only';
const h = await bridgeHarness({
  globals: { ...roleCard },
  config: { allow: { private: ['789'], groups: ['456'] }, ackMessage: '', sendDelayMs: 0,
    socialV2: { agentPreset: 'qq-chat-v2', proactive: { enabled: false } } },
  files: { 'roles/Teal.md': nativeRole, 'state/current-role.json': { role: 'Teal', mode: 'active' } },
});
const wait = async (fn, what) => {
  const end = Date.now() + 17000;
  while (Date.now() < end) {
    const result = fn();
    if (result) return result;
    await sleep(35);
  }
  const syntheticLog = path.join(h.temp, 'state/bridge.log');
  const tail = existsSync(syntheticLog) ? readFileSync(syntheticLog, 'utf8').split('\n').filter(l => l.includes('[幕间]')).slice(-4).join('\n') : '';
  throw new Error('Timed out: ' + what + '\n' + tail);
};

let wakeMux;
const frames = [];
let server;
try {
  h.setMode(mode);
  const sessionId = await h.ensureSession(key);
  const peerSessionCount = h.calls.created.length;
  assert.equal(peerSessionCount, 1);
  const st = h.getSocialV2State(key);
  st.activeTopics = [{ text: nativeMemory }];
  h.api.events.mux = async function* () {
    for (;;) {
      if (!frames.length) await new Promise(resolve => { wakeMux = resolve; });
      while (frames.length) yield { payload: frames.shift() };
    }
  };
  const put = (frame) => { frames.push(frame); wakeMux?.(); wakeMux = null; };
  let seq = 0;
  const records = [];
  let heldFrames = null;
  const baseCall = h.api.callUnary;
  h.api.callUnary = async (method, ...args) => method === 'session/page'
    ? {result:{ok:true,value:{records}}} : baseCall(method, ...args);
  const event = (type, data) => {
    const record = { type, data, seq: ++seq };
    records.push({type:'event',event:record});
    const frame = { type:'session/event', sessionId, event:record };
    if (heldFrames) heldFrames.push(frame);
    else put(frame);
  };
  const begin = (turn, rpcId) => {
    event('turn/start', { turn });
    event('user/message', { source: { kind: 'user', rpcId }, content: [{ type: 'text', text: 'synthetic' }] });
  };
  const end = (turn, text) => {
    event('assistant/message', { turn, message: { content: [{ type: 'text', text }] } });
    event('turn/end', { turn, reason: { kind: 'completed' } });
  };

  void h.pumpMux();
  put({ type: 'session/snapshot', sessionId, snapshot: {records: []} });
  const consoleServer = h.startConsoleServer();
  server = consoleServer;
  if (!server.listening) await new Promise(resolve => server.once('listening', resolve));
  const localApi = async (route, body) => fetch(`http://127.0.0.1:${server.address().port}${route}`, {
    method: body ? 'POST' : 'GET',
    headers: { 'x-console-token': 'fixture-console-token', 'x-agent-call': '1',
      'x-agent-token': st.agentToken, 'content-type': 'application/json' },
    ...(body ? { body: JSON.stringify(body) } : {}),
  });
  // Native chat sends through the bot client. Simulation v2 sends OneBot segments via HTTP.
  const messages = () => [
    ...h.calls.sent.filter(m => m.kind === kind && String(m.id) === recipient).map(m => m.text),
    ...h.calls.http.filter(m => m.url.endsWith(`/send_${kind}_msg`) &&
        String(m.body[kind === 'group' ? 'group_id' : 'user_id']) === recipient)
      .map(m => m.body.message),
  ].map(body => JSON.stringify(body));

  // A QQ task is already running when the tabletop integration starts.
  const qqAdmission = await h.deliverPrompt(key, 'QQ-FIXTURE-INPUT');
  assert.equal(qqAdmission.ok, true);
  begin(1, 'ordinary-qq-fixture');
  copyFileSync(path.join(peer, 'state/byoh-link.json'), path.join(h.temp, 'state/byoh-link.json'));
  h.tableHost.start();
  const game = await wait(() => h.calls.prompts.find(p => p.requestId?.startsWith('loreport-byoh:')), 'accepted tabletop prompt');
  assert.equal(game.sessionId, sessionId);
  assert.equal(h.calls.prompts.find(p => !p.requestId)?.sessionId, sessionId);
  assert.equal(h.calls.created.length, peerSessionCount, 'a second DSH session was created');
  const input = game.content[0].text;
  for (const marker of [nativeRole, nativeMemory, 'EXTRA-CARD-INDIGO', 'TABLE-CUE']) assert.ok(input.includes(marker), marker);
  assert.ok(!input.includes('PRIVATE-TABLE-CLUE'));

  if (mode === 'reserved2') {
    const result = await localApi('/api/send/group', { groupId: '456', message: qqText, token: st.agentToken });
    assert.equal(result.status, 200, 'ordinary QQ user turn kept its tools');
    assert.equal((await result.json()).sent, 1);
  }
  end(1, qqText);
  if (mode === 'reserved2') heldFrames = [];
  begin(2, game.requestId);
  if (heldFrames) {
    // DSH has begun a table turn but the independent QQ event pump still sees the previous turn.
    assert.equal(h.tableHost.isGameTurn(sessionId), false);
    const early = await localApi('/api/send/group', {groupId:'456',message:'wrong-route-before-mux',token:st.agentToken});
    assert.equal(early.status, 403, 'authoritative open-turn origin takes precedence over a lagging mux');
    for (const frame of heldFrames) put(frame);
    heldFrames = null;
  }
  await wait(() => h.tableHost.isGameTurn(sessionId), 'durable tabletop origin');
  if (mode === 'reserved2') {
    const result = await localApi('/api/send/group', { groupId: '456', message: 'wrong-route', token: st.agentToken });
    assert.equal(result.status, 403, 'table reply must never be sent by the QQ tool');
  }
  end(2, JSON.stringify({ text: tableText, intents: [{op:'game.roll',data:{expression:'1d6',label:'QQ-seat-roll'}}] }));
  await wait(() => messages().some(m => m.includes(qqText)), 'native QQ reply');
  // The parent waits for the room receipt before closing stdin.
  process.stdout.write(JSON.stringify({ ok:true, sessions:h.calls.created.length }) + '\n');
  await new Promise(resolve => { process.stdin.resume(); process.stdin.once('data', resolve); });
  if (mode === 'reserved2') {
    const late = await wait(() => h.calls.prompts.find(p => p.requestId?.startsWith('loreport-byoh:')
      && p.requestId !== game.requestId), 'queued before unlink');
    unlinkSync(path.join(h.temp, 'state/byoh-link.json'));
    const journal = path.join(h.temp, 'state/byoh-host.json');
    await wait(() => JSON.parse(readFileSync(journal, 'utf8')).entries
      .some(e => e.id === late.requestId && e.closed), 'withdrawn before the model starts');
    heldFrames = [];
    begin(3, late.requestId);
    assert.equal(h.tableHost.isGameTurn(sessionId), false);
    const afterUnlink = await localApi('/api/send/group', {groupId:recipient, message:'wrong-route-after-unlink', token:st.agentToken});
    assert.equal(afterUnlink.status, 403, 'a previously queued tabletop turn keeps its origin after unlink');
    for (const frame of heldFrames) put(frame);
    heldFrames = null;
    end(3, tableText);
  }
  assert.equal(messages().filter(m => m.includes(qqText)).length, 1);
  assert.ok(!messages().some(m => m.includes(tableText) || m.includes('wrong-route')));
} finally {
  h.tableHost.stop();
  if (server) await new Promise(resolve => server.close(resolve));
  await h.close();
}
