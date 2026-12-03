import { useEffect, useRef, useState } from 'react'
import {
  assistantChangeAction,
  assistantChat,
  type AssistantChange,
  type AssistantMessage,
} from '../api'

// Pages the assistant may open; mirrors ROUTE_RE in backend/assistant.py.
const ROUTE_RE =
  /^#\/(?:|new|history|edit\/[\w-]+|brief\/[\w-]+|prep\/[\w-]+|drill\/[\w-]+(?:\?q=[^#&]{1,400})?|review\/[\w-]+(?:\?tab=(?:answers|recording|voice)(?:&q=\d{1,3})?)?)$/

type Item =
  | { kind: 'msg'; role: 'user' | 'assistant'; text: string }
  | { kind: 'change'; change: AssistantChange }
  | { kind: 'note'; text: string; error?: boolean }

const CHAT_KEY = 'assistantChat'
const OPEN_KEY = 'assistantOpen'
const AUTO_KEY = 'assistantAutoApply'

function load<T>(storage: () => Storage, key: string, fallback: T): T {
  try {
    const raw = storage().getItem(key)
    return raw == null ? fallback : (JSON.parse(raw) as T)
  } catch {
    return fallback
  }
}

function save(storage: () => Storage, key: string, value: unknown) {
  try {
    storage().setItem(key, JSON.stringify(value))
  } catch {
    /* private mode: the chat just isn't kept */
  }
}

/** Tells the page to reload its data after the assistant changed a pack (App remounts the current screen). */
function changed() {
  window.dispatchEvent(new Event('assistant:changed'))
}

const STATUS_TEXT: Record<AssistantChange['status'], string> = {
  proposed: 'Suggested',
  applied: 'Applied',
  discarded: 'Discarded',
  undone: 'Undone',
}

