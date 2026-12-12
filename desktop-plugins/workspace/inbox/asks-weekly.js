// Focused Inbox weekly implementation.
import { str, BTN, ACCENT, JUNK, ARCHIVE, C, charCount, counterText } from "./aurora-client.js"
import { useState, useEffect } from "react"
import { jsxs, jsx } from "react/jsx-runtime"

export function parseTweetPreviewPosts(entry) {
  const raw = entry.raw || {}
  const f = raw.fields || {}
  if (str(raw.type) === 'x-post-thread' || f.posts || f.thread_posts) {
    const src = str(f.posts || f.thread_posts || f.text || '')
    try {
      const parsed = JSON.parse(src)
      if (Array.isArray(parsed) && parsed.length) return parsed.map(x => str(typeof x === 'object' ? x.text : x)).filter(Boolean)
    } catch {}
    const split = src.split(/\n{2,}|\n---\n/).map(s => s.trim()).filter(Boolean)
    if (split.length > 1) return split
  }
  const single = str(f.text || f.option_1 || entry.latestAssistantText || raw.body || '').trim()
  return single ? [single] : []
}

export function splitThreadParts(text) {
  const lines = str(text).replace(/\r\n/g, '\n').split('\n')
  const parts = []
  let cur = null
  for (const line of lines) {
    const m = line.match(/^\s*(\d+\/(?:\d+)?)\s+(.*)$/)
    if (m) {
      if (cur !== null) parts.push(cur.trim())
      cur = `${m[1]} ${m[2]}`
    } else if (cur !== null) {
      cur += (line ? `\n${line}` : '\n')
    }
  }
  if (cur !== null) parts.push(cur.trim())
  return parts.length >= 2 ? parts : []
}

export function parseWeeklyDrafts(entry, peekMessages = []) {
  const raw = entry?.raw || {}
  const f = raw.fields || {}

  // 1. Structured JSON `fields.drafts` (future cards)
  if (f.drafts) {
    let parsed = null
    if (Array.isArray(f.drafts)) parsed = f.drafts
    else {
      try {
        const j = JSON.parse(str(f.drafts))
        if (Array.isArray(j)) parsed = j
      } catch {}
    }
    if (parsed && parsed.length) {
      const drafts = parsed
        .map((d, idx) => {
          if (!d || typeof d !== 'object') return null
          const id = str(d.id || `#${idx + 1}`).trim()
          const text = str(d.text || '').trim()
          if (!text) return null
          const metaParts = [str(d.slot).trim(), str(d.topic).trim()].filter(Boolean)
          const meta = str(d.meta || d.header || metaParts.join(' · ')).trim()
          const parts = splitThreadParts(text)
          const isThread = Boolean(d.isThread || d.thread || /\bthread\b/i.test(meta) || parts.length >= 2)
          const hasWarning = Boolean(d.warn || d.hasWarning || meta.includes('⚠') || text.includes('⚠'))
          return { index: idx + 1, id, meta, text, isThread, parts, hasWarning }
        })
        .filter(Boolean)
      if (drafts.length) return { intro: str(f.intro || '').trim(), notes: str(f.notes || '').trim(), drafts }
    }
  }

  // 2. Numbered markdown body (existing & text-based x-weekly-drafts cards)
  const msgs = Array.isArray(peekMessages) && peekMessages.length ? peekMessages : (entry?.peekMessages || [])
  let fromPeek = ''
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]
    if (m && str(m.role).toLowerCase() === 'assistant' && str(m.content || m.text).trim()) {
      fromPeek = str(m.content || m.text).trim()
      break
    }
  }
  const source = str(raw.body || fromPeek || entry?.latestAssistantText || '').replace(/\r\n/g, '\n').trim()
  if (!source) return { intro: '', notes: '', drafts: [] }

  // Strip trailing card actions footer `_X weekly drafts from ..._`
  const cleaned = source
    .replace(/\n+_[^\n]*Actions:\s*\*\*[\s\S]*$/i, '')
    .replace(/^\*\*[^*\n]+\*\*\s*\n+/, '')
    .trim()

  const lines = cleaned.split('\n')
  const introLines = []
  const notesLines = []
  const rawItems = []
  let cur = null
  let inNotes = false

  let prevBlank = true
  let structuredHeaders = false

  for (const line of lines) {
    if (/^Notes:\s*/i.test(line)) {
      inNotes = true
      notesLines.push(line)
      continue
    }
    if (inNotes) {
      notesLines.push(line)
      continue
    }
    const itemMatch = line.match(/^(\d+)\.\s+(.+?)\s*$/)
    if (itemMatch) {
      const hdrCandidate = itemMatch[2].replace(/\*\*/g, '').trim()
      const looksLikeQueueHeader = /^[A-Za-z]{1,6}-[A-Za-z0-9]+\b/.test(hdrCandidate) || hdrCandidate.includes('·')
      const isNewDraft = !cur || prevBlank || (structuredHeaders ? looksLikeQueueHeader : false)
      if (isNewDraft) {
        if (!cur && looksLikeQueueHeader) structuredHeaders = true
        if (cur) rawItems.push(cur)
        cur = { index: Number(itemMatch[1]), header: hdrCandidate, bodyLines: [] }
        prevBlank = false
        continue
      }
    }
    if (cur) cur.bodyLines.push(line)
    else introLines.push(line)
    prevBlank = !line.trim()
  }
  if (cur) rawItems.push(cur)

  const drafts = rawItems
    .map(it => {
      const hdr = it.header
      const idMatch = hdr.match(/^([A-Za-z]{1,6}-?[A-Za-z0-9]+)\s*(?:[·—–:-]\s*(.*))?$/)
      const id = idMatch ? idMatch[1].trim() : `#${it.index}`
      const meta = idMatch ? str(idMatch[2] || '').trim() : hdr
      const text = it.bodyLines.join('\n').trim()
      const parts = splitThreadParts(text)
      const isThread = /\bthread\b/i.test(hdr) || parts.length >= 2
      const hasWarning = hdr.includes('⚠') || text.includes('⚠')
      return { index: it.index, id, meta, text, isThread, parts, hasWarning }
    })
    .filter(d => d.text || d.meta)

  return {
    intro: introLines.join('\n').trim(),
    notes: notesLines.join('\n').trim(),
    drafts
  }
}

