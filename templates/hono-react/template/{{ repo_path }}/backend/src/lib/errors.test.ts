import { Effect } from 'effect'
import { describe, expect, it } from 'vitest'
import { DatabaseError, DuplicateError, NotFoundError, ValidationError } from './errors'

describe('domain errors', () => {
  it('NotFoundError names the resource and the id', () => {
    const error = new NotFoundError({ resource: 'Order', id: '42' })

    expect(error.message).toBe('Order not found: 42')
    expect(error._tag).toBe('NotFoundError')
  })

  it('each error is discriminated by its tag at the route edge', async () => {
    const recovered = await Effect.runPromise(
      Effect.fail(new DuplicateError({ message: 'taken' })).pipe(
        Effect.catchTag('DuplicateError', e => Effect.succeed(`409: ${e.message}`))
      )
    )

    expect(recovered).toBe('409: taken')
    expect(new ValidationError({ message: 'bad', field: 'email' })._tag).toBe('ValidationError')
    expect(new DatabaseError({ message: 'down' })._tag).toBe('DatabaseError')
  })
})
