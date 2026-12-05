// A Quick plan has no design phase: its agent was told to write requirements.md and
// tasks.md and "Do NOT write design.md unless the user asks for it". The approval
// button on its requirements must therefore go to Tasks, not to Design.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React from 'react'
import { render, screen, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('../src/host/useIsMobile', () => ({ useIsMobile: () => false }))

vi.mock('../src/components/ChatColumn', () => ({
  default: ({ name }: { name: string }) => <div data-testid="chat-column" data-name={name} />,
}))

vi.mock('../src/components/DocView', () => ({
  default: ({ tab }: { tab: string }) => <div data-testid="doc-view" data-tab={tab} />,
}))

vi.mock('../src/components/SpecStatePanel', () => ({ default: () => null }))

import SpecDetail from '../src/components/SpecDetail'
import { ADVANCE_PROMPT } from '../src/prompts'

interface Call { url: string; method: string; body: string }

let queryClient: QueryClient
let calls: Call[]

const BASE = {
  name: 'checkout',
  phase: 'requirements',
  status: 'planning',
  running: false,
  working_dir: '/proj/checkout',
  spec_dir: '/proj/checkout/.kiro/specs/checkout',
  slot_key: 'spec-builder-checkout-99',
  files: { 'requirements.md': '# r' },
  docs: { 'requirements.md': { hash: 'a'.repeat(64) } },
  duplicate_supported: true,
}

const okRes = (text: string) => ({ ok: true, status: 200, text: () => Promise.resolve(text) })

function installFetch(detail: Record<string, unknown>) {
  vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string, init?: RequestInit) => {
    const method = init?.method || 'GET'
    if (method !== 'GET') {
      calls.push({ url, method, body: String(init?.body ?? '') })
      return Promise.resolve(okRes('{"ok":true}'))
    }
    return Promise.resolve(okRes(JSON.stringify(detail)))
  }))
}

function renderDetail() {
  return render(
    <QueryClientProvider client={queryClient}>
      <SpecDetail name="checkout" setErr={() => {}} />
    </QueryClientProvider>,
  )
}

async function approveRequirements() {
  fireEvent.click(await screen.findByRole('button', { name: /Approve/ }))
  await waitFor(() => expect(calls.filter((c) => c.url.includes('/message'))).toHaveLength(1))
  return JSON.parse(calls.filter((c) => c.url.includes('/message'))[0].body).text as string
}

beforeEach(() => {
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  calls = []
  localStorage.clear()
  vi.useFakeTimers({ shouldAdvanceTime: true })
})

afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('approving the requirements of each spec type', () => {
  it('labels a Quick plan\'s approval as going to Tasks', async () => {
    installFetch({ ...BASE, spec_type: 'quick' })
    renderDetail()

    expect(await screen.findByRole('button', { name: /Approve/ })).toHaveTextContent('Approve → Tasks')
  })

  it('sends a Quick plan to Tasks and never asks the agent for a design', async () => {
    installFetch({ ...BASE, spec_type: 'quick' })
    renderDetail()

    const text = await approveRequirements()

    expect(text).toBe(ADVANCE_PROMPT.quick_requirements)
    expect(text).toContain('Phase 3 (Tasks)')
    expect(text).not.toMatch(/Phase 2/)
    expect(calls.some((c) => c.url.endsWith('/approve') && JSON.parse(c.body).phase === 'requirements')).toBe(true)
    await waitFor(() => expect(screen.getByTestId('doc-view')).toHaveAttribute('data-tab', 'tasks'))
    expect(await screen.findByRole('button', { name: /Drafting tasks/ })).toBeInTheDocument()
  })

  it.each(['feature', 'bug', undefined])('still sends spec_type=%s to Design', async (specType) => {
    installFetch({ ...BASE, spec_type: specType })
    renderDetail()

    expect(await screen.findByRole('button', { name: /Approve/ })).toHaveTextContent('Approve → Design')
    const text = await approveRequirements()

    expect(text).toBe(ADVANCE_PROMPT.requirements)
    await waitFor(() => expect(screen.getByTestId('doc-view')).toHaveAttribute('data-tab', 'design'))
    expect(await screen.findByRole('button', { name: /Drafting design/ })).toBeInTheDocument()
  })
})