export function buildWeeklyDecisionsInput(drafts, decisions, week) {
  const approveIds = []
  const killIds = []
  const changeItems = []
  const undecidedIds = []

  for (const d of drafts) {
    const dec = decisions?.[d.id]
    if (dec?.choice === 'yes') approveIds.push(d.id)
    else if (dec?.choice === 'no') killIds.push(d.id)
    else if (dec?.choice === 'change') changeItems.push({ id: d.id, note: str(dec.note).trim() })
    else undecidedIds.push(d.id)
  }

  const lines = []
  if (approveIds.length) lines.push(`APPROVE (mark [x]): ${approveIds.join(', ')}`)
  if (killIds.length) lines.push(`KILL (mark [-]): ${killIds.join(', ')}`)
  if (changeItems.length) {
    lines.push('CHANGE (revise text, keep [ ]):')
    for (const c of changeItems) lines.push(`- ${c.id}: ${c.note}`)
  }
  if (undecidedIds.length) lines.push(`UNDECIDED (leave [ ] untouched): ${undecidedIds.join(', ')}`)

  const wk = str(week || '').trim()
  const keyLabel = wk ? `x-weekly-drafts:${wk}` : 'this weekly drafts card'
  if (changeItems.length === 0 && undecidedIds.length === 0) {
    lines.push(`All drafts are now decided — update QUEUE.md and do NOT re-post ${keyLabel}.`)
  } else {
    lines.push(`Re-post ${keyLabel} with only the remaining [ ] or revised drafts.`)
  }
  return lines.join('\n')
}

