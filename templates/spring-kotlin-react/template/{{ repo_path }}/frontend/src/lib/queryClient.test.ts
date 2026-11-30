import { describe, expect, it } from 'vitest'
import { queryClient } from './queryClient'

describe('queryClient', () => {
  it('caches for five minutes and retries twice by default', () => {
    const queries = queryClient.getDefaultOptions().queries

    expect(queries?.staleTime).toBe(5 * 60 * 1000)
    expect(queries?.retry).toBe(2)
  })
})
