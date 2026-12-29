#!/usr/bin/env node
/**
 * Standalone WeChat 4.x snapshot + SQLCipher decrypt helper for Treemoir.
 *
 * Reads the app-owned paths.json, takes consistent snapshots of the encrypted
 * contact/session/message databases and writes decrypted copies into the app
 * private plain mirror. No DSH / wechat-mcp paths are touched.
 */
import fs from 'node:fs'
import path from 'node:path'
import os from 'node:os'
import { execFileSync } from 'node:child_process'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'
import { decryptDatabase, deriveDatabaseKey, readSalt, verifyKey, PAGE_SIZE } from './sqlcipher.mjs'

const HOME = os.homedir()
function resolveAppHome() {
  const raw = process.env.TREEMOIR_HOME || process.env.WECHAT_INDEX_HOME
  if (raw) return path.resolve(raw)
  const support = path.join(HOME, 'Library/Application Support')
  const fresh = path.join(support, 'Treemoir')
  const legacy = path.join(support, 'WeChatIndex')
  const hasState = (dir) => ['runtime.json', 'config.toml', 'paths.json'].some((n) => fs.existsSync(path.join(dir, n)))
  if (hasState(fresh)) return fresh
  if (hasState(legacy)) return legacy
  return fresh
}
const APP_HOME = resolveAppHome()
const PATHS_JSON = process.env.WECHAT_INDEX_PATHS || path.join(APP_HOME, 'paths.json')
const STATE_JSON = path.join(APP_HOME, 'refresh_state.json')
const TMP_ROOT = path.join(APP_HOME, 'tmp')
const WANTED_RE = [
  /^db_storage\/contact\/contact\.db$/,
  /^db_storage\/session\/session\.db$/,
  /^db_storage\/message\/message_\d+\.db$/,
]

function fail(code, message) {
  const err = new Error(message)
  err.code = code
  return err
}

function readJson(file, fallback) {
  try {
    return JSON.parse(fs.readFileSync(file, 'utf8'))
  } catch {
    return fallback
  }
}

function writeJsonAtomic(file, value, mode = 0o600) {
  fs.mkdirSync(path.dirname(file), { recursive: true, mode: 0o700 })
  const tmp = `${file}.${process.pid}.tmp`
  fs.writeFileSync(tmp, JSON.stringify(value, null, 2), { mode })
  fs.renameSync(tmp, file)
  try {
    fs.chmodSync(file, mode)
  } catch {
    /* best effort */
  }
}

function ensurePrivateDir(dir) {
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 })
  try {
    fs.chmodSync(dir, 0o700)
  } catch {
    /* best effort */
  }
}

function normalizeMaster(input) {
  const value = String(input || '').trim().replace(/^0x/i, '')
  if (/^[0-9a-fA-F]{64}$/.test(value)) return value.toLowerCase()
  if (/^[A-Za-z0-9+/=_-]{43,44}$/.test(value)) {
    try {
      const buf = Buffer.from(value, 'base64')
      if (buf.length === 32) return buf.toString('hex')
    } catch {
      /* invalid */
    }
  }
  return null
}

function keychainMaster(service, accountId) {
  try {
    const out = execFileSync(
      '/usr/bin/security',
      ['find-generic-password', '-s', service, '-a', `wechat-account:${accountId}`, '-w'],
      { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 8000 },
    ).trim()
    const parsed = JSON.parse(out)
    const master = normalizeMaster(parsed.master)
    if (!master) return null
    return Buffer.from(master, 'hex')
  } catch {
    return null
  }
}

function listAccounts(dataRoot) {
  let entries
  try {
    entries = fs.readdirSync(dataRoot, { withFileTypes: true })
  } catch (error) {
    if (error.code === 'EPERM' || error.code === 'EACCES') {
      throw fail('DATA_ACCESS_DENIED', '无法读取微信数据目录，请给“Treemoir”授予完全磁盘访问权限')
    }
    throw fail('NO_DATA_ROOT', `找不到微信数据目录：${dataRoot}`)
  }
  return entries
    .filter((e) => e.isDirectory() && e.name.startsWith('wxid_'))
    .map((e) => e.name)
    .sort()
}

