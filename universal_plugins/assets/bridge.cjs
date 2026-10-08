'use strict'
const net = require('net')
const mineflayer = require('mineflayer')
const { Vec3 } = require('vec3')

const args = Object.fromEntries(process.argv.slice(2).reduce((acc, cur, i, all) => {
  if (cur.startsWith('--')) acc.push([cur.slice(2), all[i + 1]])
  return acc
}, []))

const emit = (event, data = {}) => process.stdout.write(JSON.stringify({ event, ...data }) + '\n')
const messages = []
let unread = 0
let lastWindow = null

const bot = mineflayer.createBot({
  host: args.host || '127.0.0.1',
  port: Number(args.port || 25565),
  username: args.username || 'Tester',
  auth: 'offline',
  version: args.version && args.version !== 'auto' ? args.version : false,
  hideErrors: true
})

const plain = (value) => {
  if (value == null) return ''
  if (typeof value === 'string') {
    const trimmed = value.trim()
    if (trimmed.startsWith('{') || trimmed.startsWith('[') || trimmed.startsWith('"')) {
      try { return plain(JSON.parse(trimmed)) } catch { return value }
    }
    return value
  }
  if (typeof value !== 'object') return String(value)
  if (Array.isArray(value)) return value.map(plain).join('')
  if (value.constructor && value.constructor.name === 'ChatMessage') return value.toString()
  if ('type' in value && 'value' in value) return plain(value.value)
  return plain(value.text ?? value[''] ?? value.translate ?? '') + (value.extra ? plain(value.extra) : '')
}

const item = (it) => it && {
  slot: it.slot,
  name: it.name,
  count: it.count,
  display: plain(it.customName) || undefined,
  lore: (it.customLore || []).map(plain).filter(Boolean)
}

const record = (type, text) => {
  if (!text) return
  messages.push({ i: messages.length, type, text })
  if (messages.length > 2000) messages.splice(0, 500)
}

bot.on('messagestr', (text, position) => record(position === 'game_info' ? 'actionbar' : position === 'chat' ? 'chat' : 'system', text))
bot.on('title', (text, type) => record(type || 'title', plain(text)))
bot.on('windowOpen', (window) => { lastWindow = window; record('window', `opened "${plain(window.title)}" (${window.inventoryStart} slots)`) })
bot.on('windowClose', () => record('window', 'closed'))
bot.on('death', () => record('system', 'bot died'))
bot.on('spawn', () => emit('spawn', { version: bot.version }))
bot.on('kicked', (reason) => emit('kicked', { reason: plain(reason) }))
bot.on('error', (err) => {
  const supported = mineflayer.supportedVersions || []
  emit('error', { message: String(err && err.message || err), supported: supported.slice(-3) })
})
bot.on('end', (reason) => { emit('end', { reason: String(reason || '') }); process.exit(0) })

const state = () => {
  const e = bot.entity
  const window = bot.currentWindow
  return {
    username: bot.username,
    version: bot.version,
    position: e && { x: +e.position.x.toFixed(2), y: +e.position.y.toFixed(2), z: +e.position.z.toFixed(2) },
    dimension: bot.game && bot.game.dimension,
    gameMode: bot.game && bot.game.gameMode,
    health: bot.health,
    food: bot.food,
    level: bot.experience && bot.experience.level,
    held: item(bot.heldItem),
    quickBar: bot.quickBarSlot,
    inventory: bot.inventory.items().map(item),
    window: window && {
      title: plain(window.title),
      type: window.type,
      size: window.inventoryStart,
      slots: window.slots.slice(0, window.inventoryStart).map((it, slot) => it && { ...item(it), slot }).filter(Boolean)
    },
    effects: Object.values(bot.entity ? bot.entity.effects || {} : {}).map((ef) => `${ef.id}:${ef.amplifier}`),
    players: Object.keys(bot.players)
  }
}

const handlers = {
  state: async () => state(),
  messages: async ({ all }) => {
    const out = messages.filter((m) => all || m.i >= unread)
    unread = messages.length ? messages[messages.length - 1].i + 1 : 0
    return out
  },
  chat: async ({ text }) => { bot.chat(text); return { sent: text } },
  click: async ({ slot, button = 0, mode = 0 }) => {
    if (!bot.currentWindow && !lastWindow) throw new Error('no window open')
    await bot.clickWindow(Number(slot), Number(button), Number(mode))
    return { clicked: Number(slot) }
  },
  close: async () => { if (bot.currentWindow) bot.closeWindow(bot.currentWindow); return { closed: true } },
  hotbar: async ({ slot }) => { bot.setQuickBarSlot(Number(slot)); return { hotbar: Number(slot) } },
  use: async () => { bot.activateItem(); setTimeout(() => bot.deactivateItem(), 250); return { used: true } },
  useBlock: async () => {
    const block = bot.blockAtCursor(5)
    if (!block) throw new Error('no block in reach')
    await bot.activateBlock(block)
    return { activated: block.name }
  },
  attack: async () => {
    const target = bot.nearestEntity((en) => en.type === 'mob' || en.type === 'player' || en.type === 'hostile' || en.type === 'animal')
    if (!target) throw new Error('no entity nearby')
    bot.attack(target)
    return { attacked: target.name || target.username }
  },
  look: async ({ x, y, z }) => { await bot.lookAt(new Vec3(Number(x), Number(y), Number(z))); return { looking: [x, y, z] } },
  quit: async () => { setTimeout(() => bot.quit('universal-plugins'), 50); return { quitting: true } }
}

const server = net.createServer((socket) => {
  let buffer = ''
  socket.on('data', async (chunk) => {
    buffer += chunk
    const nl = buffer.indexOf('\n')
    if (nl < 0) return
    let reply
    try {
      const request = JSON.parse(buffer.slice(0, nl))
      const handler = handlers[request.op]
      if (!handler) throw new Error(`unknown op ${request.op}`)
      reply = { ok: true, result: await handler(request) }
    } catch (err) {
      reply = { ok: false, error: String(err && err.message || err) }
    }
    socket.end(JSON.stringify(reply) + '\n')
  })
  socket.on('error', () => {})
})
server.listen(Number(args.control || 0), '127.0.0.1', () => emit('control', { port: server.address().port }))
