import { MantineProvider } from '@mantine/core'
import { RouterProvider, createMemoryHistory } from '@tanstack/react-router'
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { router } from './router'

describe('router', () => {
  it('renders the home page inside the app shell at /', async () => {
    router.update({ history: createMemoryHistory({ initialEntries: ['/'] }) })
    render(
      <MantineProvider>
        <RouterProvider router={router} />
      </MantineProvider>
    )
    expect(await screen.findByRole('heading')).toBeTruthy()
    expect(screen.getByRole('main')).toBeTruthy()
  })
})