export function resolveWeeklyBatchSubmit(entry, drafts, decisions) {
  const actions = Array.isArray(entry?.raw?.actions) ? entry.raw.actions : []
  let yes = 0
  let no = 0
  let change = 0
  let undecided = 0
  let anyWarningApproved = false
  const missingChangeNotes = []

  for (const d of drafts) {
    const dec = decisions?.[d.id]
    if (dec?.choice === 'yes') {
      yes++
      if (d.hasWarning) anyWarningApproved = true
    } else if (dec?.choice === 'no') {
      no++
    } else if (dec?.choice === 'change') {
      change++
      if (!str(dec.note).trim()) missingChangeNotes.push(d.id)
    } else {
      undecided++
    }
  }

  const counts = { yes, no, change, undecided, total: drafts.length }
  const decidedCount = yes + no + change
  if (decidedCount === 0) {
    return { action: null, input: null, label: 'Select Yes / No / Change above', counts, missingChangeNotes }
  }

  const approveAllAct = actions.find(a => a && a.id === 'approve_all')
  const skipAllAct = actions.find(a => a && a.id === 'skip_all')
  const applyAct = actions.find(a => a && a.id === 'apply_decisions')
  const editAct = actions.find(a => a && a.id === 'edit')

  // Fast path: every draft is non-⚠ and marked Yes -> use approve_all task
  if (yes === drafts.length && no === 0 && change === 0 && !anyWarningApproved && approveAllAct) {
    return { action: approveAllAct, input: null, label: `Approve All (${yes})`, counts, missingChangeNotes }
  }
  // Fast path: every draft is marked No -> use skip_all task
  if (no === drafts.length && yes === 0 && change === 0 && skipAllAct) {
    return { action: skipAllAct, input: null, label: `Skip All (${no})`, counts, missingChangeNotes }
  }

  const targetAction = applyAct || editAct || null
  const week = str(entry?.raw?.fields?.week || '')
  const input = buildWeeklyDecisionsInput(drafts, decisions, week)

  const summaryParts = []
  if (yes) summaryParts.push(`${yes} Yes`)
  if (no) summaryParts.push(`${no} No`)
  if (change) summaryParts.push(`${change} Change`)
  const label = `Apply Decisions (${summaryParts.join(', ')})`

  return { action: targetAction, input, label, counts, missingChangeNotes }
}

export const WEEKLY_CHOICES = [
  { id: 'yes', label: '✓ Yes', short: 'Yes', color: '#22c55e', tint: 5 },
  { id: 'no', label: '✕ No', short: 'No', color: '#ef4444', tint: 4 },
  { id: 'change', label: '✎ Change', short: 'Change', color: '#f59e0b', tint: 5 }
]

export const WEEKLY_CHOICE_MAP = Object.fromEntries(WEEKLY_CHOICES.map(c => [c.id, c]))