function ChangeCard({ change, onUpdate }: { change: AssistantChange; onUpdate: (c: AssistantChange) => void }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const act = async (action: 'apply' | 'discard' | 'undo') => {
    setBusy(true)
    setError(null)
    try {
      const c = await assistantChangeAction(change.id, action)
      onUpdate(c)
      if (action !== 'discard') changed()
    } catch (e) {
      setError((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className={`asst-change ${change.status}`}>
      <div className="asst-change-head">
        <span className="chip">{STATUS_TEXT[change.status]}</span>
        <span>{change.summary}</span>
      </div>
      <details className="asst-diff">
        <summary className="small muted">What changes ({change.diff.length})</summary>
        {change.diff.map((d, i) => (
          <div key={i} className="asst-diff-row">
            <div className="small strong-label">{d.field}</div>
            <div className="small asst-before">{d.before || '(empty)'}</div>
            <div className="small asst-after">{d.after || '(empty)'}</div>
          </div>
        ))}
      </details>
      <div className="asst-change-actions">
        {change.status === 'proposed' && (
          <>
            <button className="small strong" disabled={busy} onClick={() => void act('apply')}>
              Apply
            </button>
            <button className="small ghost" disabled={busy} onClick={() => void act('discard')}>
              Discard
            </button>
          </>
        )}
        {change.status === 'applied' && (
          <button className="small" disabled={busy} onClick={() => void act('undo')}>
            Undo
          </button>
        )}
      </div>
      {error && <div className="small asst-error">{error}</div>}
    </div>
  )
}

export default function Assistant({ hidden }: { hidden: boolean }) {
  const [open, setOpen] = useState<boolean>(() => load(() => localStorage, OPEN_KEY, false))
  const [autoApply, setAutoApply] = useState<boolean>(() => load(() => localStorage, AUTO_KEY, false))
  const [items, setItems] = useState<Item[]>(() => load(() => sessionStorage, CHAT_KEY, []))
  const [draft, setDraft] = useState('')
  const [busy, setBusy] = useState(false)
  const listRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLTextAreaElement>(null)

  useEffect(() => save(() => localStorage, OPEN_KEY, open), [open])
  useEffect(() => save(() => localStorage, AUTO_KEY, autoApply), [autoApply])
  useEffect(() => save(() => sessionStorage, CHAT_KEY, items.slice(-80)), [items])
  useEffect(() => {
    listRef.current?.scrollTo({ top: listRef.current.scrollHeight })
  }, [items, open])
  useEffect(() => {
    if (open) inputRef.current?.focus()
  }, [open])

  if (hidden) return null

  const updateChange = (c: AssistantChange) =>
    setItems((xs) => xs.map((x) => (x.kind === 'change' && x.change.id === c.id ? { kind: 'change', change: c } : x)))

  const send = async () => {
    const text = draft.trim()
    if (!text || busy) return
    setDraft('')
    const next: Item[] = [...items, { kind: 'msg', role: 'user', text }]
    setItems(next)
    setBusy(true)
    const history: AssistantMessage[] = next
      .filter((x): x is Extract<Item, { kind: 'msg' }> => x.kind === 'msg')
      .map((x) => ({ role: x.role, text: x.text }))
    let reply = ''
    let anyApplied = false
    try {
      for await (const ev of assistantChat(history, window.location.hash || '#/', autoApply)) {
        if (ev.type === 'text') {
          reply = reply ? `${reply}\n\n${ev.text}` : ev.text
          const r = reply
          setItems((xs) => {
            const last = xs[xs.length - 1]
            if (last?.kind === 'msg' && last.role === 'assistant' && busyReply.current) {
              return [...xs.slice(0, -1), { kind: 'msg', role: 'assistant', text: r }]
            }
            busyReply.current = true
            return [...xs, { kind: 'msg', role: 'assistant', text: r }]
          })
        } else if (ev.type === 'change') {
          busyReply.current = false
          reply = ''
          if (ev.change.status === 'applied') anyApplied = true
          setItems((xs) => [...xs, { kind: 'change', change: ev.change }])
        } else if (ev.type === 'navigate') {
          if (ROUTE_RE.test(ev.hash)) window.location.hash = ev.hash
        } else if (ev.type === 'error') {
          setItems((xs) => [...xs, { kind: 'note', text: ev.message, error: true }])
        }
      }
    } catch (e) {
      setItems((xs) => [...xs, { kind: 'note', text: (e as Error).message, error: true }])
    } finally {
      busyReply.current = false
      setBusy(false)
      if (anyApplied) changed()
    }
  }

  return (
    <>
      {!open && (
        <button className="asst-fab" onClick={() => setOpen(true)} aria-label="Open the assistant">
          <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden>
            <path
              d="M3 3.5h10a1.5 1.5 0 0 1 1.5 1.5v5A1.5 1.5 0 0 1 13 11.5H8l-3.2 2.4a.5.5 0 0 1-.8-.4v-2H3A1.5 1.5 0 0 1 1.5 10V5A1.5 1.5 0 0 1 3 3.5Z"
              fill="currentColor"
            />
          </svg>
          Ask Claude
        </button>
      )}
      {open && (
        <section className="asst-panel" aria-label="Assistant">
          <header className="asst-head">
            <strong>Assistant</strong>
            <span className="muted small">uses your Claude plan</span>
            <button className="ghost small" onClick={() => setItems([])} disabled={busy || !items.length}>
              Clear
            </button>
            <button className="ghost small" onClick={() => setOpen(false)} aria-label="Close the assistant">
              ✕
            </button>
          </header>
          <div className="asst-list" ref={listRef}>
            {!items.length && (
              <div className="muted small asst-empty">
                Ask about your reports ("why did station 1 score 2?"), or ask for changes ("add a must-ask question
                about handling a complaint", "make this pack harder", "open the drill for my weakest question").
                It can't delete anything, change scores, or unfreeze a scored pack's criteria; every change can be
                undone.
              </div>
            )}
            {items.map((x, i) =>
              x.kind === 'msg' ? (
                <div key={i} className={`asst-msg ${x.role}`}>
                  {x.text}
                </div>
              ) : x.kind === 'change' ? (
                <ChangeCard key={x.change.id} change={x.change} onUpdate={updateChange} />
              ) : (
                <div key={i} className={`small asst-note${x.error ? ' asst-error' : ''}`}>
                  {x.text}
                </div>
              ),
            )}
            {busy && <div className="muted small asst-note">Thinking…</div>}
          </div>
          <form
            className="asst-input"
            onSubmit={(e) => {
              e.preventDefault()
              void send()
            }}
          >
            <textarea
              ref={inputRef}
              value={draft}
              rows={2}
              maxLength={4000}
              placeholder="Ask or tell the assistant…"
              aria-label="Message to the assistant"
              onChange={(e) => setDraft(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey) {
                  e.preventDefault()
                  void send()
                }
              }}
            />
            <button type="submit" className="strong" disabled={busy || !draft.trim()}>
              Send
            </button>
          </form>
          <label className="inline asst-auto small muted">
            <input type="checkbox" checked={autoApply} onChange={(e) => setAutoApply(e.target.checked)} />
            Apply changes without asking (you can still undo)
          </label>
        </section>
      )}
    </>
  )
}

// Whether the streaming reply is still being appended to the last assistant bubble (module-level so the
// state updater sees it synchronously; one panel per page).
const busyReply = { current: false }
