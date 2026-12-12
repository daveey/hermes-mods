// Focused Inbox discussion implementation.
import { str, discussTargetKey, discussScopeKey, LOCAL, C, BTN, ACCENT } from "./aurora-client.js"
import { useValue, host } from "@hermes/plugin-sdk"
import * as sdk from "@hermes/plugin-sdk"
import { jsx, jsxs } from "react/jsx-runtime"
import { useEffect } from "react"

export function DiscussMarkdown({ content }) {
  const txt = str(content)
  const Md = sdk.Streamdown
  if (Md && (typeof Md === 'function' || typeof Md === 'object')) {
    return jsx('div', {
      'data-slot': 'attention-discuss-markdown',
      style: { fontSize: '0.8125rem', lineHeight: 1.5, overflowWrap: 'anywhere' },
      children: jsx(Md, { children: txt })
    })
  }
  return jsx('div', {
    'data-slot': 'attention-discuss-markdown',
    style: { whiteSpace: 'pre-wrap', fontSize: '0.8125rem', lineHeight: 1.5, overflowWrap: 'anywhere' },
    children: txt
  })
}

export function AttentionDiscussSection({ store, entry }) {
  const discussionsByGw = useValue(store.$discussionsByGw)
  const discussOpenMap = useValue(store.$discussOpen)
  const discussThreadsMap = useValue(store.$discussThreads)
  const discussDraftsMap = useValue(store.$discussDrafts)

  const tkey = entry ? discussTargetKey(entry) : ''
  const sk = entry ? discussScopeKey(entry) : ''
  const gw = entry ? str(entry.gateway || LOCAL) : LOCAL
  const thread = (sk && discussThreadsMap[sk]) || null
  const knownSid = entry ? str(thread?.sessionId || discussionsByGw?.[gw]?.[tkey] || '').trim() : ''
  const isOpen = entry ? (discussOpenMap[entry.uid] !== undefined ? Boolean(discussOpenMap[entry.uid]) : true) : false
  const draftValue = entry ? str(discussDraftsMap[entry.uid] || '') : ''
  const messages = Array.isArray(thread?.messages) ? thread.messages : []
  const running = Boolean(thread?.running)
  const reconnecting = Boolean(thread?.reconnecting)
  const streamingText = str(thread?.streamingText || '')
  const activeTool = str(thread?.activeTool || '').trim()
  const errorText = str(thread?.error || '').trim()

  useEffect(() => {
    if (!entry || !isOpen || !knownSid) return
    if (!thread || (!thread.loaded && !thread.loading)) {
      void store.fetchDiscuss(entry)
    }
  }, [entry?.uid, knownSid, isOpen])

  useEffect(() => {
    if (!entry || !isOpen) return
    const reg = host.registerHostedSession
    if (typeof reg !== 'function') return
    const storedSessionId = str(knownSid || '').trim() || null
    const runtimeId = str(thread?.runtimeId || '').trim() || null
    if (!storedSessionId && !runtimeId) return
    return reg({
      runtimeId,
      storedSessionId,
      profile: str(entry?.profile || '').trim() || 'default'
    })
  }, [entry?.uid, isOpen, knownSid, thread?.runtimeId, entry?.profile])

  if (!entry) return null

  const draftLines = draftValue.includes('\n') ? Math.min(5, draftValue.split('\n').length) : 1
  const hasThreadActivity =
    messages.length > 0 || running || Boolean(knownSid) || Boolean(thread?.loading) || Boolean(errorText)

  const composerRow = jsxs('div', {
    'data-slot': 'attention-discuss-composer',
    style: { display: 'flex', flexWrap: 'wrap', alignItems: 'flex-end', gap: 8 },
    children: [
      jsx('textarea', {
        rows: draftLines,
        'data-slot': 'attention-discuss-input',
        'data-uid': entry.uid,
        value: draftValue,
        placeholder:
          entry.category === 'tweets'
            ? 'Ask Hermes to revise this draft, check context, or post… (d / r)'
            : entry.category === 'proposals'
              ? 'Discuss this proposal, ask for changes, or tell Hermes what to run… (d / r)'
              : 'Ask about this decision, inspect PRs/logs, or tell Hermes what to decide… (d / r)',
        style: {
          flex: '1 1 200px',
          minWidth: 0,
          minHeight: 28,
          resize: 'vertical',
          borderRadius: 6,
          border: `1px solid ${C.border}`,
          background: 'transparent',
          padding: '4px 9px',
          fontSize: '0.8125rem',
          lineHeight: 1.38,
          color: 'var(--foreground)',
          fontFamily: 'inherit',
          outline: 'none'
        },
        onChange: e => store.setDiscussDraft(entry.uid, e.target.value),
        onKeyDown: e => {
          if (e.key === 'Escape') {
            e.preventDefault()
            e.currentTarget?.blur?.()
            const page = e.currentTarget?.closest?.('[data-slot="attention-inbox-page"]')
            page?.focus?.()
          } else if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
            e.preventDefault()
            if (str(draftValue).trim() && !running) {
              void store.sendDiscussMessage(entry)
            }
          }
        }
      }),
      jsxs('div', {
        style: { marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 6 },
        children: [
          running
            ? jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'stop-discuss',
                disabled: Boolean(thread?.interrupting),
                onClick: () => void store.stopDiscussTurn(entry),
                children: thread?.interrupting ? 'Stopping…' : 'Stop'
              })
            : null,
          jsx('button', {
            type: 'button',
            className: BTN,
            'data-action': 'send-discuss',
            style: ACCENT,
            disabled: running || !str(draftValue).trim(),
            onClick: () => void store.sendDiscussMessage(entry),
            children: 'Send'
          })
        ]
      })
    ]
  })

  const isCompact = !hasThreadActivity && isOpen

  return jsxs('section', {
    'data-slot': 'attention-discuss',
    'data-uid': entry.uid,
    'data-compact': isCompact ? 'true' : undefined,
    'data-running': running ? 'true' : 'false',
    style: isCompact
      ? {
          paddingTop: 8,
          borderTop: `1px solid ${C.border}`,
          display: 'flex',
          flexDirection: 'column',
          gap: 6
        }
      : {
          marginTop: 2,
          padding: '10px 12px',
          borderRadius: 10,
          border: `1px solid ${running ? C.accent : C.border}`,
          background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
          display: 'flex',
          flexDirection: 'column',
          gap: 8
        },
    children: [
      isCompact
        ? null
        : jsxs('div', {
            'data-slot': 'attention-discuss-header',
            'data-ui-chrome': 'true',
            style: {
              display: 'flex',
              flexWrap: 'wrap',
              alignItems: 'center',
              gap: 8,
              fontSize: '0.75rem',
              color: C.muted,
              userSelect: 'none',
              WebkitUserSelect: 'none'
            },
            children: [
          jsx('strong', {
            style: { color: 'var(--foreground)', fontSize: '0.75rem', fontWeight: 650 },
            children: 'Discuss with Hermes'
          }),
          messages.length > 0
            ? jsx('span', {
                'data-slot': 'attention-discuss-count',
                style: {
                  padding: '1px 6px',
                  borderRadius: 999,
                  border: `1px solid ${C.border}`,
                  fontSize: '0.6875rem',
                  fontVariantNumeric: 'tabular-nums'
                },
                children: `${messages.length} msg${messages.length === 1 ? '' : 's'}`
              })
            : jsx('span', {
                style: { fontSize: '0.6875rem' },
                children:
                  entry.category === 'tweets'
                    ? '· Revise drafts in-place, check context, or tell Hermes what to post'
                    : entry.category === 'proposals'
                      ? '· Discuss this proposal, revise in-place, or tell Hermes what to run'
                      : '· Talk through trade-offs, inspect PRs/logs, or tell Hermes what to decide'
              }),
          running
            ? jsx('span', {
                'data-slot': 'attention-discuss-status',
                style: { color: C.accent, fontWeight: 600, fontSize: '0.6875rem' },
                children: reconnecting ? '· Reconnecting to gateway…' : activeTool ? `· Running ${activeTool}…` : '· Thinking…'
              })
            : null,
          jsxs('div', {
            style: { marginLeft: 'auto', display: 'flex', alignItems: 'center', gap: 6 },
            children: [
              knownSid
                ? jsx('button', {
                    type: 'button',
                    className: BTN,
                    'data-action': 'open-discuss-chat',
                    style: { padding: '2px 7px', fontSize: '0.6875rem' },
                    onClick: () => store.openDiscussSession(entry),
                    children: 'Open in Chat ↗'
                  })
                : null,
              jsx('button', {
                type: 'button',
                className: BTN,
                'data-action': 'toggle-discuss',
                'aria-expanded': isOpen ? 'true' : 'false',
                'aria-keyshortcuts': 'd r',
                style: { padding: '2px 7px', fontSize: '0.6875rem' },
                onClick: () => store.toggleDiscuss(entry),
                children: isOpen ? 'Hide' : 'Discuss (d / r)'
              })
            ]
          })
        ]
      }),

      isOpen
        ? jsxs('div', {
            'data-slot': 'attention-discuss-body',
            style: { display: 'flex', flexDirection: 'column', gap: 8 },
            children: [
              thread?.loading && !messages.length
                ? jsx('div', { style: { fontSize: '0.75rem', color: C.muted }, children: 'Loading discussion…' })
                : null,

              messages.length > 0 || running
                ? jsxs('div', {
                    'data-slot': 'attention-discuss-messages',
                    style: {
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 8,
                      maxHeight: 340,
                      overflowY: 'auto',
                      paddingRight: 2
                    },
                    children: [
                      ...messages.map((msg, idx) => {
                        const isUser = str(msg.role).toLowerCase() === 'user'
                        return jsxs('div', {
                          'data-slot': 'attention-discuss-message',
                          'data-role': isUser ? 'user' : 'assistant',
                          style: {
                            padding: '8px 10px',
                            borderRadius: 8,
                            border: `1px solid ${isUser ? 'color-mix(in srgb, var(--accent) 42%, var(--border))' : C.border}`,
                            background: isUser
                              ? 'color-mix(in srgb, var(--accent) 8%, transparent)'
                              : 'color-mix(in srgb, var(--foreground) 3%, transparent)',
                            display: 'flex',
                            flexDirection: 'column',
                            gap: 3
                          },
                          children: [
                            jsx('div', {
                              style: {
                                fontWeight: 650,
                                fontSize: '0.6875rem',
                                color: isUser ? C.accent : C.muted,
                                textTransform: 'uppercase',
                                letterSpacing: '0.03em'
                              },
                              children: isUser ? 'You' : 'Hermes'
                            }),
                            isUser
                              ? jsx('div', {
                                  style: { whiteSpace: 'pre-wrap', fontSize: '0.8125rem', lineHeight: 1.45, overflowWrap: 'anywhere' },
                                  children: str(msg.content)
                                })
                              : jsx(DiscussMarkdown, { content: msg.content })
                          ]
                        }, idx)
                      }),
                      running
                        ? jsxs('div', {
                            'data-slot': 'attention-discuss-stream',
                            style: {
                              padding: '8px 10px',
                              borderRadius: 8,
                              border: `1px dashed ${C.accent}`,
                              background: 'color-mix(in srgb, var(--foreground) 3%, transparent)',
                              display: 'flex',
                              flexDirection: 'column',
                              gap: 4
                            },
                            children: [
                              jsxs('div', {
                                style: { display: 'flex', alignItems: 'center', gap: 6, fontSize: '0.6875rem', fontWeight: 650, color: C.accent, textTransform: 'uppercase', letterSpacing: '0.03em' },
                                children: [
                                  jsx('span', { children: 'Hermes' }),
                                  jsx('span', {
                                    'data-slot': 'attention-discuss-tool-pill',
                                    style: { fontWeight: 500, textTransform: 'none', letterSpacing: 'normal', color: C.muted },
                                    children: activeTool ? `· running ${activeTool}…` : '· thinking…'
                                  })
                                ]
                              }),
                              streamingText
                                ? jsx(DiscussMarkdown, { content: streamingText })
                                : null
                            ]
                          })
                        : null
                    ]
                  })
                : null,

              errorText
                ? jsx('div', {
                    'data-slot': 'attention-discuss-error',
                    style: { padding: '6px 9px', borderRadius: 6, border: '1px solid #ef4444', color: '#ef4444', fontSize: '0.75rem' },
                    children: errorText
                  })
                : null,

              composerRow
            ]
          })
        : null
    ]
  })
}