function listWantedDbs(accountDir) {
  const base = path.join(accountDir, 'db_storage')
  const out = []
  for (const rel of ['db_storage/contact/contact.db', 'db_storage/session/session.db']) {
    const full = path.join(accountDir, rel)
    if (fs.existsSync(full)) out.push({ rel, path: full })
  }
  const msgDir = path.join(base, 'message')
  if (fs.existsSync(msgDir)) {
    const names = fs.readdirSync(msgDir).filter((n) => /^message_\d+\.db$/.test(n))
    names.sort((a, b) => Number(a.match(/\d+/)[0]) - Number(b.match(/\d+/)[0]))
    for (const name of names) out.push({ rel: `db_storage/message/${name}`, path: path.join(msgDir, name) })
  }
  return out
}

function fileStamp(file) {
  try {
    // BigInt stats expose nanosecond mtime + inode: WAL rotation/checkpoint can
    // keep size+mtime similar while changing the inode, which would make a
    // torn copy look consistent.
    const st = fs.statSync(file, { bigint: true })
    return `${st.size}:${st.mtimeNs}:${st.ino}`
  } catch {
    return '-'
  }
}

function dbStamp(dbPath, stampFn = fileStamp) {
  return `${stampFn(dbPath)}|${stampFn(`${dbPath}-wal`)}`
}

function sleepMs(ms) {
  try {
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, ms)
  } catch {
    /* best effort */
  }
}

function copySnapshotFiles(dbPath, target) {
  fs.copyFileSync(dbPath, target)
  if (fs.existsSync(`${dbPath}-wal`)) fs.copyFileSync(`${dbPath}-wal`, `${target}-wal`)
  else fs.rmSync(`${target}-wal`, { force: true })
}

/**
 * Copy main DB + WAL as one consistent pair.
 *
 * WeChat may checkpoint or rotate the WAL between the two copyFileSync calls.
 * Record (size, mtime_ns, inode) of both files before and after the copy; if
 * anything changed, discard the snapshot and retry.  Only a stable pair is
 * handed to the decryptor.
 */
export function snapshotWAL(dbPath, target, opts = {}) {
  const retries = Math.max(1, intOr(opts.retries, 6))
  const stampFn = opts.stampFn || fileStamp
  const copyFn = opts.copyFn || copySnapshotFiles
  const waitFn = opts.sleepFn || sleepMs
  let lastBefore = ''
  let lastAfter = ''
  for (let attempt = 1; attempt <= retries; attempt++) {
    const before = dbStamp(dbPath, stampFn)
    copyFn(dbPath, target)
    const after = dbStamp(dbPath, stampFn)
    if (before === after) return { attempts: attempt, stamp: after }
    lastBefore = before
    lastAfter = after
    fs.rmSync(target, { force: true })
    fs.rmSync(`${target}-wal`, { force: true })
    if (opts.onRace) opts.onRace(attempt, before, after)
    if (attempt < retries) waitFn(15 * attempt)
  }
  throw fail('SNAPSHOT_UNSTABLE',
    `微信数据库在复制期间持续变化，无法取得一致快照（${path.basename(dbPath)}）：${lastBefore} -> ${lastAfter}`)
}

function intOr(value, fallback) {
  const n = Number(value)
  return Number.isFinite(n) && n > 0 ? Math.floor(n) : fallback
}

let DatabaseSync = null
try {
  const require = createRequire(import.meta.url)
  DatabaseSync = require('node:sqlite').DatabaseSync || null
} catch {
  DatabaseSync = null
}

