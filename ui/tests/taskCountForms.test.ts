/**
 * The task list's "done of total" label takes the locale's own plural form.
 *
 * Ported from the Spec Builder cases of the dashboard's
 * `src/i18n/countSingularForms.test.ts`: the count is the total, so one task
 * reads in the singular, three in the plural, and Russian and French pick their
 * own forms for 21 and 0.
 */
import { describe, it, expect } from 'vitest'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'

import { t } from '../src/i18n'
import { stubLocale } from './stubs/app-sdk'

const KEY = 'apps.specBuilder.components.taskList.done_of_total'
const label = (done: number, total: number) => t(KEY, { count: total, done: String(done), total: String(total) })

describe('the task list count label', () => {
  it('reads one task in the singular and more in the plural', () => {
    expect(label(1, 1)).toBe('1 of 1 task done')
    expect(label(1, 3)).toBe('1 of 3 tasks done')
  })

  it("takes Russian's form for 21 and French's for 0", () => {
    stubLocale('ru')
    expect(label(1, 21)).toBe('Готово 1 из 21 задачи')
    stubLocale('fr')
    expect(label(0, 1)).toBe('Tâches terminées\u202f: 0/1')
  })

  it('is called with the total as its count', () => {
    const src = readFileSync(resolve(__dirname, '..', 'src/components/TaskList.tsx'), 'utf8')
    expect(src).toContain(`i18nT('${KEY}', { count: total,`)
    expect(src).not.toContain(`'${KEY}', { done, total })`)
  })
})
