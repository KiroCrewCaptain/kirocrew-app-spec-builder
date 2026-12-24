// EvidenceList — requirements.md as a list of acceptance criteria, each with the
// tasks, tests and validation verdict behind it. Execution comes from tasks.md;
// tests and the verdict come from the agent's .spec-evidence.json.
import { useState } from 'react'
import { AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, Circle, FlaskConical, XCircle } from 'lucide-react'
import type { CriterionEvidence, SpecEvidence } from '../api'
import { ACCENT, SEL_BG, Btn } from './shared'
import { i18nT } from '../i18n'
import { fmtNumber } from '@kirocrew/app-sdk'
import { fmtPercent } from '../format'

const STATUS_COLOR: Record<CriterionEvidence['status'], string> = {
  verified: 'var(--ok)',
  failing: 'var(--danger, #d33)',
  stale: 'var(--warn, #c80)',
  in_progress: ACCENT,
  todo: 'var(--muted)',
  unplanned: 'var(--muted)',
}

const STATUS_KEY: Record<CriterionEvidence['status'], string> = {
  verified: 'apps.specBuilder.components.evidence.status_verified',
  failing: 'apps.specBuilder.components.evidence.status_failing',
  stale: 'apps.specBuilder.components.evidence.status_stale',
  in_progress: 'apps.specBuilder.components.evidence.status_in_progress',
  todo: 'apps.specBuilder.components.evidence.status_todo',
  unplanned: 'apps.specBuilder.components.evidence.status_unplanned',
}

export interface EvidenceListProps {
  evidence?: SpecEvidence
  /** True while any agent turn is in flight; a pass is refused then. */
  busy: boolean
  collecting: boolean
  onCollect: (criteria?: string[]) => void
}

function Chip({ label, value, tone }: { label: string; value: string; tone: string }) {
  return (
    <span className="inline-flex items-center gap-1 text-[10.5px] px-1.5 py-0.5 rounded-full border border-border shrink-0">
      <span className="text-muted">{label}</span>
      <span className="font-semibold" style={{ color: tone }}>{value}</span>
    </span>
  )
}

function StatusIcon({ status }: { status: CriterionEvidence['status'] }) {
  const style = { color: STATUS_COLOR[status] }
  if (status === 'verified') return <CheckCircle2 size={15} strokeWidth={2} style={style} />
  if (status === 'failing') return <XCircle size={15} strokeWidth={2} style={style} />
  if (status === 'stale') return <AlertTriangle size={15} strokeWidth={2} style={style} />
  return <Circle size={15} strokeWidth={1.75} style={style} />
}

function testsChip(c: CriterionEvidence): { value: string; tone: string } {
  if (!c.tests.length) return { value: i18nT('apps.specBuilder.components.evidence.none'), tone: 'var(--muted)' }
  const pass = c.tests.filter((t) => t.status === 'pass').length
  const failed = c.tests.some((t) => t.status === 'fail')
  return {
    value: `${fmtNumber(pass)}/${fmtNumber(c.tests.length)}`,
    tone: failed ? STATUS_COLOR.failing : pass === c.tests.length ? STATUS_COLOR.verified : 'var(--text)',
  }
}

function Row({ c, busy, onCollect }: { c: CriterionEvidence; busy: boolean; onCollect: (ids: string[]) => void }) {
  const [open, setOpen] = useState(false)
  const tests = testsChip(c)
  const exec = c.execution
  const verdict = c.validation?.verdict
  return (
    <li className="border-b border-border last:border-b-0">
      <div className="flex gap-2 items-start px-2 py-2">
        <button
          type="button"
          className="shrink-0 mt-[1px] bg-transparent border-0 p-0 cursor-pointer text-muted"
          aria-expanded={open}
          aria-label={c.id}
          onClick={() => setOpen(!open)}
        >
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
        </button>
        <span className="shrink-0 mt-[1px]"><StatusIcon status={c.status} /></span>
        <span className="flex-1 min-w-0">
          <span className="flex items-baseline gap-2">
            <span className="text-[11px] font-mono font-semibold shrink-0" style={{ color: ACCENT }}>{c.id}</span>
            <span className="text-[13px] leading-snug text-text">{c.text}</span>
          </span>
          <span className="flex flex-wrap gap-1.5 mt-1.5">
            <Chip
              label={i18nT('apps.specBuilder.components.evidence.tasks')}
              value={exec.total ? `${fmtNumber(exec.done)}/${fmtNumber(exec.total)}` : i18nT('apps.specBuilder.components.evidence.none')}
              tone={exec.status === 'done' ? STATUS_COLOR.verified : exec.total ? 'var(--text)' : 'var(--muted)'}
            />
            <Chip label={i18nT('apps.specBuilder.components.evidence.tests')} value={tests.value} tone={tests.tone} />
            <Chip
              label={i18nT('apps.specBuilder.components.evidence.validation')}
              value={verdict ?? i18nT('apps.specBuilder.components.evidence.none')}
              tone={verdict === 'pass' ? STATUS_COLOR.verified : verdict === 'fail' ? STATUS_COLOR.failing : verdict ? STATUS_COLOR.stale : 'var(--muted)'}
            />
            <span
              className="text-[10px] font-bold px-1.5 py-0.5 rounded-full uppercase tracking-wide"
              style={{ color: STATUS_COLOR[c.status], background: SEL_BG }}
              title={c.stale ? i18nT('apps.specBuilder.components.evidence.stale') : undefined}
            >
              {i18nT(STATUS_KEY[c.status])}
            </span>
          </span>
        </span>
        <Btn
          label={<FlaskConical className="lucide-inline" />}
          ariaLabel={i18nT('apps.specBuilder.components.evidence.collect_for', { id: c.id })}
          title={busy ? i18nT('apps.specBuilder.components.evidence.busy') : i18nT('apps.specBuilder.components.evidence.collect_for', { id: c.id })}
          busy={busy}
          onClick={() => onCollect([c.id])}
        />
      </div>
      {open && (
        <div className="pl-[52px] pr-3 pb-2.5 text-[12px] text-muted flex flex-col gap-1">
          {exec.tasks.map((t) => (
            <div key={'t' + t.index} className={t.done ? 'line-through' : ''}>{t.done ? '☑' : '☐'} {t.text}</div>
          ))}
          {c.tests.map((t, i) => (
            <div key={'x' + i} className="font-mono text-[11px]">
              <span style={{ color: t.status === 'fail' ? STATUS_COLOR.failing : t.status === 'pass' ? STATUS_COLOR.verified : undefined }}>
                {t.status}
              </span>{' '}{t.file}{t.name ? ' :: ' + t.name : ''}
            </div>
          ))}
          {c.validation && <div>{c.validation.reason}</div>}
          {c.stale && <div style={{ color: STATUS_COLOR.stale }}>{i18nT('apps.specBuilder.components.evidence.stale')}</div>}
          {c.commit && <div className="font-mono text-[11px]">{c.commit}{c.at ? ' · ' + c.at : ''}</div>}
        </div>
      )}
    </li>
  )
}