export function WeeklyDraftsBatchView({ store, entry, peekMessages, isPeekLoading, disabled, primary, secondaryActions }) {
  const [decisions, setDecisions] = useState({})
  const [autoPeekedUid, setAutoPeekedUid] = useState('')

  useEffect(() => {
    setDecisions({})
  }, [entry.uid, entry.updated_at])

  const { intro, notes, drafts } = parseWeeklyDrafts(entry, peekMessages)

  useEffect(() => {
    if (drafts.length === 0 && !isPeekLoading && autoPeekedUid !== entry.uid) {
      setAutoPeekedUid(entry.uid)
      void store.fetchPeek(entry)
    }
  }, [entry.uid, drafts.length, isPeekLoading, autoPeekedUid])

  const setChoice = (draftId, choice) => {
    setDecisions(prev => {
      const cur = prev[draftId]
      if (cur && cur.choice === choice) {
        const next = { ...prev }
        delete next[draftId]
        return next
      }
      return { ...prev, [draftId]: { choice, note: cur?.note || '' } }
    })
  }

  const setChangeNote = (draftId, note) =>
    setDecisions(prev => ({ ...prev, [draftId]: { choice: 'change', note } }))

  const markAll = choice => {
    const next = {}
    for (const d of drafts) {
      if (choice === 'yes' && d.hasWarning) continue
      next[d.id] = { choice, note: '' }
    }
    setDecisions(next)
  }

  const plan = resolveWeeklyBatchSubmit(entry, drafts, decisions)
  const { counts, missingChangeNotes } = plan
  const decidedCount = counts.yes + counts.no + counts.change
  const hasSelection = decidedCount > 0
  const canSubmitSelection = !disabled && !!plan.action && hasSelection && missingChangeNotes.length === 0

  const renderUnifiedBar = () =>
    jsxs('div', {
      'data-slot': 'weekly-submit-bar',
      style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 8, paddingTop: 4 },
      children: [
        hasSelection
          ? jsx('button', {
              type: 'button',
              className: BTN,
              'data-action': 'weekly-submit',
              style: canSubmitSelection ? ACCENT : undefined,
              disabled: !canSubmitSelection,
              onClick: () => {
                if (canSubmitSelection && plan.action) void store.act(entry.raw, plan.action, plan.input)
              },
              children: plan.label
            })
          : primary
            ? jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'publish-primary',
                style: ACCENT,
                disabled,
                onClick: () => store.runAttentionAction(entry, primary),
                children: `${primary.label} (⏎)`
              })
            : null,
        ...(secondaryActions || []).map(actItem =>
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': `tweet-${actItem.id}`,
            disabled,
            onClick: () => store.runAttentionAction(entry, actItem),
            children: actItem.label
          }, actItem.id)
        ),
        jsx('button', {
          type: 'button',
          className: BTN,
          'data-action': 'junk-item',
          disabled,
          onClick: () => void store.act(entry.raw, JUNK),
          children: 'Junk (Mute Poster)'
        }),
        jsx('button', {
          type: 'button',
          className: BTN,
          'data-action': 'archive-item',
          disabled,
          onClick: () => void store.act(entry.raw, ARCHIVE),
          children: 'Archive (⌘⇧A)'
        }),
        missingChangeNotes.length > 0
          ? jsx('span', {
              'data-slot': 'weekly-change-warning',
              style: { fontSize: '0.75rem', color: '#f59e0b' },
              children: `Add a change note for ${missingChangeNotes.join(', ')} to submit.`
            })
          : null
      ]
    })

  if (drafts.length === 0) {
    return jsxs('div', {
      'data-slot': 'weekly-drafts-batch',
      style: { display: 'flex', flexDirection: 'column', gap: 10 },
      children: [
        jsx('div', {
          'data-slot': 'weekly-drafts-empty',
          style: { padding: '12px 14px', borderRadius: 10, border: `1px solid ${C.border}`, fontSize: '0.8125rem', color: C.muted },
          children: isPeekLoading
            ? 'Loading weekly drafts…'
            : 'No individual drafts found in this card yet. Click the origin link above or ask Hermes below to inspect.'
        }),
        renderUnifiedBar()
      ]
    })
  }

  return jsxs('div', {
    'data-slot': 'weekly-drafts-batch',
    style: { display: 'flex', flexDirection: 'column', gap: 10 },
    children: [
      intro ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: intro }) : null,
      jsxs('div', {
        'data-slot': 'weekly-drafts-toolbar',
        style: {
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          gap: 8,
          padding: '8px 12px',
          borderRadius: 10,
          border: `1px solid ${C.border}`,
          background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
          fontSize: '0.75rem'
        },
        children: [
          jsx('span', { style: { fontWeight: 600 }, children: `${counts.total} drafts` }),
          ...WEEKLY_CHOICES.map(c =>
            counts[c.id] ? jsx('span', { style: { color: c.color, fontWeight: 600 }, children: `· ${counts[c.id]} ${c.short}` }, c.id) : null
          ),
          counts.undecided ? jsx('span', { style: { color: C.muted }, children: `· ${counts.undecided} undecided` }) : null,
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
            children: [
              jsx('button', { type: 'button', className: BTN, 'data-action': 'weekly-all-yes', disabled, onClick: () => markAll('yes'), children: 'All Yes' }),
              jsx('button', { type: 'button', className: BTN, 'data-action': 'weekly-all-no', disabled, onClick: () => markAll('no'), children: 'All No' }),
              hasSelection
                ? jsx('button', { type: 'button', className: BTN, 'data-action': 'weekly-clear', disabled, onClick: () => setDecisions({}), children: 'Clear' })
                : null
            ]
          })
        ]
      }),
      jsxs('div', {
        'data-slot': 'weekly-drafts-list',
        style: { display: 'flex', flexDirection: 'column', gap: 8 },
        children: drafts.map(d => {
          const dec = decisions[d.id] || null
          const choice = dec?.choice || null
          const meta = WEEKLY_CHOICE_MAP[choice] || null
          const border = meta ? meta.color : C.border
          return jsxs('div', {
            'data-slot': 'weekly-draft-row',
            'data-draft-id': d.id,
            'data-choice': choice || 'undecided',
            style: {
              display: 'flex',
              flexDirection: 'column',
              gap: 6,
              padding: '10px 12px',
              borderRadius: 10,
              border: `1px solid ${border}`,
              borderLeft: `3px solid ${border}`,
              background: meta ? `color-mix(in srgb, ${meta.color} ${meta.tint}%, transparent)` : 'transparent',
              opacity: choice === 'no' ? 0.72 : 1
            },
            children: [
              jsxs('div', {
                style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6 },
                children: [
                  jsx('span', {
                    style: {
                      fontFamily: 'monospace',
                      fontWeight: 700,
                      fontSize: '0.75rem',
                      padding: '1px 6px',
                      borderRadius: 5,
                      background: 'color-mix(in srgb, var(--foreground) 8%, transparent)'
                    },
                    children: d.id
                  }),
                  d.meta ? jsx('span', { style: { fontSize: '0.75rem', color: C.muted }, children: d.meta }) : null,
                  d.isThread
                    ? jsx('span', {
                        style: { fontSize: '0.65rem', fontWeight: 600, padding: '1px 5px', borderRadius: 4, border: `1px solid ${C.border}`, color: C.muted },
                        children: `${d.parts.length || 'Multi'}-part thread`
                      })
                    : jsx('span', {
                        style: { fontSize: '0.6875rem', color: charCount(d.text) > 280 ? '#ef4444' : C.muted, fontVariantNumeric: 'tabular-nums' },
                        children: counterText(d.text, 280)
                      }),
                  d.hasWarning
                    ? jsx('span', { style: { fontSize: '0.6875rem', fontWeight: 700, color: '#f59e0b' }, children: '⚠ review carefully' })
                    : null,
                  jsxs('div', {
                    style: { marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 4 },
                    children: WEEKLY_CHOICES.map(c => {
                      const active = choice === c.id
                      return jsx('button', {
                        type: 'button',
                        'data-action': `draft-${c.id}`,
                        'aria-pressed': active ? 'true' : 'false',
                        style: {
                          padding: '3px 9px',
                          borderRadius: 6,
                          border: `1px solid ${active ? c.color : C.border}`,
                          background: active ? `color-mix(in srgb, ${c.color} 16%, transparent)` : 'transparent',
                          color: active ? c.color : C.muted,
                          fontSize: '0.72rem',
                          fontWeight: active ? 700 : 500,
                          cursor: 'pointer'
                        },
                        disabled,
                        onClick: () => setChoice(d.id, c.id),
                        children: c.label
                      }, c.id)
                    })
                  })
                ]
              }),
              d.parts && d.parts.length >= 2
                ? jsxs('div', {
                    style: { display: 'flex', flexDirection: 'column', gap: 6, fontSize: '0.8125rem', lineHeight: 1.45 },
                    children: d.parts.map((part, pIdx) =>
                      jsxs('div', {
                        style: {
                          whiteSpace: 'pre-wrap',
                          paddingBottom: pIdx < d.parts.length - 1 ? 6 : 0,
                          borderBottom: pIdx < d.parts.length - 1 ? `1px dashed ${C.border}` : 0
                        },
                        children: [
                          jsx('div', { children: part }),
                          jsx('div', {
                            style: { fontSize: '0.6875rem', color: charCount(part) > 280 ? '#ef4444' : C.muted, marginTop: 2, fontVariantNumeric: 'tabular-nums' },
                            children: counterText(part, 280)
                          })
                        ]
                      }, pIdx)
                    )
                  })
                : jsx('div', { style: { whiteSpace: 'pre-wrap', fontSize: '0.8125rem', lineHeight: 1.45 }, children: d.text }),
              choice === 'change'
                ? jsx('input', {
                    type: 'text',
                    autoFocus: true,
                    'data-slot': 'weekly-change-input',
                    'data-draft-id': d.id,
                    value: str(dec?.note || ''),
                    placeholder: `What should change in ${d.id}? (e.g. shorter, drop second sentence, or paste new wording)`,
                    className: 'h-7 w-full rounded-md border border-(--border) bg-transparent px-2 text-[0.8125rem] outline-none focus:border-(--accent)',
                    onChange: e => setChangeNote(d.id, e.target.value)
                  })
                : null
            ]
          }, d.id)
        })
      }),
      notes ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted, whiteSpace: 'pre-wrap' }, children: notes }) : null,
      renderUnifiedBar()
    ]
  })
}