/** Run SQLite PRAGMA quick_check on a decrypted plaintext database. */
export function quickCheck(file) {
  if (!DatabaseSync) return { ok: true, skipped: true, result: 'node:sqlite unavailable' }
  let db = null
  try {
    db = new DatabaseSync(file, { readOnly: true })
    const rows = db.prepare('PRAGMA quick_check').all()
    const vals = rows.map((r) => String(Object.values(r)[0] ?? ''))
    const ok = vals.length === 1 && vals[0].toLowerCase() === 'ok'
    return { ok, result: vals.join('; ').slice(0, 500) }
  } catch (error) {
    return { ok: false, result: String(error && error.message ? error.message : error).slice(0, 500) }
  } finally {
    if (db) {
      try { db.close() } catch { /* ignore */ }
    }
  }
}

function decryptOne(accountId, db, master, outPath, plainDir, tmpDir, opts = {}) {
  const salt = readSalt(db.path)
  const key = deriveDatabaseKey(master, salt)
  // Early HMAC check against page 1 prevents decrypting with an outdated key.
  const fd = fs.openSync(db.path, 'r')
  const page1 = Buffer.alloc(PAGE_SIZE)
  try {
    fs.readSync(fd, page1, 0, PAGE_SIZE, 0)
  } finally {
    fs.closeSync(fd)
  }
  if (!verifyKey(key, salt, page1)) {
    throw fail('KEY_INVALID', `已保存的微信密钥无法解密数据库（${db.rel}），请更新密钥`)
  }
  const snap = path.join(tmpDir, `${accountId}__${Buffer.from(db.rel).toString('hex')}`)
  const tmpOut = `${outPath}.${process.pid}.tmp`
  const attempts = Math.max(1, intOr(opts.attempts, 3))
  const waitFn = opts.sleepFn || sleepMs
  let lastError = null
  for (let attempt = 1; attempt <= attempts; attempt++) {
    try {
      snapshotWAL(db.path, snap)
      fs.mkdirSync(path.dirname(outPath), { recursive: true, mode: 0o700 })
      const info = decryptDatabase(snap, tmpOut, key, { wal: true })
      fs.chmodSync(tmpOut, 0o600)
      const check = quickCheck(tmpOut)
      if (!check.ok) {
        throw fail('QUICK_CHECK_FAILED',
          `解密后的数据库未通过完整性校验（${db.rel}）：${check.result || 'quick_check failed'}`)
      }
      fs.renameSync(tmpOut, outPath)
      return { ...info, attempts: attempt }
    } catch (error) {
      lastError = error
      // A wrong key will not heal by retrying; snapshot races / torn WAL might.
      if (error && error.code === 'KEY_INVALID') break
      fs.rmSync(tmpOut, { force: true })
      if (attempt < attempts) waitFn(20 * attempt)
    } finally {
      fs.rmSync(snap, { force: true })
      fs.rmSync(`${snap}-wal`, { force: true })
    }
  }
  throw lastError || fail('DECRYPT_FAILED', `解密失败（${db.rel}）`)
}

