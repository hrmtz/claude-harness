#!/usr/bin/env node
// gh #278: the prompt examples in harness_red_team.js must validate against the schemas they
// precede, and the validator must still reject the two retry-causing shapes.
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import vm from 'node:vm'

const WORKFLOW = fileURLToPath(new URL('../workflows/harness_red_team.js', import.meta.url))
const src = readFileSync(WORKFLOW, 'utf8')
const head = src.split('// ── Run')[0].replace(/^export const meta/m, 'const meta')
const ctx = {}
vm.runInNewContext(`${head}
this.out = { FINDINGS_SCHEMA, SYNTH_SCHEMA, FINDINGS_EXAMPLE, SYNTH_EXAMPLE, lensPrompt, LENSES }`, ctx)
const { FINDINGS_SCHEMA, SYNTH_SCHEMA, FINDINGS_EXAMPLE, SYNTH_EXAMPLE, lensPrompt, LENSES } = ctx.out

// Covers the JSON Schema subset these schemas use: type, enum, properties, required,
// additionalProperties (false or schema), items.
function errors(schema, v, path = '') {
  const t = schema.type
  if (t === 'object') {
    if (typeof v !== 'object' || v === null || Array.isArray(v)) return [`${path}: must be object`]
    const out = []
    for (const k of schema.required || []) if (!(k in v)) out.push(`${path}: missing ${k}`)
    for (const [k, x] of Object.entries(v)) {
      const sub = schema.properties?.[k]
      if (sub) out.push(...errors(sub, x, `${path}/${k}`))
      else if (schema.additionalProperties === false) out.push(`${path}/${k}: additional property`)
      else if (typeof schema.additionalProperties === 'object') out.push(...errors(schema.additionalProperties, x, `${path}/${k}`))
    }
    return out
  }
  if (t === 'array') {
    if (!Array.isArray(v)) return [`${path}: must be array`]
    return v.flatMap((x, i) => errors(schema.items, x, `${path}/${i}`))
  }
  if (t === 'number' ? typeof v !== 'number' : typeof v !== t) return [`${path}: must be ${t}`]
  if (schema.enum && !schema.enum.includes(v)) return [`${path}: not in enum`]
  return []
}

const roundTrip = (x) => JSON.parse(JSON.stringify(x))

// Examples, as rendered into the prompts, are schema-valid.
assert.deepEqual(errors(FINDINGS_SCHEMA, roundTrip(FINDINGS_EXAMPLE)), [])
assert.deepEqual(errors(SYNTH_SCHEMA, roundTrip(SYNTH_EXAMPLE)), [])
assert.deepEqual(errors(FINDINGS_SCHEMA, { ...roundTrip(FINDINGS_EXAMPLE), findings: [] }), [])
// The documented codex-failure fallback is schema-valid too.
assert.deepEqual(errors(FINDINGS_SCHEMA, { findings: [], verify_commands_executed: ['codex exec FAILED — see stdout'], overall: 'CLEAN' }), [])

// The two shapes from gh #278 are still rejected (the schema was not loosened).
const one = FINDINGS_EXAMPLE.findings[0]
assert.deepEqual(errors(FINDINGS_SCHEMA, { ...roundTrip(FINDINGS_EXAMPLE), findings: one }), ['/findings: must be array'])
assert.deepEqual(errors(FINDINGS_SCHEMA, { ...roundTrip(FINDINGS_EXAMPLE), findings: [{ ...one, source: 'lens:x' }] }), ['/findings/0/source: additional property'])
assert.deepEqual(errors(SYNTH_SCHEMA, { ...roundTrip(SYNTH_EXAMPLE), findings: [{ ...SYNTH_EXAMPLE.findings[0], source: 'codex' }] }), ['/findings/0/source: additional property'])

// Every prompt that is validated against FINDINGS_SCHEMA carries the example and the array rule.
const exampleText = JSON.stringify(FINDINGS_EXAMPLE)
for (const l of LENSES) {
  const p = lensPrompt(l)
  assert.ok(p.includes(exampleText), `lens ${l.key} lacks the example`)
  assert.ok(p.includes('ALWAYS a JSON array'), `lens ${l.key} lacks the array rule`)
}
// Codex prompt, codex relay prompt, synth prompt: example rendered via shapeRule(...).
assert.equal((src.match(/\$\{shapeRule\(FINDINGS_EXAMPLE\)\}/g) || []).length, 3)
assert.equal((src.match(/\$\{shapeRule\(SYNTH_EXAMPLE,/g) || []).length, 1)
// The old pipe-joined sketch (not schema-valid) is gone.
assert.ok(!src.includes('"severity":"CRITICAL|HIGH'))

console.log('ok test_red_team_schema_examples')
