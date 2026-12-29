import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { createRequire } from 'node:module'
import { snapshotWAL, quickCheck } from '../engine/refresh/refresh.mjs'

const require = createRequire(import.meta.url)
const { DatabaseSync } = require('node:sqlite')

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'wx-refresh-test-'))
try {
  // 1. Stable snapshot copies main + WAL once.
  const db = path.join(tmp, 'main.db')
  fs.writeFileSync(db, 'main-data')
  fs.writeFileSync(`${db}-wal`, 'wal-data')
  const target1 = path.join(tmp, 'snap1.db')
  const r1 = snapshotWAL(db, target1, { sleepFn: () => {} })
  assert.equal(r1.attempts, 1)
  assert.equal(fs.readFileSync(target1, 'utf8'), 'main-data')
  assert.equal(fs.readFileSync(`${target1}-wal`, 'utf8'), 'wal-data')

  // Missing WAL must remove any stale target WAL.
  const targetNoWal = path.join(tmp, 'snap2.db')
  fs.writeFileSync(`${targetNoWal}-wal`, 'stale')
  fs.rmSync(`${db}-wal`)
  snapshotWAL(db, targetNoWal, { sleepFn: () => {} })
  assert.equal(fs.existsSync(`${targetNoWal}-wal`), false)

  // 2. A stamp change between copies discards the snapshot and retries.
  fs.writeFileSync(db, 'main-v2')
  fs.writeFileSync(`${db}-wal`, 'wal-v2')
  const target2 = path.join(tmp, 'snap3.db')
  const stamps = ['d1', 'w1', 'd2', 'w1', 'd2', 'w1', 'd2', 'w1']
  let stampIdx = 0
  let copies = 0
  let races = 0
  const r2 = snapshotWAL(db, target2, {
    retries: 3,
    stampFn: () => stamps[stampIdx++],
    copyFn: (src, dst) => {
      copies += 1
      fs.copyFileSync(src, dst)
      fs.copyFileSync(`${src}-wal`, `${dst}-wal`)
    },
    sleepFn: () => {},
    onRace: () => { races += 1 },
  })
  assert.equal(r2.attempts, 2)
  assert.equal(copies, 2)
  assert.equal(races, 1)
  assert.equal(fs.readFileSync(target2, 'utf8'), 'main-v2')

  // 3. Persistent race throws SNAPSHOT_UNSTABLE after retries.
  let n = 0
  let copies3 = 0
  assert.throws(
    () => snapshotWAL(db, path.join(tmp, 'snap4.db'), {
      retries: 2,
      stampFn: () => `always-${n++}`,
      copyFn: (src, dst) => { copies3 += 1; fs.copyFileSync(src, dst) },
      sleepFn: () => {},
    }),
    (err) => err && err.code === 'SNAPSHOT_UNSTABLE',
  )
  assert.equal(copies3, 2)

  // 4. quick_check accepts a valid SQLite DB and rejects garbage/corruption.
  const valid = path.join(tmp, 'valid.sqlite')
  const sdb = new DatabaseSync(valid)
  sdb.exec('CREATE TABLE t(id INTEGER PRIMARY KEY, v TEXT); INSERT INTO t(v) VALUES (\'ok\')')
  sdb.close()
  const qcValid = quickCheck(valid)
  assert.equal(qcValid.ok, true, qcValid.result)

  const bad = path.join(tmp, 'bad.sqlite')
  fs.writeFileSync(bad, Buffer.alloc(8192, 0x41))
  const qcBad = quickCheck(bad)
  assert.equal(qcBad.ok, false, 'garbage file must fail quick_check')

  console.log('refresh helpers OK')
} finally {
  fs.rmSync(tmp, { recursive: true, force: true })
}