function main() {
  ensurePrivateDir(APP_HOME)
  const paths = readJson(PATHS_JSON, null)
  if (!paths || !paths.dataRoot || !paths.plainRoot) {
    throw fail('NO_CONFIG', '应用配置缺失，请先打开“Treemoir”应用完成初始化')
  }
  const keychainService = process.env.TREEMOIR_KEYCHAIN_SERVICE || 'com.treemoir.keys'
  const legacyServices = []
  for (const envKey of ['TREEMOIR_LEGACY_KEYCHAIN_SERVICES', 'TREEMOIR_LEGACY_KEYCHAIN_SERVICE']) {
    for (const part of String(process.env[envKey] || '').split(',')) {
      const name = part.trim()
      if (name && name !== keychainService && !legacyServices.includes(name)) legacyServices.push(name)
    }
  }
  if (paths.keychainService && paths.keychainService !== keychainService && !legacyServices.includes(paths.keychainService)) {
    legacyServices.push(paths.keychainService)
  }
  const dataRoot = paths.dataRoot
  const plainRoot = paths.plainRoot
  const accounts = listAccounts(dataRoot)
  const selected = paths.accountId && accounts.includes(paths.accountId) ? [paths.accountId] : accounts
  if (!selected.length) throw fail('NO_ACCOUNTS', '微信数据目录里没有找到已登录的账号')

  const state = readJson(STATE_JSON, { dbs: {} })
  state.dbs = state.dbs && typeof state.dbs === 'object' ? state.dbs : {}
  const tmpDir = path.join(TMP_ROOT, 'refresh')
  ensurePrivateDir(TMP_ROOT)
  ensurePrivateDir(tmpDir)
  // Remove stale snapshots from a previous interrupted refresh.
  for (const name of fs.readdirSync(tmpDir)) {
    try {
      fs.rmSync(path.join(tmpDir, name), { recursive: true, force: true })
    } catch {
      /* best effort */
    }
  }

  const changed = []
  const skipped = []
  const errors = []
  let decryptedDbs = 0
  for (const accountId of selected) {
    const accountDir = path.join(dataRoot, accountId)
    let master = keychainMaster(keychainService, accountId)
    if (!master) {
      for (const legacyService of legacyServices) {
        master = keychainMaster(legacyService, accountId)
        if (master) {
          // Copy the legacy item into the new service; keep the old entry.
          try {
            const payload = execFileSync('/usr/bin/security', ['find-generic-password', '-s', legacyService, '-a', `wechat-account:${accountId}`, '-w'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 8000 }).trim()
            execFileSync('/usr/bin/security', ['add-generic-password', '-U', '-s', keychainService, '-a', `wechat-account:${accountId}`, '-w', payload], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], timeout: 8000 })
          } catch { /* reading still works even if write-back fails */ }
          break
        }
      }
    }
    if (!master) {
      errors.push({ accountId, code: 'KEY_REQUIRED', error: '系统钥匙串中没有该账号的微信密钥，请打开应用导入或输入' })
      continue
    }
    for (const db of listWantedDbs(accountDir)) {
      const id = `${accountId}/${db.rel}`
      const stamp = dbStamp(db.path)
      const outPath = path.join(plainRoot, accountId, `${db.rel}.sqlite`)
      const prev = state.dbs[id]
      try {
        if (prev && prev.stamp === stamp && fs.existsSync(outPath) && fs.statSync(outPath).size > 0) {
          skipped.push(db.rel)
          continue
        }
        const info = decryptOne(accountId, db, master, outPath, plainRoot, tmpDir)
        state.dbs[id] = { stamp, decryptedAt: new Date().toISOString() }
        changed.push({ rel: db.rel, pages: info.pages, walFrames: info.walFrames })
        decryptedDbs++
      } catch (error) {
        errors.push({ rel: db.rel, code: error.code || 'DECRYPT_FAILED', error: error.message || String(error) })
      }
    }
  }
  state.updatedAt = new Date().toISOString()
  try {
    writeJsonAtomic(STATE_JSON, state)
  } catch (error) {
    errors.push({ code: 'STATE_WRITE_FAILED', error: error.message || String(error) })
  }
  const summary = {
    ok: errors.length === 0,
    accounts: selected.length,
    changed: changed.length,
    skipped: skipped.length,
    decryptedDbs,
    changedFiles: changed.map((c) => c.rel),
    errors,
  }
  if (errors.length) {
    console.error(JSON.stringify({ ...summary, error: errors[0].error }))
    console.log(JSON.stringify({ ...summary, error: errors[0].error }))
    process.exit(1)
  }
  console.log(JSON.stringify(summary))
}

const isMain = Boolean(process.argv[1]) && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)
if (isMain) {
  try {
    main()
  } catch (error) {
    const payload = { ok: false, code: error.code || 'REFRESH_FAILED', error: error.message || String(error) }
    console.error(JSON.stringify(payload))
    console.log(JSON.stringify(payload))
    process.exit(1)
  }
}
