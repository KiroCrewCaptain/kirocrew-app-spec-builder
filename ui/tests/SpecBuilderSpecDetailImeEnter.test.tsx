// The Enter that confirms an IME conversion must not commit the spec's label or
// the copy's name half-typed. The copy's name IS the new spec's directory and
// branch, so a half-typed one leaves a wrongly named spec behind. Each case fires
// the composing Enter one way a browser sends it, then a plain Enter as the
// control; Escape and blur keep their old behaviour.
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import React from 'react'
import { render, screen, waitFor, fireEvent, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('../src/host/useIsMobile', () => ({ useIsMobile: () => false }))

vi.mock('../src/components/ChatColumn', () => ({ default: () => <div data-testid="chat-column" /> }))
vi.mock('../src/components/DocView', () => ({ default: () => <div data-testid="doc-view" /> }))
vi.mock('../src/components/SpecStatePanel', () => ({ default: () => <div /> }))

import SpecDetail from '../src/components/SpecDetail'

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

/** Stub fetch: GET answers with the spec record, writes are recorded. */
function installFetch() {
  vi.stubGlobal('fetch', vi.fn().mockImplementation((url: string, init?: RequestInit) => {
    const method = init?.method || 'GET'
    if (method !== 'GET') {
      calls.push({ url, method, body: String(init?.body ?? '') })
      return Promise.resolve(okRes(url.includes('/duplicate') ? '{"name":"checkout-v2"}' : '{"ok":true}'))
    }
    return Promise.resolve(okRes(JSON.stringify(BASE)))
  }))
}

/** Render, then wait for the spec record: the header's title button and overflow
 *  menu act on it only once it has landed. */
async function renderLoadedDetail() {
  render(
    <QueryClientProvider client={queryClient}>
      <SpecDetail name="checkout" setErr={() => {}} />
    </QueryClientProvider>,
  )
  await screen.findByTestId('chat-column')
}

type User = ReturnType<typeof userEvent.setup>

const EDITORS = [
  {
    editor: 'duplicate-name',
    form: 'duplicate-form',
    write: '/duplicate',
    field: 'new_name',
    open: async (user: User) => {
      await user.click(await screen.findByRole('button', { name: /more actions/i }))
      await user.click(await screen.findByRole('menuitem', { name: /duplicate this spec/i }))
      return screen.findByRole('textbox', { name: /name for the copy/i })
    },
  },
  {
    editor: 'label',
    form: 'title-form',
    write: '/title',
    field: 'title',
    open: async (user: User) => {
      await user.click(await screen.findByRole('button', { name: 'checkout' }))
      return screen.findByRole('textbox', { name: /spec label/i })
    },
  },
] as const

const COMPOSING_ENTERS = [
  ['isComposing', (el: HTMLElement) => { fireEvent.keyDown(el, { key: 'Enter', isComposing: true }) }],
  ['keyCode 229', (el: HTMLElement) => { fireEvent.keyDown(el, { key: 'Enter', keyCode: 229 }) }],
  ['inside compositionstart/compositionend', (el: HTMLElement) => {
    fireEvent.compositionStart(el)
    fireEvent.keyDown(el, { key: 'Enter' })
    fireEvent.compositionEnd(el)
  }],
  ['right after compositionend, as WebKit sends it', (el: HTMLElement) => {
    fireEvent.compositionStart(el)
    fireEvent.compositionEnd(el)
    fireEvent.keyDown(el, { key: 'Enter' })
  }],
] as const

const CASES = EDITORS.flatMap((ed) => COMPOSING_ENTERS.map(([how, enter]) => [ed.editor, how, ed, enter] as const))

const wrote = (path: string) => calls.some((c) => c.url.includes(path))

/** A write starts a microtask or two after the key, so drain the queue first.
 *  The 50 ms also outlasts the guard's post-compositionend window, so the
 *  control Enter that follows is a plain one. */
const settle = () => act(async () => { await vi.advanceTimersByTimeAsync(50) })

beforeEach(() => {
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  calls = []
  localStorage.clear()
  vi.useFakeTimers({ shouldAdvanceTime: true })
  installFetch()
})

afterEach(() => {
  vi.clearAllTimers()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('the spec header editors', () => {
  it.each(CASES)('%s: a composing Enter (%s) commits nothing; a plain Enter commits', async (_editor, _how, ed, enter) => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    await renderLoadedDetail()
    const input = await ed.open(user)
    fireEvent.change(input, { target: { value: 'checkout-v' } })
    enter(input)
    await settle()
    expect(wrote(ed.write)).toBe(false)
    expect(screen.getByTestId(ed.form)).toBeInTheDocument()

    fireEvent.change(input, { target: { value: 'checkout-v2' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(wrote(ed.write)).toBe(true))
    const request = calls.find((c) => c.url.includes(ed.write))
    expect(JSON.parse(request?.body || '{}')[ed.field]).toBe('checkout-v2')
    expect(screen.queryByTestId(ed.form)).not.toBeInTheDocument()
  })

  it.each(EDITORS.map((ed) => [ed.editor, ed] as const))('%s: blur keeps the editor open, Escape closes it, neither commits', async (_editor, ed) => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    await renderLoadedDetail()
    const input = await ed.open(user)
    fireEvent.change(input, { target: { value: 'checkout-v' } })
    fireEvent.blur(input)
    await settle()
    expect(screen.getByTestId(ed.form)).toBeInTheDocument()

    fireEvent.keyDown(input, { key: 'Escape' })
    await settle()
    expect(screen.queryByTestId(ed.form)).not.toBeInTheDocument()
    expect(wrote(ed.write)).toBe(false)
  })
})
