import assert from 'node:assert/strict'
import { createHash, randomUUID } from 'node:crypto'
import { EventEmitter, on, once } from 'node:events'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { setTimeout as delay } from 'node:timers/promises'

import { DialogueClient } from '../dist/electron/dialogue.js'

const token = 'x'.repeat(43)
const scope = 'desktop:' + randomUUID()
const jsonHeaders = { 'Content-Type': 'application/json' }

function respond(response, status, data) {
  response.writeHead(status, jsonHeaders).end(JSON.stringify(data))
}

function accepted(seq = 1) {
  return {
    job_id: randomUUID(), event_id: randomUUID(), scope_seq: seq, scope_id: scope,
    response_id: randomUUID(), segment_id: randomUUID(),
  }
}

function frame(job, seq, type, extra = {}) {
  return {
    job_id: job.job_id, reply_to_event_id: job.event_id, scope_id: scope,
    response_id: job.response_id, segment_id: job.segment_id, seq, type, ...extra,
  }
}

function send(socket, value) {
  const payload = Buffer.from(JSON.stringify(value))
  const header = payload.length < 126
    ? Buffer.from([0x81, payload.length])
    : Buffer.from([0x81, 126, payload.length >>> 8, payload.length & 255])
  socket.write(Buffer.concat([header, payload]))
}

function upgrade(request, socket) {
  assert.equal(request.headers.authorization, 'Bearer ' + token)
  assert.equal(request.headers.origin, undefined)
  assert.ok(!request.url.includes(token))
  const accept = createHash('sha1').update(
    request.headers['sec-websocket-key'] + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11',
  ).digest('base64')
  socket.write('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n' +
    'Sec-WebSocket-Accept: ' + accept + '\r\n\r\n')
  socket.once('data', () => socket.end(Buffer.from([0x88, 0])))
}

async function fixture(context, requestHandler, streamHandler) {
  const sockets = new Set()
  const server = createServer(async (request, response) => {
    assert.equal(request.headers.authorization, 'Bearer ' + token)
    assert.equal(request.headers.origin, undefined)
    const url = new URL(request.url, 'http://127.0.0.1')
    if (request.method === 'GET' && url.pathname === '/api/v1/events' &&
        url.searchParams.get('after_seq') === String(Number.MAX_SAFE_INTEGER)) {
      respond(response, 200, { scope_id: scope, next_seq: Number.MAX_SAFE_INTEGER, events: [] })
      return
    }
    await requestHandler(request, response, url)
  }).listen(0, '127.0.0.1')
  server.on('connection', socket => {
    sockets.add(socket)
    socket.on('close', () => sockets.delete(socket))
  })
  if (streamHandler) server.on('upgrade', streamHandler)
  await once(server, 'listening')

  const root = await mkdtemp(join(tmpdir(), 'workbench-dialogue-'))
  const config = join(root, 'desktop.json')
  await writeFile(join(root, 'fixture.token'), token)
  await writeFile(config, JSON.stringify({ port: server.address().port, token_file: 'fixture.token' }))
  const events = new EventEmitter()
  const client = new DialogueClient(config, update => events.emit('update', update))
  context.after(async () => {
    client.dispose()
    for (const socket of sockets) socket.destroy()
    await new Promise(resolve => server.close(resolve))
    await rm(root, { recursive: true, force: true })
  })
  return {
    client,
    async waitFor(status, seq) {
      for await (const [update] of on(events, 'update', { signal: AbortSignal.timeout(5_000) })) {
        if (update.status === status && (seq === undefined || update.seq === seq)) return update
      }
    },
    events,
  }
}

