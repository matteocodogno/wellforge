// WF-024 benchmark task 2 — held-out acceptance test. Never shown to the agent; copied into
// backend/src/ by the harness after the run and executed there.
import { describe, expect, it } from 'vitest'
import { createApp } from './app'

const get = (q: string) => createApp().request(`/greeting${q}`)

describe('GET /greeting (held-out acceptance)', () => {
  it('greets by name', async () => {
    const res = await get('?name=Ada')
    expect(res.status).toBe(200)
    expect(await res.json()).toEqual({ message: 'Hello, Ada!' })
  })

  it('trims surrounding whitespace', async () => {
    const res = await get('?name=%20%20Ada%20')
    expect(res.status).toBe(200)
    expect(await res.json()).toEqual({ message: 'Hello, Ada!' })
  })

  it('accepts exactly 50 characters', async () => {
    const name = 'a'.repeat(50)
    const res = await get(`?name=${name}`)
    expect(res.status).toBe(200)
    expect(await res.json()).toEqual({ message: `Hello, ${name}!` })
  })

  for (const [label, q] of [
    ['a missing name', ''],
    ['an empty name', '?name='],
    ['a whitespace-only name', '?name=%20%20%20'],
    ['a 51-character name', `?name=${'a'.repeat(51)}`],
  ] as const) {
    it(`refuses ${label} with the standard validation error`, async () => {
      const res = await get(q)
      expect(res.status).toBe(400)
      const body = await res.json()
      expect(body.error).toBe('Validation failed')
      expect(Array.isArray(body.issues)).toBe(true)
    })
  }

  it('documents the route in the OpenAPI document', async () => {
    const res = await createApp().request('/openapi.json')
    const doc = await res.json()
    expect(Object.keys(doc.paths)).toContain('/greeting')
    expect(doc.paths['/greeting'].get).toBeDefined()
  })
})
