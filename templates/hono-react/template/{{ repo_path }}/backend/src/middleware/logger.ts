import type { MiddlewareHandler } from 'hono'
import { logger } from '@/config/logger'

/**
 * Request logger — logs method, path, status and duration for every request.
 * The path, not the URL: a query string can carry tokens or personal data, and logs travel
 * further than the request did.
 */
export const requestLogger: MiddlewareHandler = async (c, next) => {
  const start = Date.now()
  const { method, path } = c.req

  await next()

  logger.info({
    method,
    path,
    status: c.res.status,
    duration: `${Date.now() - start}ms`,
  })
}