test('prevents overlapping submits and verifies an unknown result with the same key and text', async context => {
  const job = accepted()
  const submissions = []
  let state = 'drop'
  const { client } = await fixture(context, async (request, response, url) => {
    assert.equal(url.pathname, '/api/v1/events')
    const chunks = []
    for await (const chunk of request) chunks.push(chunk)
    submissions.push(JSON.parse(Buffer.concat(chunks)))
    switch (state) {
      case 'drop': request.socket.destroy(); break
      case 'full': respond(response, 429, { secret: token }); break
      case 'offline': respond(response, 503, { secret: token }); break
      case 'invalid': respond(response, 202, { job_id: '../fixture.token', secret: token }); break
      default: respond(response, 202, job)
    }
  })
  const key = randomUUID()
  const first = client.submit('  中文确认  ', key)
  await assert.rejects(client.submit('中文确认', key), /当前/)
  assert.match((await first).message, /尚未确认/)
  state = 'full'
  assert.match((await client.submit('不同消息', randomUUID())).message, /队列已满/)
  state = 'offline'
  assert.match((await client.submit('另一条消息', randomUUID())).message, /主模型未就绪/)
  state = 'invalid'
  const invalid = await client.submit('中文确认', key)
  assert.equal(invalid.status, 'unknown')
  assert.ok(!invalid.message.includes(token))
  state = 'ok'
  assert.deepEqual(await client.submit('中文确认', key), {
    status: 'accepted', jobId: job.job_id, eventId: job.event_id, scopeSeq: 1,
  })
  assert.deepEqual(submissions[0], { text: '中文确认', idempotency_key: key })
  assert.deepEqual(submissions[0], submissions[4])
  await assert.rejects(client.watch(randomUUID()), /不属于/)
  await assert.rejects(client.cancel('../../fixture.token'), /不属于/)
})

test('checked scope and cursor bind paged history, preserving plain text and reply IDs', async context => {
  const requests = []
  const user = accepted()
  const assistant = accepted(21)
  const rows = Array.from({ length: 20 }, (_, index) => ({
    scope_id: scope, scope_seq: index + 1, event_id: index === 19 ? user.event_id : randomUUID(),
    role: 'user', reply_to_event_id: null, status: 'succeeded',
    parts: [{ type: 'text', text: '<img src=x>' }],
  }))
  const reply = {
    ...rows[0], scope_seq: 21, event_id: assistant.event_id, role: 'assistant', reply_to_event_id: user.event_id,
  }
  const { client } = await fixture(context, (_request, response, url) => {
    requests.push(url)
    const seq = Number(url.searchParams.get('after_seq'))
    const page = seq === 0 ? rows : seq === 20 ? [reply] : [{ ...reply, scope_seq: 22, role: 'system' }]
    respond(response, 200, { scope_id: scope, events: page, next_seq: page.at(-1).scope_seq })
  })
  const first = await client.history(0)
  assert.equal(first.events[0].text, '<img src=x>')
  assert.equal(first.hasMore, true)
  const second = await client.history(first.nextSeq)
  assert.equal(second.events[0].replyToEventId, user.event_id)
  assert.equal(second.nextSeq, 21)
  assert.equal(second.hasMore, false)
  assert.equal(requests[1].searchParams.get('scope_id'), scope)
  await assert.rejects(client.history(21), /无效/)
  await assert.rejects(client.history('0&scope_id=other'), /游标/)
})

