// A release PR merges itself only when every change in it is an hourly model refresh; any other
// change waits for the owner. The subjects below are synthetic, so no real history is pinned.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const SCRIPT = fileURLToPath(new URL('../scripts/refresh-only-release.sh', import.meta.url))
const REFRESH = 'fix(models): refresh the generated model deployments'
const verdict = (subjects) => spawnSync('sh', [SCRIPT], { input: subjects.join('\n') + '\n' }).status

test('a release of refreshes only merges itself', () => {
  assert.equal(verdict([`${REFRESH} (#12)`, `${REFRESH} (#13)`]), 0)
  assert.equal(verdict([REFRESH]), 0)
})

test('a release with any other change waits for the owner', () => {
  assert.equal(verdict([`${REFRESH} (#12)`, 'fix(catalog): something else (#14)']), 1)
  assert.equal(verdict(['feat: a feature (#15)']), 1)
  assert.equal(verdict([`${REFRESH} (#12) and more`]), 1)
})

test('a release with no change waits', () => {
  assert.equal(verdict([]), 1)
})
