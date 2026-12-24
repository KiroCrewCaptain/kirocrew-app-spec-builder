// Requirement evidence: each acceptance criterion with its tasks, tests and check.
import { describe, it, expect, vi } from 'vitest'
import React from 'react'
import { render, screen, fireEvent } from '@testing-library/react'
import EvidenceList from '../src/components/EvidenceList'
import DocView, { type DocComposer } from '../src/components/DocView'
import type { SpecDetail, SpecEvidence } from '../src/api'

const idleComposer: DocComposer = {
  sel: null, setSel: () => {}, note: null, setNote: () => {}, draft: '', setDraft: () => {},
}

const evidence: SpecEvidence = {
  criteria: [
    {
      id: '1.1', requirement: '1', requirement_title: 'Reminder', text: 'WHEN near expiry THE SYSTEM SHALL email.',
      execution: { status: 'done', done: 1, total: 1, tasks: [{ index: 0, text: 'add the job', done: true }] },
      tests: [{ file: 'tests/test_job.py', name: 'test_email [req 1.1]', status: 'pass' }],
      validation: { verdict: 'pass', reason: 'the job emails once' },
      commit: 'abc1234', stale: false, status: 'verified',
    },
    {
      id: '1.2', requirement: '1', requirement_title: 'Reminder', text: 'IF no email THEN skip.',
      execution: { status: 'todo', done: 0, total: 1, tasks: [{ index: 1, text: 'skip no-email', done: false }] },
      tests: [], validation: null, stale: false, status: 'todo',
    },
  ],
  summary: { total: 2, verified: 1, todo: 1 },
  coverage: { before: 40, after: 80, verdict: 'good' },
  unknown_refs: ['9.9'],
  untraced_tasks: [],
}

describe('EvidenceList', () => {
  it('summarizes verified criteria and collects evidence for all or one', () => {
    const onCollect = vi.fn()
    render(<EvidenceList evidence={evidence} busy={false} collecting={false} onCollect={onCollect} />)
    expect(screen.getByText('1 of 2 criteria verified')).toBeTruthy()
    expect(screen.getByText(/9\.9/)).toBeTruthy()
    expect(screen.getByText('Verified')).toBeTruthy()
    fireEvent.click(screen.getByText('Collect evidence'))
    expect(onCollect).toHaveBeenLastCalledWith()
    fireEvent.click(screen.getByLabelText('Collect evidence for 1.2'))
    expect(onCollect).toHaveBeenLastCalledWith(['1.2'])
  })

  it('expands a criterion to its tasks, tests and reason', () => {
    render(<EvidenceList evidence={evidence} busy={false} collecting={false} onCollect={() => {}} />)
    fireEvent.click(screen.getByLabelText('1.1'))
    expect(screen.getByText(/tests\/test_job\.py/)).toBeTruthy()
    expect(screen.getByText('the job emails once')).toBeTruthy()
  })

  it('refuses a pass while the agent is busy', () => {
    const onCollect = vi.fn()
    render(<EvidenceList evidence={evidence} busy collecting={false} onCollect={onCollect} />)
    fireEvent.click(screen.getByText('Collect evidence'))
    expect(onCollect).not.toHaveBeenCalled()
  })

  it('is the default requirements view in DocView, with the document one click away', () => {
    const detail: SpecDetail = { name: 's', files: { 'requirements.md': '# Requirements' }, evidence }
    render(
      <DocView detail={detail} tab="requirements" addComment={() => {}} composer={idleComposer} collectEvidence={() => {}} />,
    )
    expect(screen.getByText('1 of 2 criteria verified')).toBeTruthy()
    fireEvent.click(screen.getByText('requirements.md'))
    expect(screen.queryByText('1 of 2 criteria verified')).toBeNull()
  })
})