test('reconnects from the last frame, drops previous job and repeated fragments, then cancels and sends again', {
  timeout: 8_000,
}, async context => {
  let job = accepted()
  const cursors = []
  let live
  let firstSocket
  let closed = 0
  let allClosed
  const closedSockets = new Promise(resolve => { allClosed = resolve })
  let cancelling = false
  const { client, waitFor, events } = await fixture(context, (request, response, url) => {
    if (url.pathname === '/api/v1/events') {
      request.resume()
      respond(response, 202, job)
    } else {
      assert.equal(url.pathname, '/api/v1/jobs/' + job.job_id + '/cancel')
      cancelling = true
      send(live, frame(job, 4, 'cancelling'))
      send(live, frame(job, 5, 'cancelled'))
      respond(response, 200, { status: 'cancelling', job_id: job.job_id })
    }
  }, (request, socket) => {
    upgrade(request, socket)
    socket.on('close', () => {
      if (++closed === 3) allClosed()
    })
    const url = new URL(request.url, 'http://127.0.0.1')
    assert.equal(url.pathname, '/api/v1/stream')
    assert.equal(url.searchParams.get('job_id'), job.job_id)
    cursors.push(url.searchParams.get('after_seq'))
    if (cursors.length === 1) firstSocket = socket
    if (cursors.length === 2) {
      live = socket
      send(socket, frame(job, 2, 'text_delta', { text: '重复' }))
      send(socket, frame(accepted(), 3, 'text_delta', { text: '旧任务' }))
      send(socket, frame(job, 3, 'text_delta', { text: '续传' }))
    } else {
      send(socket, frame(job, 1, 'running'))
      send(socket, frame(job, 2, 'text_delta', { text: '文字' }))
      if (cancelling) {
        send(socket, frame(job, 3, 'completed', { event_id: randomUUID(), scope_seq: 3, text: '文字' }))
      }
    }
  })
  const sent = await client.submit('第一轮', randomUUID())
  const resumed = waitFor('running', 3)
  // Break TCP after delivery of the first partial.
  events.on('update', update => {
    if (update.seq === 2 && cursors.length === 1) firstSocket.destroy()
  })
  await assert.rejects(client.watch(randomUUID()), /不属于/)
  const cancelled = waitFor('cancelled')
  await client.watch(sent.jobId)
  assert.equal((await resumed).text, '文字续传')
  assert.deepEqual(cursors, ['0', '2'])
  await client.cancel(sent.jobId)
  assert.equal((await cancelled).text, '')
  job = accepted(2)
  const next = await client.submit('第二轮', randomUUID())
  const completed = waitFor('completed')
  await client.watch(next.jobId)
  const reply = await completed
  assert.equal(reply.text, '文字')
  assert.equal(reply.responseId, job.response_id)
  assert.equal(reply.segmentId, job.segment_id)
  await closedSockets
})

test('disposing a window closes its subscription and leaves the core job alone', async context => {
  const job = accepted()
  const methods = []
  let close
  const socketClosed = new Promise(resolve => { close = resolve })
  const { client, waitFor } = await fixture(context, (request, response) => {
    methods.push(request.url)
    request.resume()
    respond(response, 202, job)
  }, (request, socket) => {
    upgrade(request, socket)
    socket.once('close', close)
    send(socket, frame(job, 1, 'running'))
  })
  const { jobId } = await client.submit('关闭窗口', randomUUID())
  const running = waitFor('running', 1)
  await client.watch(jobId)
  await running
  client.dispose()
  await socketClosed
  assert.deepEqual(methods, ['/api/v1/events'])
})

test('stream redirects never leave the configured endpoint and close cancels the pending reconnect', async context => {
  const job = accepted()
  let attempts = 0
  let forwarded = 0
  const target = createServer((_request, response) => {
    forwarded++
    response.end()
  }).listen(0, '127.0.0.1')
  target.on('upgrade', (_request, socket) => {
    forwarded++
    socket.destroy()
  })
  await once(target, 'listening')
  context.after(() => new Promise(resolve => target.close(resolve)))
  const { client, waitFor } = await fixture(context, (request, response) => {
    request.resume()
    respond(response, 202, job)
  }, (_request, socket) => {
    attempts++
    socket.end('HTTP/1.1 302 Found\r\nContent-Length: 0\r\n' +
      'Location: ws://127.0.0.1:' + target.address().port + '/redirect\r\n\r\n')
  })
  const { jobId } = await client.submit('连接检查', randomUUID())
  const reconnecting = waitFor('reconnecting')
  await client.watch(jobId)
  await reconnecting
  client.dispose()
  await delay(300)
  assert.equal(attempts, 1)
  assert.equal(forwarded, 0)
})