export default function EvidenceList({ evidence, busy, collecting, onCollect }: EvidenceListProps) {
  const criteria = evidence?.criteria ?? []
  if (!criteria.length) {
    return (
      <div className="h-full flex flex-col items-center justify-center gap-2.5 text-center px-6">
        <FlaskConical size={26} strokeWidth={1.5} className="text-muted opacity-50" />
        <div className="text-[13px] text-muted max-w-[420px] leading-relaxed">{i18nT('apps.specBuilder.components.evidence.no_criteria')}</div>
      </div>
    )
  }
  const total = evidence?.summary.total ?? criteria.length
  const verified = evidence?.summary.verified ?? 0
  const ratio = total ? verified / total : 0
  const cov = evidence?.coverage
  const groups: { id: string; title?: string; rows: CriterionEvidence[] }[] = []
  for (const c of criteria) {
    const last = groups[groups.length - 1]
    if (last && last.id === c.requirement) last.rows.push(c)
    else groups.push({ id: c.requirement, title: c.requirement_title, rows: [c] })
  }
  return (
    <div className="flex flex-col min-h-0">
      <div className="shrink-0 px-4 pt-3.5 pb-2.5 border-b border-border">
        <div className="flex items-center gap-2 mb-1.5">
          <span className="text-[12px] font-semibold text-text">
            {i18nT('apps.specBuilder.components.evidence.verified_of_total', { verified: fmtNumber(verified), total: fmtNumber(total) })}
          </span>
          {cov && cov.before !== null && cov.after !== null && (
            <span className="text-[11px] text-muted">
              {i18nT('apps.specBuilder.components.evidence.coverage', { before: fmtPercent(cov.before / 100), after: fmtPercent(cov.after / 100) })}
            </span>
          )}
          <span className="flex-1" />
          <Btn
            primary
            label={<><FlaskConical className="lucide-inline" /> {collecting ? i18nT('apps.specBuilder.components.evidence.collecting') : i18nT('apps.specBuilder.components.evidence.collect')}</>}
            busy={busy || collecting}
            title={busy ? i18nT('apps.specBuilder.components.evidence.busy') : undefined}
            onClick={() => onCollect()}
          />
        </div>
        <div
          className="h-1.5 rounded-full overflow-hidden"
          style={{ background: 'var(--border)' }}
          role="progressbar"
          aria-valuenow={verified}
          aria-valuemin={0}
          aria-valuemax={total}
          aria-label={i18nT('apps.specBuilder.components.evidence.title')}
        >
          <div className="h-full rounded-full transition-all" style={{ width: Math.round(ratio * 100) + '%', background: 'var(--ok)' }} />
        </div>
        {!!evidence?.unknown_refs.length && (
          <div className="text-[11px] mt-1.5" style={{ color: STATUS_COLOR.stale }}>
            {i18nT('apps.specBuilder.components.evidence.unknown_refs', { ids: evidence.unknown_refs.join(', ') })}
          </div>
        )}
        {!!evidence?.untraced_tasks.length && (
          <div className="text-[11px] mt-1 text-muted">
            {i18nT('apps.specBuilder.components.evidence.untraced', { n: fmtNumber(evidence.untraced_tasks.length) })}
          </div>
        )}
      </div>
      <div className="flex-1 min-h-0 overflow-y-auto px-2 py-1.5">
        {groups.map((g) => (
          <section key={g.id} className="mb-1">
            <div className="px-2 pt-2 pb-1 text-[11px] font-semibold text-muted uppercase tracking-wide">
              {g.id}{g.title ? ' · ' + g.title : ''}
            </div>
            <ul className="list-none m-0 p-0">
              {g.rows.map((c) => <Row key={c.id} c={c} busy={busy || collecting} onCollect={onCollect} />)}
            </ul>
          </section>
        ))}
      </div>
    </div>
  )
}
