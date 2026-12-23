/**
 * DocuMind AI - the whole web UI in one file.
 *
 * Sections, in order: helpers, theme, API client, hooks, shared components, PDF viewer, chat, pages
 * (Library, Ask, Insights) and the app shell. src/main.jsx mounts <App />; colours, fonts and Tailwind
 * live in src/index.css and tailwind.config.js. Rebuild after editing:
 *   docker compose --profile ui up -d --build --no-deps frontend
 */
import { createContext, Fragment, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import { Link, Navigate, NavLink, Route, Routes, useLocation, useNavigate, useSearchParams } from 'react-router-dom'
import { AlertTriangle, ArrowRight, ArrowUp, ArrowUpDown, BarChart3, Calculator, Check, CheckCircle2, ChevronDown, ChevronLeft, ChevronRight, ChevronUp, Clock3, Coins, Copy, Cpu, Crosshair, Download, ExternalLink, Eye, FileSearch, FileText, Files, Gauge, HelpCircle, History, Image as ImageIcon, Info, Layers, LayoutGrid, List, Loader2, Maximize2, Menu, MessageSquarePlus, MessageSquareText, MessagesSquare, Minus, MinusCircle, Monitor, Moon, MoreHorizontal, MoveHorizontal, PanelLeftClose, PanelLeftOpen, Plus, RefreshCw, RotateCcw, ScanLine, Search, ShieldAlert, ShieldCheck, Square, Sun, Table2, Trash2, UploadCloud, WifiOff, X, XCircle, Zap } from 'lucide-react'
import * as pdfjs from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'

/* ==================================================================================================== */
/* Formatting helpers: numbers, sizes, dates, document names, warnings, suggested questions */
/* ==================================================================================================== */

function fmtNumber(n, opts) {
  if (n === null || n === undefined || Number.isNaN(Number(n))) return '–'
  return Number(n).toLocaleString('en', opts)
}

function fmtCompact(n) {
  if (n === null || n === undefined) return '–'
  return Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 1 }).format(Number(n))
}

function fmtBytes(b) {
  if (!b && b !== 0) return '–'
  const u = ['B', 'KB', 'MB', 'GB']
  let i = 0
  let v = Number(b)
  while (v >= 1024 && i < u.length - 1) {
    v /= 1024
    i += 1
  }
  return `${v.toFixed(v >= 10 || i === 0 ? 0 : 1)} ${u[i]}`
}

function timeAgo(iso) {
  if (!iso) return ''
  const s = (Date.now() - new Date(iso).getTime()) / 1000
  if (s < 45) return 'just now'
  const rtf = new Intl.RelativeTimeFormat(undefined, { numeric: 'auto' })
  if (s < 3600) return rtf.format(-Math.round(s / 60), 'minute')
  if (s < 86400) return rtf.format(-Math.round(s / 3600), 'hour')
  if (s < 604800) return rtf.format(-Math.round(s / 86400), 'day')
  return new Date(iso).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' })
}

const COMPANIES = {
  AAPL: 'Apple',
  MSFT: 'Microsoft',
  TSLA: 'Tesla',
  NVDA: 'NVIDIA',
  WMT: 'Walmart',
  JNJ: 'Johnson & Johnson',
  XOM: 'ExxonMobil',
  JPM: 'JPMorgan Chase',
  AMZN: 'Amazon',
  GOOGL: 'Alphabet',
  META: 'Meta',
}

/** "AAPL_2024_10K.pdf" -> { ticker: 'AAPL', company: 'Apple', title: 'Apple · 2024 10-K', monogram: 'AAPL' } */
function docMeta(filename = '') {
  const base = filename.replace(/\.pdf$/i, '')
  const parts = base.split(/[_\s-]+/)
  const ticker = (parts[0] || '').toUpperCase()
  const company = COMPANIES[ticker]
  const year = parts.find((p) => /^(19|20)\d\d$/.test(p))
  const form = /10-?k/i.test(base) ? '10-K' : /10-?q/i.test(base) ? '10-Q' : null
  const scanned = /scan/i.test(base)
  let title = base.replace(/_/g, ' ')
  if (company) title = [company, [year, form].filter(Boolean).join(' ')].filter(Boolean).join(' · ')
  else if (scanned) title = 'Scanned documents sample'
  const monogram = company ? ticker.slice(0, 4) : scanned ? 'OCR' : (base.match(/[A-Za-z0-9]/g) || ['?']).slice(0, 2).join('').toUpperCase()
  return { ticker, company: company || null, year, form, title, monogram, scanned }
}

function humanWarning(w) {
  const pages = (p) => (Array.isArray(p) ? `${p.length} page${p.length === 1 ? '' : 's'}` : '')
  switch (w?.type) {
    case 'page_failed':
      return { tone: 'bad', text: `Page ${w.page} failed at ${w.stage}`, detail: w.error }
    case 'semantic_index_deferred':
      return { tone: 'warn', text: `Semantic index pending on ${pages(w.pages)}`, detail: w.note }
    case 'scanned_pages':
      return { tone: 'info', text: `${pages(w.pages)} read with OCR`, detail: w.note }
    case 'low_ocr_confidence':
      return { tone: 'warn', text: `Low OCR confidence on ${pages(w.pages)}` }
    case 'table_continuation_inferred':
      return { tone: 'info', text: `${w.count} table${w.count === 1 ? '' : 's'} joined across page breaks`, detail: w.note }
    case 'table_warnings':
      return { tone: 'info', text: `${w.count} table${w.count === 1 ? '' : 's'} with structure notes` }
    case 'figures_without_description':
      return { tone: 'info', text: `${w.count} figure${w.count === 1 ? '' : 's'} not described` }
    case 'page_warnings':
      return { tone: 'info', text: `Extraction notes on ${pages(w.pages)}` }
    default:
      return { tone: 'info', text: String(w?.type || 'note').replace(/_/g, ' ') }
  }
}

function suggestions(docs) {
  const named = docs.map((d) => docMeta(d.filename)).filter((m) => m.company)
  if (named.length >= 2) {
    const [a, b] = named
    return [
      `Compare total revenue of ${a.company} and ${b.company} in ${a.year || 'the latest year'}.`,
      `Which of ${a.company} and ${b.company} had the higher operating income?`,
      `What are the main risk factors ${a.company} highlights?`,
      `What was the year-over-year change in ${b.company}'s net income?`,
    ]
  }
  if (named.length === 1) {
    const a = named[0]
    return [
      `What was ${a.company}'s total revenue in ${a.year || 'the latest fiscal year'}?`,
      `By what percentage did ${a.company}'s net income change year over year?`,
      `Where is ${a.company} headquartered, and how many employees does it have?`,
      `What are the main risk factors ${a.company} highlights?`,
    ]
  }
  return [
    'What were total net sales in the latest fiscal year?',
    'Compare operating income across the selected companies.',
    'What was the percentage change in revenue year over year?',
    'What are the most significant risk factors mentioned?',
  ]
}

/* ==================================================================================================== */
/* Theme (light / dark / system) and persisted UI state */
/* ==================================================================================================== */

const KEY = 'dm-theme'

function apply(mode) {
  const dark = mode === 'dark' || (mode === 'system' && window.matchMedia('(prefers-color-scheme: dark)').matches)
  document.documentElement.classList.toggle('dark', dark)
}

/** 'light' | 'dark' | 'system', persisted; 'system' follows the OS live. */
function useTheme() {
  const [mode, setMode] = useState(() => {
    try {
      return localStorage.getItem(KEY) || 'system'
    } catch {
      return 'system'
    }
  })
  useEffect(() => {
    apply(mode)
    try {
      localStorage.setItem(KEY, mode)
    } catch {
      /* private mode */
    }
    if (mode !== 'system') return undefined
    const mq = window.matchMedia('(prefers-color-scheme: dark)')
    const on = () => apply('system')
    mq.addEventListener('change', on)
    return () => mq.removeEventListener('change', on)
  }, [mode])
  return [mode, setMode]
}

function useLocalState(key, initial) {
  const [v, setV] = useState(() => {
    try {
      const raw = localStorage.getItem(key)
      return raw === null ? initial : JSON.parse(raw)
    } catch {
      return initial
    }
  })
  useEffect(() => {
    try {
      localStorage.setItem(key, JSON.stringify(v))
    } catch {
      /* ignore */
    }
  }, [key, v])
  return [v, setV]
}

/* ==================================================================================================== */
/* API client: REST calls and Server-Sent-Events streaming */
/* ==================================================================================================== */

const cfg = (typeof window !== 'undefined' && window.__DOCUMIND__) || {}

const API_URL = String(cfg.API_URL || import.meta.env.VITE_API_URL || 'http://localhost:8000').replace(/\/$/, '')
const API_KEY = cfg.API_KEY || import.meta.env.VITE_API_KEY || ''

function authHeaders(extra = {}) {
  return API_KEY ? { 'X-API-Key': API_KEY, ...extra } : { ...extra }
}

class ApiError extends Error {
  constructor(message, status, detail) {
    super(message)
    this.status = status
    this.detail = detail
  }
}

function messageFrom(detail, fallback) {
  if (!detail) return fallback
  if (typeof detail === 'string') return detail
  if (detail.message) return detail.message
  if (detail.detail) return messageFrom(detail.detail, fallback)
  return fallback
}

async function request(path, { method = 'GET', body, json, signal } = {}) {
  const headers = authHeaders(json !== undefined ? { 'Content-Type': 'application/json' } : {})
  const res = await fetch(`${API_URL}${path}`, {
    method,
    headers,
    body: json !== undefined ? JSON.stringify(json) : body,
    signal,
  })
  let data = null
  const text = await res.text()
  if (text) {
    try {
      data = JSON.parse(text)
    } catch {
      data = text
    }
  }
  if (!res.ok) throw new ApiError(messageFrom(data, `Request failed (${res.status})`), res.status, data)
  return data
}

const api = {
  health: async () => {
    const res = await fetch(`${API_URL}/health/ready`, { headers: authHeaders() })
    const data = await res.json().catch(() => ({}))
    return { ok: res.ok, ...data }
  },
  listDocuments: () => request('/api/v1/documents?limit=200'),
  getDocument: (id) => request(`/api/v1/documents/${id}`),
  upload: (file) => {
    const fd = new FormData()
    fd.append('file', file)
    return request('/api/v1/documents/upload', { method: 'POST', body: fd })
  },
  deleteDocument: (id) => request(`/api/v1/documents/${id}`, { method: 'DELETE' }),
  pages: (id) => request(`/api/v1/documents/${id}/pages`),
  tables: (id, page) => request(`/api/v1/documents/${id}/tables${page ? `?page=${page}` : ''}`),
  retryJob: (jobId) => request(`/api/v1/jobs/${jobId}/retry`, { method: 'POST' }),
  job: (jobId) => request(`/api/v1/jobs/${jobId}`),
  citation: (id) => request(`/api/v1/citations/${id}`),
  sessions: () => request('/api/v1/chat/sessions'),
  history: (sessionId) => request(`/api/v1/chat/history?session_id=${sessionId}`),
  usage: () => request('/api/v1/admin/usage'),
  fileUrl: (docId) => `${API_URL}/api/v1/documents/${docId}/file`,
}

/**
 * Reads a Server-Sent-Events response with fetch (so custom headers work) and yields {event, data}.
 */
async function* sseStream(path, { method = 'GET', json, signal } = {}) {
  const headers = authHeaders({ Accept: 'text/event-stream', ...(json !== undefined ? { 'Content-Type': 'application/json' } : {}) })
  const res = await fetch(`${API_URL}${path}`, { method, headers, body: json !== undefined ? JSON.stringify(json) : undefined, signal })
  if (!res.ok) {
    const text = await res.text().catch(() => '')
    let detail = text
    try {
      detail = JSON.parse(text)
    } catch {
      /* keep raw text */
    }
    throw new ApiError(messageFrom(detail, `Request failed (${res.status})`), res.status, detail)
  }
  if (!res.body) throw new ApiError('Streaming is not supported by this browser', 0)
  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      let idx
      while ((idx = buffer.search(/\r?\n\r?\n/)) !== -1) {
        const raw = buffer.slice(0, idx)
        buffer = buffer.slice(idx).replace(/^\r?\n\r?\n/, '')
        let event = 'message'
        const dataLines = []
        for (const line of raw.split(/\r?\n/)) {
          if (line.startsWith(':')) continue
          if (line.startsWith('event:')) event = line.slice(6).trim()
          else if (line.startsWith('data:')) dataLines.push(line.slice(5).replace(/^ /, ''))
        }
        if (!dataLines.length) continue
        let data = dataLines.join('\n')
        try {
          data = JSON.parse(data)
        } catch {
          /* leave as text */
        }
        yield { event, data }
      }
    }
  } finally {
    reader.releaseLock?.()
  }
}

/* ==================================================================================================== */
/* Hook: service health polling */
/* ==================================================================================================== */

function useHealth(intervalMs = 15000) {
  const [health, setHealth] = useState({ state: 'checking', checks: {} })
  useEffect(() => {
    let alive = true
    const tick = async () => {
      try {
        const h = await api.health()
        if (alive) setHealth({ state: h.ok ? 'ok' : 'degraded', checks: h.checks || {} })
      } catch {
        if (alive) setHealth({ state: 'down', checks: {} })
      }
    }
    tick()
    const t = setInterval(tick, intervalMs)
    return () => {
      alive = false
      clearInterval(t)
    }
  }, [intervalMs])
  return health
}

/* ==================================================================================================== */
/* Hook: live ingestion progress (SSE with polling fallback) */
/* ==================================================================================================== */

const TERMINAL = ['ready', 'ready_with_warnings', 'failed', 'cancelled']

/**
 * Subscribes to a job's progress. Uses fetch-streamed SSE; if the stream breaks it falls back to polling every 3s.
 * onProgress(snapshot) is called for each update; onDone(snapshot) once the job reaches a terminal state.
 */
function useJobProgress(jobId, active, onProgress, onDone) {
  const cbs = useRef({ onProgress, onDone })
  cbs.current = { onProgress, onDone }

  useEffect(() => {
    if (!jobId || !active) return undefined
    const ctrl = new AbortController()
    let stopped = false
    let pollTimer = null

    const finish = (snap) => {
      if (stopped) return
      stopped = true
      cbs.current.onDone?.(snap)
    }

    const poll = async () => {
      if (stopped || ctrl.signal.aborted) return
      try {
        const snap = await api.job(jobId)
        cbs.current.onProgress?.(snap)
        if (TERMINAL.includes(snap.status)) return finish(snap)
      } catch {
        /* keep polling */
      }
      pollTimer = setTimeout(poll, 3000)
    }

    ;(async () => {
      let last = null
      try {
        for await (const ev of sseStream(`/api/v1/jobs/${jobId}/events`, { signal: ctrl.signal })) {
          if (ev.event === 'progress') {
            last = ev.data
            cbs.current.onProgress?.(ev.data)
          } else if (ev.event === 'done') {
            return finish(last)
          }
        }
        if (!stopped) poll()
      } catch (e) {
        if (!ctrl.signal.aborted) poll()
      }
    })()

    return () => {
      stopped = true
      ctrl.abort()
      if (pollTimer) clearTimeout(pollTimer)
    }
  }, [jobId, active])
}

/* ==================================================================================================== */
/* Toasts */
/* ==================================================================================================== */

const Ctx = createContext({ push: () => {} })

const TONE = {
  ok: [CheckCircle2, 'text-ok'],
  warn: [AlertTriangle, 'text-warn'],
  bad: [XCircle, 'text-bad'],
  info: [Info, 'text-accent'],
}

function ToastProvider({ children }) {
  const [items, setItems] = useState([])
  const seq = useRef(0)
  const dismiss = useCallback((id) => setItems((xs) => xs.filter((x) => x.id !== id)), [])
  const push = useCallback(
    (t) => {
      const id = ++seq.current
      setItems((xs) => [...xs.slice(-3), { id, tone: 'info', ...t }])
      setTimeout(() => dismiss(id), t.duration || 5000)
    },
    [dismiss],
  )
  const value = useMemo(() => ({ push }), [push])
  return (
    <Ctx.Provider value={value}>
      {children}
      <div className="pointer-events-none fixed bottom-4 right-4 z-50 flex w-[22rem] max-w-[calc(100vw-2rem)] flex-col gap-2" aria-live="polite">
        {items.map((t) => {
          const [Icon, cls] = TONE[t.tone] || TONE.info
          return (
            <div key={t.id} className="card pointer-events-auto flex animate-fade-up items-start gap-3 p-3 shadow-lift" role="status">
              <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${cls}`} aria-hidden />
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium text-ink">{t.title}</p>
                {t.body && <p className="mt-0.5 break-words text-xs text-muted">{t.body}</p>}
              </div>
              <button className="btn-icon -m-1 h-6 w-6" onClick={() => dismiss(t.id)} aria-label="Dismiss">
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          )
        })}
      </div>
    </Ctx.Provider>
  )
}

const useToast = () => useContext(Ctx)

/* ==================================================================================================== */
/* Logo */
/* ==================================================================================================== */

function LogoMark({ className = 'h-8 w-8' }) {
  return (
    <svg viewBox="0 0 32 32" className={className} aria-hidden="true">
      <rect width="32" height="32" rx="8" className="fill-accent" />
      <path d="M10.5 7.5h7.2l4.8 4.8v11.2a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1v-15a1 1 0 0 1 1-1z" fill="white" />
      <path d="M17.7 7.5v4.1a.7.7 0 0 0 .7.7h4.1" fill="none" stroke="rgb(var(--accent))" strokeOpacity=".35" strokeWidth="1.1" />
      <rect x="12" y="15.2" width="8.5" height="2.6" rx="1" fill="#FACC15" />
      <rect x="12" y="19.4" width="5.5" height="1.4" rx=".7" fill="rgb(var(--accent))" opacity=".35" />
    </svg>
  )
}

function Logo({ collapsed }) {
  return (
    <div className="flex items-center gap-2">
      <LogoMark />
      {!collapsed && (
        <div className="leading-none">
          <p className="text-[15px] font-semibold tracking-tight text-ink">DocuMind</p>
          <p className="mt-1 text-[11px] font-medium text-faint">Document intelligence</p>
        </div>
      )}
    </div>
  )
}

/* ==================================================================================================== */
/* Status chip */
/* ==================================================================================================== */

const MAP = {
  queued: [Clock3, 'bg-raised text-muted', 'Queued'],
  uploaded: [Clock3, 'bg-raised text-muted', 'Uploaded'],
  running: [Loader2, 'bg-accent-soft text-accent-ink', 'Processing', true],
  processing: [Loader2, 'bg-accent-soft text-accent-ink', 'Processing', true],
  ready: [CheckCircle2, 'bg-ok-soft text-ok', 'Ready'],
  ready_with_warnings: [AlertTriangle, 'bg-warn-soft text-warn', 'Ready · notes'],
  failed: [XCircle, 'bg-bad-soft text-bad', 'Failed'],
  cancelled: [MinusCircle, 'bg-raised text-faint', 'Cancelled'],
}

function StatusChip({ status }) {
  const [Icon, cls, label, spin] = MAP[status] || [Clock3, 'bg-raised text-muted', status || 'unknown']
  return (
    <span className={`chip ${cls}`}>
      <Icon className={`h-3 w-3 ${spin ? 'animate-spin' : ''}`} aria-hidden />
      {label}
    </span>
  )
}

/* ==================================================================================================== */
/* Health panel (sidebar) */
/* ==================================================================================================== */

const STYLE = {
  ok: ['bg-ok', 'All systems ready'],
  degraded: ['bg-warn', 'Partially degraded'],
  down: ['bg-bad', 'API unreachable'],
  checking: ['bg-faint', 'Checking…'],
}

const NAMES = {
  postgres: 'Database',
  redis: 'Cache',
  object_store: 'Object store',
  chroma: 'Vector index',
  gemini: 'Language model',
  broker: 'Task queue',
}

function HealthIndicator({ collapsed }) {
  const { state, checks } = useHealth()
  const [open, setOpen] = useState(false)
  const [dot, label] = STYLE[state] || STYLE.checking
  const entries = Object.entries(checks || {})
  const pulse = state === 'ok' ? 'animate-pulse' : ''

  if (collapsed) {
    return (
      <div className="flex justify-center py-2" title={label}>
        <span className={`h-2.5 w-2.5 rounded-full ${dot} ${pulse}`} />
      </div>
    )
  }
  return (
    <div className="rounded-xl border border-line bg-raised/60">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center gap-2.5 px-3 py-2.5 text-left"
        aria-expanded={open}
      >
        <span className="relative flex h-2.5 w-2.5">
          {state === 'ok' && <span className={`absolute inline-flex h-full w-full animate-ping rounded-full ${dot} opacity-50`} />}
          <span className={`relative inline-flex h-2.5 w-2.5 rounded-full ${dot}`} />
        </span>
        <span className="flex-1 text-xs font-medium text-ink">{label}</span>
        {entries.length > 0 && <ChevronUp className={`h-3.5 w-3.5 text-faint transition ${open ? '' : 'rotate-180'}`} />}
      </button>
      {open && entries.length > 0 && (
        <ul className="space-y-1.5 border-t border-line px-3 py-2.5">
          {entries.map(([k, v]) => (
            <li key={k} className="flex items-center justify-between text-[11px]">
              <span className="text-muted">{NAMES[k] || k.replace(/_/g, ' ')}</span>
              <span className={`flex items-center gap-1.5 font-medium ${v === 'ok' ? 'text-ok' : 'text-warn'}`}>
                <span className={`h-1.5 w-1.5 rounded-full ${v === 'ok' ? 'bg-ok' : 'bg-warn'}`} />
                {v === 'ok' ? 'ok' : String(v).slice(0, 24)}
              </span>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

/* ==================================================================================================== */
/* Confirm dialog */
/* ==================================================================================================== */

function ConfirmDialog({ open, title, body, confirmLabel = 'Confirm', tone = 'danger', onConfirm, onCancel }) {
  const ref = useRef(null)
  useEffect(() => {
    if (!open) return undefined
    ref.current?.focus()
    const onKey = (e) => e.key === 'Escape' && onCancel()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [open, onCancel])
  if (!open) return null
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4" role="dialog" aria-modal="true" aria-labelledby="dlg-title">
      <div className="absolute inset-0 bg-black/40 backdrop-blur-[2px]" onClick={onCancel} />
      <div className="card relative w-full max-w-md animate-fade-up p-6 shadow-lift">
        <div className="flex gap-4">
          <div className={`flex h-10 w-10 shrink-0 items-center justify-center rounded-full ${tone === 'danger' ? 'bg-bad-soft text-bad' : 'bg-accent-soft text-accent'}`}>
            <AlertTriangle className="h-5 w-5" />
          </div>
          <div className="min-w-0">
            <h2 id="dlg-title" className="font-display text-lg font-semibold text-ink">
              {title}
            </h2>
            <p className="mt-1 text-sm text-muted">{body}</p>
          </div>
        </div>
        <div className="mt-6 flex justify-end gap-2">
          <button className="btn-secondary" onClick={onCancel}>
            Cancel
          </button>
          <button ref={ref} className={tone === 'danger' ? 'btn-danger' : 'btn-primary'} onClick={onConfirm}>
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  )
}

/* ==================================================================================================== */
/* Document monogram */
/* ==================================================================================================== */

/** A small "file tab" with the ticker: identity by text, not by colour. */
function DocMonogram({ filename, size = 'md' }) {
  const m = docMeta(filename)
  const dims = size === 'sm' ? 'h-8 w-7 text-[8px]' : size === 'lg' ? 'h-14 w-12 text-[11px]' : 'h-11 w-9 text-[9px]'
  return (
    <div className={`relative shrink-0 ${dims}`} aria-hidden>
      <div className="absolute inset-0 rounded-[6px] border border-line bg-surface shadow-sm" />
      <div className="absolute right-0 top-0 h-[28%] w-[34%] rounded-bl-[5px] rounded-tr-[6px] border-b border-l border-line bg-raised" />
      <div className="absolute inset-x-[14%] top-[44%] h-[2px] rounded bg-line" />
      <div className="absolute inset-x-[14%] top-[54%] h-[2px] w-[45%] rounded bg-line" />
      <div className={`absolute inset-x-0 bottom-[10%] mx-auto w-fit rounded px-1 font-mono font-bold tracking-tight ${m.scanned ? 'bg-warn-soft text-warn' : 'bg-accent-soft text-accent-ink'}`}>
        {m.monogram}
      </div>
    </div>
  )
}

/* ==================================================================================================== */
/* UI primitives: page and section headers, KPI tile, segmented control, action menu, states */
/* ==================================================================================================== */

/** Page title row: one h1, an optional one-line description, actions on the right. */
function PageHeader({ title, description, actions, eyebrow }) {
  return (
    <header className="flex flex-wrap items-end justify-between gap-4">
      <div className="min-w-0">
        {eyebrow && <p className="label mb-1">{eyebrow}</p>}
        <h1 className="text-2xl font-semibold tracking-tight text-ink">{title}</h1>
        {description && <p className="mt-1 max-w-2xl text-sm text-muted">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  )
}

/** Section heading inside a page (h2), with an optional description and right-side slot. */
function SectionHeader({ title, description, right, id }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-2" id={id}>
      <div>
        <h2 className="text-base font-semibold text-ink">{title}</h2>
        {description && <p className="mt-0.5 text-xs text-muted">{description}</p>}
      </div>
      {right}
    </div>
  )
}

const KPI_TONE = {
  accent: 'bg-accent-soft text-accent-ink',
  ok: 'bg-ok-soft text-ok',
  warn: 'bg-warn-soft text-warn',
  bad: 'bg-bad-soft text-bad',
  neutral: 'bg-raised text-muted',
}

/** One metric: label, value, optional context line. The same shape everywhere so KPI rows align. */
function Kpi({ icon: Icon, label, value, sub, tone = 'accent', loading }) {
  return (
    <div className="card flex items-start gap-3 p-4">
      {Icon && (
        <span className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-lg ${KPI_TONE[tone] || KPI_TONE.accent}`}>
          <Icon className="h-4 w-4" aria-hidden />
        </span>
      )}
      <div className="min-w-0">
        <p className="truncate text-xs font-medium text-muted">{label}</p>
        {loading ? <div className="skeleton mt-2 h-6 w-16" /> : <p className="mt-1 text-xl font-semibold tabular-nums tracking-tight text-ink">{value}</p>}
        {sub && !loading && <p className="mt-0.5 truncate text-xs text-faint">{sub}</p>}
      </div>
    </div>
  )
}

/** Small segmented control: options = [[value, label, count?, Icon?]]. */
function Segmented({ value, onChange, options, label, size = 'md' }) {
  return (
    <div className="inline-flex rounded-lg border border-line bg-raised/60 p-0.5" role="tablist" aria-label={label}>
      {options.map(([v, text, count, Icon]) => (
        <button
          key={v}
          role="tab"
          aria-selected={value === v}
          onClick={() => onChange(v)}
          title={typeof text === 'string' ? undefined : String(v)}
          className={`flex items-center gap-1.5 whitespace-nowrap rounded-md font-medium transition ${size === 'sm' ? 'px-2 py-1 text-xs' : 'px-3 py-1.5 text-xs'} ${
            value === v ? 'bg-surface text-ink shadow-sm' : 'text-muted hover:text-ink'
          }`}
        >
          {Icon && <Icon className="h-3.5 w-3.5" aria-hidden />}
          {text}
          {count != null && <span className={`rounded px-1 font-mono text-[10px] ${value === v ? 'bg-accent-soft text-accent-ink' : 'bg-line/60 text-faint'}`}>{count}</span>}
        </button>
      ))}
    </div>
  )
}

/** Overflow ("more") menu. items = [{label, icon, onClick, href, danger, disabled, hidden}] */
function ActionMenu({ items, label = 'More actions', align = 'right' }) {
  const [open, setOpen] = useState(false)
  const ref = useRef(null)
  useEffect(() => {
    if (!open) return undefined
    const close = (e) => {
      if (e.type === 'keydown' ? e.key === 'Escape' : !ref.current?.contains(e.target)) setOpen(false)
    }
    window.addEventListener('mousedown', close)
    window.addEventListener('keydown', close)
    return () => {
      window.removeEventListener('mousedown', close)
      window.removeEventListener('keydown', close)
    }
  }, [open])
  const shown = items.filter((i) => !i.hidden)
  return (
    <div className="relative inline-block" ref={ref}>
      <button className="btn-icon" onClick={() => setOpen((o) => !o)} aria-haspopup="menu" aria-expanded={open} aria-label={label} title={label}>
        <MoreHorizontal className="h-4 w-4" />
      </button>
      {open && (
        <div role="menu" className={`absolute z-30 mt-1 w-52 animate-fade-up rounded-lg border border-line bg-surface p-1 shadow-lift ${align === 'right' ? 'right-0' : 'left-0'}`}>
          {shown.map(({ label: l, icon: Icon, onClick, href, danger, disabled }) => {
            const cls = `menu-item ${danger ? 'text-bad hover:bg-bad-soft' : ''}`
            const body = (
              <>
                {Icon && <Icon className={`h-4 w-4 ${danger ? '' : 'text-muted'}`} aria-hidden />}
                {l}
              </>
            )
            return href ? (
              <a key={l} role="menuitem" className={cls} href={href} target="_blank" rel="noreferrer" onClick={() => setOpen(false)}>
                {body}
              </a>
            ) : (
              <button
                key={l}
                role="menuitem"
                className={cls}
                disabled={disabled}
                onClick={() => {
                  setOpen(false)
                  onClick?.()
                }}
              >
                {body}
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}

function EmptyState({ icon: Icon = Info, title, body, action, compact }) {
  return (
    <div className={`flex flex-col items-center text-center ${compact ? 'px-4 py-8' : 'px-6 py-16'}`}>
      <span className="flex h-10 w-10 items-center justify-center rounded-lg bg-raised text-muted">
        <Icon className="h-5 w-5" aria-hidden />
      </span>
      <p className="mt-3 text-sm font-semibold text-ink">{title}</p>
      {body && <p className="mt-1 max-w-sm text-sm text-muted">{body}</p>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  )
}

function ErrorBanner({ children, onRetry }) {
  return (
    <div role="alert" className="flex items-start gap-3 rounded-lg border border-bad/30 bg-bad-soft px-4 py-3 text-sm text-bad">
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden />
      <p className="min-w-0 flex-1">{children}</p>
      {onRetry && (
        <button className="btn-secondary shrink-0 py-1" onClick={onRetry}>
          <RotateCcw className="h-3.5 w-3.5" /> Retry
        </button>
      )}
    </div>
  )
}

/** Download a text file in the browser. */
function downloadText(filename, text, type = 'text/markdown') {
  const url = URL.createObjectURL(new Blob([text], { type: `${type};charset=utf-8` }))
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    return false
  }
}

/* ==================================================================================================== */
/* Evidence viewer: PDF page with the cited region highlighted */
/* ==================================================================================================== */

pdfjs.GlobalWorkerOptions.workerSrc = workerUrl

const ZOOMS = [0.5, 0.75, 1, 1.25, 1.5, 2, 3]

/** pdf.js reports a missing server as "Setting up fake worker failed: Failed to fetch dynamically imported module". */
function explain(e) {
  const msg = String(e?.message || e || '')
  if (/fake worker|dynamically imported module|Failed to fetch|NetworkError|Load failed/i.test(msg)) {
    return { offline: true, text: 'Could not reach the DocuMind server to load this PDF. It may be restarting or Docker may be stopped.' }
  }
  if (/Missing PDF|Unexpected server response \((404)/i.test(msg)) return { text: 'This document is no longer available on the server.' }
  if (/401|403/.test(msg)) return { text: 'The server refused access to this PDF (check the API key).' }
  return { text: msg || 'Could not load the PDF.' }
}

/**
 * Evidence viewer. Renders one page at a time and overlays the cited region: highlight = {page_no, bbox:[x0,y0,x1,y1], n, label}.
 * Backend bbox is in PDF points, top-left origin, in displayed orientation: multiply by the render scale, nothing else.
 * evidence = every source of the answer being read, so the reader can step through them without going back to the chat.
 */
function PdfViewer({ docId, docName, highlight, evidence = [], activeKey, onCite, names = {} }) {
  const canvasRef = useRef(null)
  const wrapRef = useRef(null)
  const renderTask = useRef(null)
  const [pdf, setPdf] = useState(null)
  const [pageNo, setPageNo] = useState(1)
  const [pageInput, setPageInput] = useState('1')
  const [size, setSize] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(false)
  const [box2, setBox2] = useState({ w: 600, h: 800 })
  const [zoom, setZoom] = useState(1) // multiplier of the fit mode
  const [fit, setFit] = useState('width') // 'width' | 'page'
  const [rendering, setRendering] = useState(false)
  const [attempt, setAttempt] = useState(0) // bump to reload after a failure

  useEffect(() => {
    const el = wrapRef.current
    if (!el || typeof ResizeObserver === 'undefined') return undefined
    const ro = new ResizeObserver(([entry]) =>
      setBox2({ w: Math.max(240, Math.floor(entry.contentRect.width) - 48), h: Math.max(240, Math.floor(entry.contentRect.height) - 48) }),
    )
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  useEffect(() => {
    let cancelled = false
    setPdf(null)
    setError(null)
    setSize(null)
    if (!docId) return undefined
    setLoading(true)
    const task = pdfjs.getDocument({ url: `${API_URL}/api/v1/documents/${docId}/file`, httpHeaders: authHeaders(), rangeChunkSize: 262144 })
    task.promise
      .then((doc) => {
        if (cancelled) return
        setPdf(doc)
        setPageNo(1)
      })
      .catch((e) => !cancelled && setError(explain(e)))
      .finally(() => !cancelled && setLoading(false))
    return () => {
      cancelled = true
      task?.destroy?.()
    }
  }, [docId, attempt])

  useEffect(() => {
    if (highlight?.page_no && pdf) setPageNo(Math.min(Math.max(1, highlight.page_no), pdf.numPages))
  }, [highlight, pdf])

  useEffect(() => setPageInput(String(pageNo)), [pageNo])

  const render = useCallback(async () => {
    if (!pdf || !canvasRef.current) return
    setRendering(true)
    const page = await pdf.getPage(pageNo)
    const base = page.getViewport({ scale: 1 })
    const fitScale = fit === 'page' ? Math.min(box2.w / base.width, box2.h / base.height) : box2.w / base.width
    const scale = fitScale * zoom
    const viewport = page.getViewport({ scale })
    const canvas = canvasRef.current
    const dpr = window.devicePixelRatio || 1
    canvas.width = Math.floor(viewport.width * dpr)
    canvas.height = Math.floor(viewport.height * dpr)
    canvas.style.width = `${viewport.width}px`
    canvas.style.height = `${viewport.height}px`
    renderTask.current?.cancel()
    const task = page.render({ canvasContext: canvas.getContext('2d'), viewport, transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined })
    renderTask.current = task
    try {
      await task.promise
      setSize({ w: viewport.width, h: viewport.height, scale })
    } catch (e) {
      if (e?.name !== 'RenderingCancelledException') setError(explain(e))
    } finally {
      setRendering(false)
    }
  }, [pdf, pageNo, box2, zoom, fit])

  useEffect(() => {
    render()
    return () => renderTask.current?.cancel()
  }, [render])

  const box = highlight && highlight.page_no === pageNo && Array.isArray(highlight.bbox) && highlight.bbox.length === 4 && size ? highlight.bbox : null
  const wholePage = box && size && (box[2] - box[0]) * size.scale > size.w * 0.92 && (box[3] - box[1]) * size.scale > size.h * 0.92

  const scrollToBox = useCallback(() => {
    if (!box || !wrapRef.current || !size) return
    const top = box[1] * size.scale - 96
    const left = box[0] * size.scale - 48
    wrapRef.current.scrollTo({ top: Math.max(0, top), left: Math.max(0, left), behavior: 'smooth' })
  }, [box, size])

  useEffect(() => {
    scrollToBox()
  }, [scrollToBox, highlight?.ts])

  const go = (n) => pdf && setPageNo(Math.min(Math.max(1, n), pdf.numPages))
  const zoomBy = (dir) => setZoom((z) => (dir > 0 ? ZOOMS.find((x) => x > z + 0.01) || z : [...ZOOMS].reverse().find((x) => x < z - 0.01) || z))
  const setFitMode = (f) => {
    setFit(f)
    setZoom(1)
  }

  const onKey = (e) => {
    if (/INPUT|SELECT/.test(e.target.tagName)) return
    if (e.key === 'ArrowRight' || e.key === 'PageDown') go(pageNo + 1)
    else if (e.key === 'ArrowLeft' || e.key === 'PageUp') go(pageNo - 1)
    else if (e.key === '+' || e.key === '=') zoomBy(1)
    else if (e.key === '-') zoomBy(-1)
    else if (e.key === '0') setFitMode('width')
    else return
    e.preventDefault()
  }

  const meta = docMeta(docName || '')
  const activeIdx = evidence.findIndex((s) => s.key === activeKey)
  const stepEvidence = (dir) => {
    if (!evidence.length) return
    const next = evidence[(Math.max(activeIdx, 0) + dir + evidence.length) % evidence.length]
    onCite?.(next)
  }
  const labelBelow = box && size && box[1] * size.scale < 30

  return (
    <div className="flex h-full min-h-0 flex-col bg-raised/50" onKeyDown={onKey} tabIndex={-1}>
      {/* header: document + open externally */}
      <div className="flex h-12 shrink-0 items-center gap-2 border-b border-line bg-surface px-4">
        <FileText className="h-4 w-4 shrink-0 text-faint" aria-hidden />
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-semibold text-ink" title={docName}>
            {docName ? meta.title : 'Evidence'}
          </p>
        </div>
        {docId && (
          <a className="btn-icon" href={`${API_URL}/api/v1/documents/${docId}/file#page=${pageNo}`} target="_blank" rel="noreferrer" title="Open PDF in a new tab" aria-label="Open PDF in a new tab">
            <ExternalLink className="h-4 w-4" />
          </a>
        )}
      </div>

      {/* evidence strip: every cited region of the answer being read */}
      {evidence.length > 0 && (
        <div className="flex shrink-0 items-center gap-2 border-b border-line bg-surface px-4 py-2">
          <span className="label shrink-0">Evidence</span>
          <div className="flex min-w-0 flex-1 gap-1 overflow-x-auto">
            {evidence.map((s) => {
              const on = s.key === activeKey
              return (
                <button
                  key={s.key}
                  onClick={() => onCite?.(s)}
                  title={`${s.document_name}, page ${s.page_no}${s.label ? `: ${s.label}` : ''}`}
                  className={`flex shrink-0 items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium transition ${
                    on ? 'border-mark bg-mark-soft text-mark-ink' : 'border-line bg-surface text-muted hover:border-faint/60 hover:text-ink'
                  }`}
                >
                  <span className={`font-mono font-bold ${on ? '' : 'text-accent-ink'}`}>{s.n}</span>
                  <span className="max-w-[120px] truncate">{docMeta(names[s.document_id] || s.document_name || '').company || docMeta(s.document_name || '').title}</span>
                  <span className="text-faint">p.{s.page_no}</span>
                </button>
              )
            })}
          </div>
          {evidence.length > 1 && (
            <div className="flex shrink-0 items-center">
              <button className="btn-icon h-7 w-7" onClick={() => stepEvidence(-1)} aria-label="Previous evidence" title="Previous evidence">
                <ChevronUp className="h-4 w-4" />
              </button>
              <button className="btn-icon h-7 w-7" onClick={() => stepEvidence(1)} aria-label="Next evidence" title="Next evidence">
                <ChevronDown className="h-4 w-4" />
              </button>
            </div>
          )}
        </div>
      )}

      <div ref={wrapRef} className="relative min-h-0 flex-1 overflow-auto p-6">
        {!docId && (
          <EmptyState icon={FileSearch} title="Evidence appears here" body="Select a numbered citation in an answer to open the exact page with the cited region highlighted." />
        )}
        {loading && (
          <div className="mx-auto w-full max-w-xl space-y-3 rounded-lg bg-surface p-8">
            <div className="skeleton h-5 w-1/2" />
            {[...Array(9)].map((_, i) => (
              <div key={i} className="skeleton h-3" style={{ width: `${70 + ((i * 37) % 30)}%` }} />
            ))}
          </div>
        )}
        {error && (
          <div className="card mx-auto flex max-w-md flex-col items-center p-6 text-center" role="alert">
            <span className="flex h-10 w-10 items-center justify-center rounded-lg bg-bad-soft text-bad">
              {error.offline ? <WifiOff className="h-5 w-5" /> : <FileText className="h-5 w-5" />}
            </span>
            <p className="mt-3 text-sm font-semibold text-ink">{error.offline ? 'PDF viewer is offline' : 'This PDF could not be shown'}</p>
            <p className="mt-1 text-sm text-muted">{error.text}</p>
            <button className="btn-secondary mt-4" onClick={() => setAttempt((a) => a + 1)}>
              <RotateCcw className="h-3.5 w-3.5" /> Retry
            </button>
          </div>
        )}
        {pdf && (
          <div className="relative mx-auto overflow-hidden rounded-sm bg-white shadow-lift ring-1 ring-black/5" style={{ width: size?.w, height: size?.h }}>
            <canvas ref={canvasRef} className={`block transition-opacity ${rendering && !size ? 'opacity-0' : ''}`} />
            {box && !wholePage && (
              <div
                key={highlight.ts}
                data-testid="citation-highlight"
                className="pointer-events-none absolute animate-mark-in"
                style={{
                  left: box[0] * size.scale - 4,
                  top: box[1] * size.scale - 3,
                  width: Math.max(10, (box[2] - box[0]) * size.scale + 8),
                  height: Math.max(10, (box[3] - box[1]) * size.scale + 6),
                  boxShadow: '0 0 0 9999px rgb(15 15 25 / 0.10)', // dims the rest of the page so the cited region stands out
                  borderRadius: 4,
                }}
              >
                <div className="absolute inset-0 animate-pulse-ring rounded-[4px] bg-mark/30 mix-blend-multiply ring-2 ring-mark" />
                <span
                  className={`absolute flex max-w-[280px] items-center gap-1 truncate rounded-md bg-ink px-1.5 py-0.5 text-[11px] font-semibold text-canvas shadow-lift ${
                    labelBelow ? 'top-full mt-1' : '-top-6'
                  } ${box[0] * size.scale > size.w * 0.5 ? 'right-0' : 'left-0'}`}
                >
                  [{highlight.n ?? '•'}] {highlight.label ? String(highlight.label).slice(0, 60) : 'cited region'}
                </span>
              </div>
            )}
            {box && wholePage && (
              <div key={highlight.ts} data-testid="citation-highlight" className="pointer-events-none absolute inset-0 animate-pulse-ring rounded-sm ring-4 ring-inset ring-mark">
                <span className="absolute left-2 top-2 rounded-md bg-ink px-1.5 py-0.5 text-[11px] font-semibold text-canvas">[{highlight.n ?? '•'}] whole page (OCR transcript)</span>
              </div>
            )}
          </div>
        )}
      </div>

      {/* controls: page navigation, back-to-citation, zoom and fit */}
      <div className="flex h-12 shrink-0 items-center justify-between gap-1 overflow-x-auto border-t border-line bg-surface px-2">
        <div className="flex shrink-0 items-center gap-0.5">
          <button className="btn-icon" onClick={() => go(pageNo - 1)} disabled={!pdf || pageNo <= 1} aria-label="Previous page" title="Previous page (←)">
            <ChevronLeft className="h-4 w-4" />
          </button>
          <form
            onSubmit={(e) => {
              e.preventDefault()
              go(parseInt(pageInput, 10) || pageNo)
            }}
            className="flex items-center gap-1.5 whitespace-nowrap text-xs text-muted"
          >
            <input
              aria-label="Page number"
              className="w-12 rounded-md border border-line bg-surface px-1 py-1 text-center font-mono text-xs text-ink focus:border-accent focus:outline-none"
              value={pageInput}
              onChange={(e) => setPageInput(e.target.value.replace(/\D/g, ''))}
              onBlur={() => go(parseInt(pageInput, 10) || pageNo)}
              disabled={!pdf}
            />
            <span className="font-mono">/ {pdf?.numPages ?? '–'}</span>
          </form>
          <button className="btn-icon" onClick={() => go(pageNo + 1)} disabled={!pdf || pageNo >= pdf.numPages} aria-label="Next page" title="Next page (→)">
            <ChevronRight className="h-4 w-4" />
          </button>
          {box && (
            <button className="btn-icon" onClick={scrollToBox} title="Scroll to the cited region" aria-label="Scroll to the cited region">
              <Crosshair className="h-4 w-4" />
            </button>
          )}
          {highlight && highlight.page_no !== pageNo && pdf && (
            <button className="btn-ghost whitespace-nowrap px-2 py-1 text-xs text-mark-ink" onClick={() => go(highlight.page_no)} title={`Back to the cited page ${highlight.page_no}`}>
              <Crosshair className="h-3.5 w-3.5" /> p.{highlight.page_no}
            </button>
          )}
        </div>
        <div className="flex shrink-0 items-center gap-0.5">
          <button className="btn-icon" onClick={() => zoomBy(-1)} disabled={!pdf || zoom <= ZOOMS[0]} aria-label="Zoom out" title="Zoom out (−)">
            <Minus className="h-4 w-4" />
          </button>
          <select
            aria-label="Zoom"
            className="rounded-md border border-line bg-surface px-1 py-1 font-mono text-xs text-ink focus:border-accent focus:outline-none"
            value={zoom}
            onChange={(e) => setZoom(Number(e.target.value))}
            disabled={!pdf}
          >
            {ZOOMS.map((z) => (
              <option key={z} value={z}>
                {Math.round(z * 100)}%
              </option>
            ))}
          </select>
          <button className="btn-icon" onClick={() => zoomBy(1)} disabled={!pdf || zoom >= ZOOMS[ZOOMS.length - 1]} aria-label="Zoom in" title="Zoom in (+)">
            <Plus className="h-4 w-4" />
          </button>
          <Segmented
            size="sm"
            label="Fit"
            value={fit}
            onChange={setFitMode}
            options={[
              ['width', <span key="w" className="sr-only">Fit width</span>, null, MoveHorizontal],
              ['page', <span key="p" className="sr-only">Fit page</span>, null, Maximize2],
            ]}
          />
        </div>
      </div>
    </div>
  )
}

/* ==================================================================================================== */
/* Conversation: streaming, verified answers, calculation breakdowns, export */
/* ==================================================================================================== */

const STEPS = [
  ['scoping', 'Scope'],
  ['analyzing', 'Understand'],
  ['retrieving', 'Search'],
  ['reranking', 'Rank'],
  ['generating', 'Draft'],
  ['verifying', 'Verify'],
]
const STEP_INDEX = { scoping: 0, analyzing: 1, cache_hit: 5, retrieving: 2, reranking: 3, generating: 4, repairing: 4, verifying: 5 }
const STAGE_TEXT = {
  scoping: 'Choosing which documents to search',
  analyzing: 'Understanding the question',
  cache_hit: 'Found an earlier verified answer',
  retrieving: 'Searching text, tables and figures',
  reranking: 'Ranking the evidence',
  generating: 'Drafting from the evidence only',
  repairing: 'Re-drafting statements that failed verification',
  verifying: 'Checking every statement and number against its source',
}

const KIND = {
  table_cell: [Table2, 'Table cell'],
  table: [Table2, 'Table'],
  figure: [ImageIcon, 'Figure'],
  text: [FileText, 'Text'],
}

/** Numbers each distinct source once per answer, in order of first use. */
function numberSources(claims) {
  const order = []
  const index = new Map()
  const keyOf = (c) => `${c.document_id}|${c.page_no}|${c.label || ''}|${JSON.stringify(c.bbox || '')}`
  const withNums = claims.map((cl) => ({
    ...cl,
    nums: (cl.citations || []).map((c) => {
      const k = keyOf(c)
      if (!index.has(k)) {
        index.set(k, order.length + 1)
        order.push({ ...c, n: order.length + 1 })
      }
      return index.get(k)
    }),
  }))
  return { claims: withNums, sources: order }
}

/** Sources of one answer, keyed the way the answer card keys them (so the viewer and the card agree on "active"). */
const keyedSources = (msgId, sources) => sources.map((s) => ({ ...s, key: `${msgId}:${s.n}` }))

/**
 * "a - b  [93736 - 88136]" -> { expression: 'a - b', inputs: [{name:'a', value:93736}, ...] }.
 * The calculator writes the expression, then the same expression with every operand substituted, in order.
 */
function parseFormula(formula) {
  const m = String(formula || '').match(/^(.*?)\s*\[(.*)\]\s*$/)
  if (!m) return null
  const expression = m[1].trim()
  const subst = m[2]
  const tokens = expression.match(/[A-Za-z_]\w*|\d+(?:\.\d+)?/g) || []
  const values = []
  const re = /\d+(?:\.\d+)?/g
  let mm
  while ((mm = re.exec(subst))) {
    let i = mm.index - 1
    while (i >= 0 && subst[i] === ' ') i -= 1
    let neg = false
    if (i >= 0 && subst[i] === '-') {
      let j = i - 1
      while (j >= 0 && subst[j] === ' ') j -= 1
      neg = j < 0 || '(*/+-'.includes(subst[j])
    }
    values.push((neg ? -1 : 1) * Number(mm[0]))
  }
  if (tokens.length !== values.length) return { expression, substituted: subst, inputs: [] }
  const seen = new Set()
  const inputs = []
  tokens.forEach((t, i) => {
    if (!/^[A-Za-z_]/.test(t) || seen.has(t)) return
    seen.add(t)
    inputs.push({ name: t, value: values[i] })
  })
  return { expression, substituted: subst, inputs }
}

/** The cited source whose label holds this number ($88,136 / (1,234) / 88136), if any. */
function sourceForValue(value, sources) {
  const target = Math.abs(Number(value))
  return sources.find((s) =>
    (String(s.label || '').match(/\(?-?\$?\d[\d,]*(?:\.\d+)?\)?/g) || []).some((tok) => Math.abs(Number(tok.replace(/[$,()]/g, ''))) === target),
  )
}

function CalcBreakdown({ claim, sources, activeKey, onCite, msgId }) {
  const parsed = parseFormula(claim.formula)
  if (!parsed) return null
  return (
    <div className="mt-2 overflow-hidden rounded-lg border border-line">
      <div className="flex items-center gap-2 border-b border-line bg-raised/60 px-3 py-1.5">
        <Calculator className="h-3.5 w-3.5 text-accent" aria-hidden />
        <span className="text-xs font-semibold text-ink">Calculation</span>
        <span className="ml-auto text-[11px] text-faint" title="The number was computed by the calculator from the cited values, not written by the model">
          Recomputed from cited values
        </span>
      </div>
      <div className="grid gap-x-4 gap-y-1 px-3 py-2 text-xs sm:grid-cols-[auto_1fr]">
        <span className="text-muted">Formula</span>
        <span className="font-mono text-ink">{parsed.expression}</span>
        {parsed.inputs.map((inp) => {
          const s = sourceForValue(inp.value, sources)
          const key = s ? `${msgId}:${s.n}` : null
          return (
            <Fragment key={inp.name}>
              <span className="font-mono text-muted">{inp.name}</span>
              <span className="flex min-w-0 flex-wrap items-center gap-x-2">
                <span className="font-mono text-ink">{fmtNumber(inp.value)}</span>
                {s && (
                  <button
                    className={`inline-flex min-w-0 items-center gap-1 rounded px-1 text-[11px] transition ${activeKey === key ? 'bg-mark-soft text-mark-ink' : 'text-muted hover:text-ink'}`}
                    onClick={() => onCite({ ...s, key })}
                    title="Show this value in the document"
                  >
                    <span className="font-mono font-bold text-accent-ink">[{s.n}]</span>
                    <span className="truncate">
                      {docMeta(s.document_name).company || s.document_name} p.{s.page_no}
                    </span>
                  </button>
                )}
              </span>
            </Fragment>
          )
        })}
        {claim.computed != null && (
          <>
            <span className="text-muted">Result</span>
            <span className="font-mono font-semibold text-ink">
              {parsed.substituted} = {String(claim.computed)}
            </span>
          </>
        )}
      </div>
    </div>
  )
}

function Stepper({ stage, detail, startedAt }) {
  const at = STEP_INDEX[stage] ?? 0
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [])
  const elapsed = startedAt ? Math.max(0, Math.round((now - startedAt) / 1000)) : 0
  return (
    <div className="card animate-fade-up overflow-hidden">
      <div className="flex items-center gap-1 px-4 pt-4">
        {STEPS.map(([k, label], i) => {
          const done = i < at
          const now = i === at
          return (
            <div key={k} className="flex flex-1 items-center gap-1 last:flex-none">
              <div className="flex flex-col items-center gap-1">
                <span
                  className={`flex h-6 w-6 items-center justify-center rounded-full text-[10px] font-bold transition ${
                    done ? 'bg-accent text-white dark:text-[#0e0e11]' : now ? 'bg-accent-soft text-accent-ink ring-2 ring-accent/40' : 'bg-raised text-faint'
                  }`}
                >
                  {done ? <Check className="h-3.5 w-3.5" /> : now ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : i + 1}
                </span>
                <span className={`hidden text-[11px] font-medium sm:block ${now ? 'text-ink' : 'text-faint'}`}>{label}</span>
              </div>
              {i < STEPS.length - 1 && <div className={`mb-4 h-0.5 flex-1 rounded-full transition-colors sm:mb-5 ${done ? 'bg-accent' : 'bg-line'}`} />}
            </div>
          )
        })}
      </div>
      <div className="mt-3 border-t border-line bg-raised/40 px-4 py-2">
        <p className="flex items-center gap-2 text-xs font-medium text-ink">
          <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" /> {STAGE_TEXT[stage] || 'Working'}…
          <span className="ml-auto font-mono text-[11px] font-normal tabular-nums text-faint">{elapsed}s</span>
        </p>
        {elapsed >= 15 && (
          <p className="mt-1 text-[11px] text-muted">
            The language model is responding slowly. DocuMind is still working and switches to a backup model if one doesn&apos;t answer within 25 seconds.
          </p>
        )}
        {detail?.queries?.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1">
            {detail.queries.slice(0, 5).map((q) => (
              <span key={q} className="chip max-w-full truncate bg-surface font-normal text-muted ring-1 ring-line">
                <FileSearch className="h-3 w-3 shrink-0" /> {q}
              </span>
            ))}
          </div>
        )}
        {detail?.candidates != null && stage !== 'retrieving' && <p className="mt-1 text-[11px] text-faint">{detail.candidates} candidate passages and table cells</p>}
      </div>
    </div>
  )
}

function SourceCard({ s, active, onCite }) {
  const [Icon, kind] = s.ocr ? [ScanLine, 'OCR text'] : KIND[s.kind] || KIND.text
  const m = docMeta(s.document_name || '')
  return (
    <button
      type="button"
      onClick={() => onCite(s)}
      className={`group flex w-full items-start gap-2 rounded-lg border px-3 py-2 text-left transition ${
        active ? 'border-mark bg-mark-soft' : 'border-line bg-surface hover:border-faint/60 hover:bg-raised/50'
      }`}
    >
      <span className={`mt-px flex h-5 min-w-[20px] items-center justify-center rounded font-mono text-[11px] font-bold ${active ? 'bg-mark text-[#1b1a17]' : 'bg-accent-soft text-accent-ink'}`}>{s.n}</span>
      <span className="min-w-0 flex-1">
        <span className="flex items-center gap-1.5 text-xs">
          <span className="truncate font-medium text-ink" title={s.document_name}>
            {m.company ? m.title : s.document_name}
          </span>
          <span className="shrink-0 text-muted">p.{s.page_no}</span>
          <span className="ml-auto flex shrink-0 items-center gap-1 text-[11px] text-faint">
            <Icon className="h-3 w-3" aria-hidden /> {kind}
          </span>
        </span>
        {s.label && <span className="mt-0.5 line-clamp-2 block text-xs leading-relaxed text-muted">{s.label}</span>}
      </span>
    </button>
  )
}

function answerMarkdown(claims, sources) {
  const body = claims
    .map((c) => {
      let t = `${c.text} ${c.nums.map((n) => `[${n}]`).join('')}`.trim()
      if (c.formula) t += `\n  - Calculation: \`${c.formula}\`${c.computed != null ? ` = ${c.computed}` : ''}`
      return t
    })
    .join('\n\n')
  const refs = sources.map((s) => `[${s.n}] ${s.document_name}, page ${s.page_no}${s.label ? `: ${s.label}` : ''}`).join('\n')
  return `${body}\n\nSources:\n${refs}`
}

function Answer({ m, activeKey, onCite, onRetry, onRegenerate, canRegenerate }) {
  const [copied, setCopied] = useState(false)
  const { claims, sources } = useMemo(() => numberSources(m.claims || []), [m.claims])
  const evidence = useMemo(() => keyedSources(m.id, sources), [m.id, sources])
  const cite = (s) => onCite({ ...s, key: `${m.id}:${s.n}`, evidence })
  const sourceKey = (s) => `${m.id}:${s.n}`
  const docsCited = new Set(sources.map((s) => s.document_id)).size

  const copy = async () => {
    if (await copyText(answerMarkdown(claims, sources))) {
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    }
  }

  if (m.streaming && !claims.length && !m.refusal && !m.error) return <Stepper stage={m.stage} detail={m.detail} startedAt={m.startedAt} />

  return (
    <div className="animate-fade-up space-y-2">
      {claims.length > 0 && (
        <article className="card overflow-hidden">
          <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-2">
            <span className="chip bg-ok-soft text-ok" title="Every statement below was checked against the cited source before it was shown">
              <ShieldCheck className="h-3 w-3" /> Verified answer
            </span>
            <span className="text-xs text-muted">
              {claims.length} statement{claims.length === 1 ? '' : 's'} · {sources.length} source{sources.length === 1 ? '' : 's'}
              {docsCited > 1 ? ` · ${docsCited} documents` : ''}
            </span>
            {m.done?.cached && (
              <span className="chip bg-raised text-muted" title="Served from the verified-answer cache">
                <Zap className="h-3 w-3" /> Cached
              </span>
            )}
            {m.streaming && <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" aria-label="Still answering" />}
            <div className="ml-auto flex items-center">
              <button className="btn-icon h-7 w-7" onClick={copy} aria-label="Copy answer with sources" title="Copy with sources">
                {copied ? <Check className="h-3.5 w-3.5 text-ok" /> : <Copy className="h-3.5 w-3.5" />}
              </button>
              {m.question && !m.streaming && (
                <button className="btn-icon h-7 w-7" onClick={() => onRegenerate(m.question)} disabled={!canRegenerate} aria-label="Regenerate answer" title="Regenerate (skips the answer cache)">
                  <RefreshCw className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
          </div>
          <div className="space-y-3 px-4 py-4">
            {claims.map((c, i) => (
              <div key={i}>
                <p className="text-[15px] leading-7 text-ink">
                  {c.text}
                  {c.nums.map((n) => {
                    const s = sources[n - 1]
                    const active = activeKey === sourceKey(s)
                    return (
                      <button
                        key={n}
                        type="button"
                        onClick={() => cite(s)}
                        title={`${s.document_name}, page ${s.page_no}${s.label ? `: ${s.label}` : ''}`}
                        aria-label={`Citation ${n}: ${s.document_name}, page ${s.page_no}`}
                        className={`relative -top-px ml-1 inline-flex h-5 min-w-[20px] items-center justify-center rounded px-1 align-middle font-mono text-[11px] font-bold transition ${
                          active ? 'bg-mark text-[#1b1a17] ring-1 ring-mark' : 'bg-accent-soft text-accent-ink hover:bg-accent hover:text-white dark:hover:text-[#0e0e11]'
                        }`}
                      >
                        {n}
                      </button>
                    )
                  })}
                </p>
                {c.formula && <CalcBreakdown claim={c} sources={sources} activeKey={activeKey} onCite={(s) => onCite({ ...s, evidence })} msgId={m.id} />}
                {c.low_confidence && (
                  <p className="mt-2 flex items-center gap-2 rounded-lg bg-warn-soft px-3 py-1.5 text-xs text-warn">
                    <ScanLine className="h-3.5 w-3.5" /> {c.caution || 'Based on OCR of a scanned page; check the page image.'}
                  </p>
                )}
              </div>
            ))}
          </div>
          {sources.length > 0 && (
            <div className="border-t border-line bg-raised/30 px-4 py-3">
              <p className="label mb-2">Sources</p>
              <div className="grid gap-1">
                {sources.map((s) => (
                  <SourceCard key={s.n} s={s} active={activeKey === sourceKey(s)} onCite={() => cite(s)} />
                ))}
              </div>
            </div>
          )}
        </article>
      )}

      {m.refusal && (
        <article className="card overflow-hidden" role="status">
          <div className="flex gap-3 p-4">
            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-raised text-muted">
              <ShieldAlert className="h-4 w-4" />
            </span>
            <div className="min-w-0 flex-1">
              <p className="text-sm font-semibold text-ink">No verified answer in these documents</p>
              <p className="mt-1 text-sm leading-relaxed text-muted">{m.refusal}</p>
              <p className="mt-2 text-xs text-faint">DocuMind refuses rather than guess. Rephrase the question or widen the scope to more documents.</p>
            </div>
            {m.question && !m.streaming && (
              <button className="btn-icon h-7 w-7 shrink-0" onClick={() => onRegenerate(m.question)} disabled={!canRegenerate} aria-label="Try again" title="Try again (skips the answer cache)">
                <RefreshCw className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
        </article>
      )}

      {(m.notices || []).map((n, i) => (
        <p key={i} className="flex items-start gap-2 rounded-lg bg-accent-soft/60 px-3 py-2 text-xs text-accent-ink">
          <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" /> {n}
        </p>
      ))}

      {m.error && (
        <div className="flex items-start gap-3 rounded-lg border border-bad/30 bg-bad-soft px-4 py-3" role="alert">
          <ShieldAlert className="mt-0.5 h-4 w-4 shrink-0 text-bad" />
          <div className="min-w-0 flex-1">
            <p className="text-sm font-medium text-bad">Could not answer right now</p>
            <p className="mt-0.5 break-words text-xs text-bad/80">{m.error}</p>
          </div>
          {m.question && (
            <button className="btn-secondary shrink-0 py-1" onClick={() => onRetry(m.question)}>
              <RotateCcw className="h-3.5 w-3.5" /> Retry
            </button>
          )}
        </div>
      )}

      {m.done && !m.streaming && (
        <p className="flex flex-wrap items-center gap-x-4 gap-y-1 px-1 text-[11px] text-faint">
          <span className="flex items-center gap-1">
            <Clock3 className="h-3 w-3" /> {(m.done.latency_ms / 1000).toFixed(1)}s
          </span>
          <span className="flex items-center gap-1">
            <Cpu className="h-3 w-3" /> {m.done.usage?.provider_calls ?? 0} model calls · {(m.done.usage?.tokens_in ?? 0).toLocaleString('en')} in / {(m.done.usage?.tokens_out ?? 0).toLocaleString('en')} out
          </span>
          {m.done.omitted_unverified_claims > 0 && (
            <span className="flex items-center gap-1">
              <ShieldAlert className="h-3 w-3" /> {m.done.omitted_unverified_claims} unverified statement{m.done.omitted_unverified_claims === 1 ? '' : 's'} withheld
            </span>
          )}
        </p>
      )}
    </div>
  )
}

function Empty({ docs, scoped, onAsk, disabled }) {
  const qs = suggestions(scoped.length ? scoped : docs.slice(0, 1))
  return (
    <div className="mx-auto flex max-w-2xl flex-col px-2 pt-6 sm:pt-10">
      <span className="flex h-10 w-10 items-center justify-center rounded-lg bg-accent-soft text-accent-ink">
        <ShieldCheck className="h-5 w-5" />
      </span>
      <h2 className="mt-4 text-xl font-semibold tracking-tight text-ink">Ask a question about your documents</h2>
      <p className="mt-1 text-sm text-muted">
        Every statement is verified against its source and linked to the exact page region. Numbers are recomputed from cited values. If the documents don&apos;t
        support an answer, you get a refusal instead of a guess.
      </p>
      {docs.length === 0 ? (
        <p className="mt-6 rounded-lg bg-warn-soft px-4 py-3 text-sm text-warn">No documents are ready yet. Upload one in Documents; it appears here when indexing finishes.</p>
      ) : (
        <div className="mt-6">
          <p className="label mb-2">Suggested questions</p>
          <div className="grid gap-2 sm:grid-cols-2">
            {qs.map((q) => (
              <button
                key={q}
                disabled={disabled}
                onClick={() => onAsk(q)}
                className="group flex items-center gap-2 rounded-lg border border-line bg-surface px-3 py-2 text-left text-sm text-ink transition hover:border-accent/50 hover:bg-raised/40 disabled:opacity-50"
              >
                <span className="flex-1">{q}</span>
                <ArrowRight className="h-3.5 w-3.5 shrink-0 text-faint transition group-hover:text-accent" />
              </button>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

function fromHistory(msgs) {
  const out = []
  let lastQ = null
  for (const m of msgs || []) {
    if (m.role === 'user') {
      lastQ = m.content
      out.push({ id: m.id, role: 'user', text: m.content })
    } else {
      out.push({
        id: m.id,
        role: 'assistant',
        question: lastQ,
        claims: m.refused ? [] : (m.claims || []).map((c) => ({ ...c, citations: (c.citations || []).map((ci) => ({ ...ci, kind: ci.kind || (ci.table_cell_id ? 'table_cell' : 'text') })) })),
        refusal: m.refused ? m.content : null,
        notices: [],
      })
    }
  }
  return out
}

/** First source of the newest answer, with that answer's evidence list, for opening it automatically. */
function firstSource(messages) {
  const m = [...messages].reverse().find((x) => x.role === 'assistant' && x.claims?.length)
  if (!m) return null
  const ev = keyedSources(m.id, numberSources(m.claims).sources)
  return ev[0] ? { ...ev[0], evidence: ev } : null
}

function conversationMarkdown(messages, scopeTitle) {
  const lines = [`# DocuMind conversation`, ``, `Scope: ${scopeTitle}`, `Exported: ${new Date().toLocaleString()}`, ``]
  for (const m of messages) {
    if (m.role === 'user') lines.push(`## Q: ${m.text}`, '')
    else if (m.claims?.length) {
      const { claims, sources } = numberSources(m.claims)
      lines.push('**Verified answer**', '', answerMarkdown(claims, sources), '')
    } else if (m.refusal) lines.push(`**No verified answer:** ${m.refusal}`, '')
    else if (m.error) lines.push(`**Not answered:** ${m.error}`, '')
  }
  return lines.join('\n')
}

function ChatPanel({ docs, docIds, sessionId, activeKey, onCite, onAutoCite, onSession, scopeTitle, onNewChat }) {
  const [messages, setMessages] = useState([])
  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [loadingHistory, setLoadingHistory] = useState(!!sessionId)
  const sessionRef = useRef(sessionId || null)
  const ctrlRef = useRef(null)
  const endRef = useRef(null)
  const taRef = useRef(null)
  const scopeKey = docIds.join(',')
  const firstScope = useRef(scopeKey)
  const { push } = useToast()

  // history loads once, for the conversation this panel was opened with (the parent remounts it per conversation);
  // later session-id updates from the parent must not replace the live messages
  const openedWith = useRef(sessionId)
  useEffect(() => {
    const sid = openedWith.current
    if (!sid) return
    let alive = true
    api
      .history(sid)
      .then((h) => {
        if (!alive) return
        const ms = fromHistory(h.messages || h)
        setMessages(ms)
        const s = firstSource(ms)
        if (s) onAutoCite?.(s)
      })
      .catch(() => alive && setMessages([]))
      .finally(() => alive && setLoadingHistory(false))
    return () => {
      alive = false
    }
  }, [])

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages])
  useEffect(() => () => ctrlRef.current?.abort(), [])

  // a different scope starts a new conversation, so follow-up rewriting never mixes documents
  useEffect(() => {
    if (scopeKey === firstScope.current) return
    firstScope.current = scopeKey
    sessionRef.current = null
    setMessages([])
  }, [scopeKey])

  useEffect(() => {
    const onKey = (e) => {
      if (e.key === '/' && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '')) {
        e.preventDefault()
        taRef.current?.focus()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  useEffect(() => {
    const ta = taRef.current
    if (!ta) return
    ta.style.height = 'auto'
    ta.style.height = `${Math.min(ta.scrollHeight, 180)}px`
  }, [input])

  const patchLast = (fn) =>
    setMessages((ms) => {
      const copy = ms.slice()
      copy[copy.length - 1] = fn(copy[copy.length - 1])
      return copy
    })

  async function ask(q, { fresh = false } = {}) {
    const question = q.trim()
    if (!question || busy) return
    setInput('')
    setBusy(true)
    const id = `${Date.now()}`
    setMessages((ms) => [...ms, { id: `u${id}`, role: 'user', text: question }, { id: `a${id}`, role: 'assistant', question, claims: [], notices: [], streaming: true, stage: 'scoping', detail: {}, startedAt: Date.now() }])
    const ctrl = new AbortController()
    ctrlRef.current = ctrl
    const got = []
    try {
      for await (const { event, data } of sseStream('/api/v1/chat/stream', {
        method: 'POST',
        json: { question, document_ids: docIds.length ? docIds : null, session_id: sessionRef.current, ...(fresh ? { fresh: true } : {}) },
        signal: ctrl.signal,
      })) {
        if (event === 'status') {
          if (data.session_id) sessionRef.current = data.session_id
          patchLast((m) => ({ ...m, stage: data.stage, detail: { ...m.detail, ...(data.queries ? { queries: data.queries } : {}), ...(data.candidates != null ? { candidates: data.candidates } : {}) } }))
        } else if (event === 'claim') {
          got.push(data)
          patchLast((m) => ({ ...m, claims: [...m.claims, data] }))
        } else if (event === 'refusal') {
          patchLast((m) => ({ ...m, refusal: data.message }))
        } else if (event === 'notice') {
          patchLast((m) => ({ ...m, notices: [...(m.notices || []), data.message] }))
        } else if (event === 'error') {
          patchLast((m) => ({ ...m, error: data.message }))
        } else if (event === 'done') {
          if (data.session_id) sessionRef.current = data.session_id
          patchLast((m) => ({ ...m, streaming: false, done: data }))
        }
      }
    } catch (e) {
      if (!ctrl.signal.aborted) {
        const msg = e instanceof ApiError ? e.message : 'The connection dropped while answering.'
        patchLast((m) => ({ ...m, error: msg }))
      } else {
        patchLast((m) => (m.claims.length || m.refusal ? m : { ...m, error: 'Stopped.' }))
      }
    } finally {
      patchLast((m) => ({ ...m, streaming: false }))
      setBusy(false)
      const ev = got.length ? keyedSources(`a${id}`, numberSources(got).sources) : []
      if (ev[0]) onAutoCite?.({ ...ev[0], evidence: ev })
      onSession?.(sessionRef.current)
    }
  }

  const exportChat = () => {
    downloadText(`documind-conversation-${new Date().toISOString().slice(0, 10)}.md`, conversationMarkdown(messages, scopeTitle))
    push({ tone: 'ok', title: 'Conversation exported', body: 'Saved as a Markdown file with every citation.' })
  }

  const ready = docs.length > 0
  const scopeLabel = docIds.length ? `${docIds.length} selected document${docIds.length === 1 ? '' : 's'}` : `all ${docs.length} documents`
  const answered = messages.some((m) => m.role === 'assistant' && !m.streaming && (m.claims?.length || m.refusal))

  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex h-12 shrink-0 items-center gap-2 border-b border-line bg-surface px-4">
        <MessagesSquare className="h-4 w-4 shrink-0 text-faint" aria-hidden />
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-semibold text-ink">{scopeTitle}</p>
        </div>
        <button className="btn-ghost px-2 py-1 text-xs" onClick={exportChat} disabled={!answered || busy} title="Download this conversation as Markdown">
          <Download className="h-3.5 w-3.5" /> <span className="hidden xl:inline">Export</span>
        </button>
        <button className="btn-secondary px-2 py-1 text-xs" onClick={onNewChat} title="Start a new conversation">
          <MessageSquarePlus className="h-3.5 w-3.5" /> <span className="hidden xl:inline">New</span>
        </button>
      </div>

      <div className="min-h-0 flex-1 overflow-auto px-4 py-6 sm:px-6" aria-live="polite">
        <div className="mx-auto max-w-3xl space-y-4">
          {loadingHistory && (
            <div className="space-y-3">
              <div className="skeleton ml-auto h-9 w-2/3 rounded-xl" />
              <div className="skeleton h-28 w-full rounded-xl" />
            </div>
          )}
          {!loadingHistory && messages.length === 0 && <Empty docs={docs} scoped={docs.filter((d) => docIds.includes(d.id))} onAsk={ask} disabled={busy} />}
          {messages.map((m) =>
            m.role === 'user' ? (
              <div key={m.id} className="flex animate-fade-up justify-end">
                <div className="max-w-[85%] rounded-xl rounded-br-sm bg-raised px-4 py-2 text-sm leading-relaxed text-ink ring-1 ring-line">{m.text}</div>
              </div>
            ) : (
              <Answer key={m.id} m={m} activeKey={activeKey} onCite={onCite} onRetry={ask} onRegenerate={(q) => ask(q, { fresh: true })} canRegenerate={!busy} />
            ),
          )}
          <div ref={endRef} />
        </div>
      </div>

      <div className="shrink-0 border-t border-line bg-surface px-4 pb-4 pt-3 sm:px-6">
        <form
          className="mx-auto max-w-3xl"
          onSubmit={(e) => {
            e.preventDefault()
            ask(input)
          }}
        >
          <div className={`flex items-end gap-2 rounded-xl border bg-surface p-2 transition focus-within:border-accent focus-within:shadow-ring ${ready ? 'border-line' : 'border-line opacity-60'}`}>
            <textarea
              ref={taRef}
              aria-label="Question"
              rows={1}
              className="max-h-[180px] min-h-[40px] flex-1 resize-none bg-transparent px-2 py-2 text-[15px] text-ink placeholder:text-faint focus:outline-none"
              placeholder={ready ? `Ask about ${scopeLabel}…` : 'Upload a document first'}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault()
                  ask(input)
                }
              }}
              maxLength={2000}
              disabled={!ready}
            />
            {busy ? (
              <button type="button" className="btn-secondary h-10 w-10 rounded-lg p-0" onClick={() => ctrlRef.current?.abort()} aria-label="Stop answering" title="Stop">
                <Square className="h-3.5 w-3.5 fill-current" />
              </button>
            ) : (
              <button type="submit" className="btn-primary h-10 w-10 rounded-lg p-0" disabled={!ready || !input.trim()} aria-label="Ask">
                <ArrowUp className="h-4 w-4" />
              </button>
            )}
          </div>
          <div className="mt-2 flex items-center justify-between gap-3 whitespace-nowrap px-1 text-[11px] text-faint">
            <span className="flex min-w-0 items-center gap-1.5">
              <ShieldCheck className="h-3 w-3 shrink-0" /> <span className="truncate">Searching {scopeLabel} · answers are verified before they are shown</span>
            </span>
            <span className="hidden items-center gap-1 2xl:flex">
              {input.length > 1500 && <span className={input.length > 1900 ? 'text-bad' : ''}>{input.length}/2000 ·</span>}
              <span className="kbd">↵</span> send · <span className="kbd">⇧↵</span> new line · <span className="kbd">/</span> focus
            </span>
          </div>
        </form>
      </div>
    </div>
  )
}

/* ==================================================================================================== */
/* Page: Documents (upload, KPIs, table/grid, notes) */
/* ==================================================================================================== */

const ACTIVE = ['queued', 'running', 'processing', 'uploaded']
const isActive = (d) => ACTIVE.includes(d.job_status || d.status)

const FILTERS = [
  ['all', 'All'],
  ['ready', 'Ready'],
  ['active', 'Processing'],
  ['attention', 'Needs attention'],
]

const SORTS = {
  recent: ['Recently added', (a, b) => new Date(b.created_at) - new Date(a.created_at)],
  name: ['Name (A–Z)', (a, b) => docMeta(a.filename).title.localeCompare(docMeta(b.filename).title)],
  pages: ['Most pages', (a, b) => (b.page_count || 0) - (a.page_count || 0)],
  tables: ['Most tables', (a, b) => (b.tables_count || 0) - (a.tables_count || 0)],
  notes: ['Most processing notes', (a, b) => (b.warnings?.length || 0) - (a.warnings?.length || 0)],
}

function matches(d, f) {
  if (f === 'ready') return d.queryable
  if (f === 'active') return isActive(d)
  if (f === 'attention') return d.status === 'failed' || d.failed_pages > 0 || d.partial
  return true
}

function Live({ doc, onUpdate }) {
  useJobProgress(doc.job_id, isActive(doc), onUpdate, onUpdate)
  return null
}

function ProgressBar({ doc, compact }) {
  const total = doc.page_count || 0
  const pct = total ? Math.min(100, Math.round((doc.pages_indexed / total) * 100)) : 0
  const active = isActive(doc)
  return (
    <div className="min-w-[120px]">
      <div className="flex items-baseline justify-between gap-2 text-xs">
        <span className="text-muted">
          <span className="font-mono text-ink">{fmtNumber(doc.pages_indexed)}</span>
          <span className="text-faint"> / {fmtNumber(total)}{compact ? '' : ' pages'}</span>
        </span>
        <span className="font-mono text-faint">{pct}%</span>
      </div>
      <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-raised" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label="Pages indexed">
        <div
          className={`h-full rounded-full transition-[width] duration-700 ${doc.status === 'failed' ? 'bg-bad' : pct === 100 ? 'bg-ok' : 'bg-accent'} ${active ? 'stripes animate-stripes' : ''}`}
          style={{ width: `${Math.max(pct, active ? 3 : 0)}%` }}
        />
      </div>
    </div>
  )
}

const NOTE_TONE = {
  bad: [XCircle, 'text-bad'],
  warn: [AlertTriangle, 'text-warn'],
  info: [Info, 'text-muted'],
}

/** Processing notes and facts for one document, shown in an expandable details panel. */
function DocDetails({ d }) {
  const ws = (d.warnings || []).map(humanWarning)
  const facts = [
    ['File', d.filename],
    ['Size', fmtBytes(d.size_bytes)],
    ['Added', d.created_at ? new Date(d.created_at).toLocaleString() : '–'],
    ['Pages indexed', `${fmtNumber(d.pages_indexed)} of ${fmtNumber(d.page_count)}`],
    ['Scanned pages (OCR)', fmtNumber(d.scanned_pages || 0)],
    ['Failed pages', fmtNumber(d.failed_pages || 0)],
  ]
  return (
    <div className="grid gap-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
        {facts.map(([k, v]) => (
          <Fragment key={k}>
            <dt className="text-muted">{k}</dt>
            <dd className="truncate text-ink" title={String(v)}>
              {v}
            </dd>
          </Fragment>
        ))}
      </dl>
      <div>
        <p className="label mb-2">Processing notes</p>
        {d.job_error && d.status === 'failed' && <p className="mb-2 rounded-md bg-bad-soft px-2 py-1 text-xs text-bad">{String(d.job_error).slice(0, 240)}</p>}
        {d.partial && <p className="mb-2 rounded-md bg-warn-soft px-2 py-1 text-xs text-warn">Some pages failed. Answers use the indexed pages only.</p>}
        {ws.length === 0 ? (
          <p className="text-xs text-muted">No notes: every page was processed without issues.</p>
        ) : (
          <ul className="space-y-1">
            {ws.map((w, i) => {
              const [Icon, cls] = NOTE_TONE[w.tone] || NOTE_TONE.info
              return (
                <li key={i} className="flex items-start gap-2 text-xs">
                  <Icon className={`mt-0.5 h-3.5 w-3.5 shrink-0 ${cls}`} aria-hidden />
                  <span className="min-w-0">
                    <span className="text-ink">{w.text}</span>
                    {w.detail && <span className="block text-faint">{w.detail}</span>}
                  </span>
                </li>
              )
            })}
          </ul>
        )}
      </div>
    </div>
  )
}

function docActions(d, { onRetry, onDelete, push, navigate }) {
  return [
    { label: 'Ask this document', icon: ShieldCheck, onClick: () => navigate(`/workspace?doc=${d.id}`), disabled: !d.queryable },
    { label: 'Open PDF', icon: ExternalLink, href: api.fileUrl(d.id) },
    { label: 'Retry failed pages', icon: RotateCcw, onClick: () => onRetry(d), hidden: !((d.failed_pages > 0 || d.status === 'failed') && d.job_id) },
    {
      label: 'Copy document ID',
      icon: Copy,
      onClick: async () => push({ tone: (await copyText(d.id)) ? 'ok' : 'bad', title: 'Document ID copied', body: d.id }),
    },
    { label: 'Delete', icon: Trash2, danger: true, onClick: () => onDelete(d) },
  ]
}

function NotesToggle({ d, open, onToggle }) {
  const n = (d.warnings || []).length
  const bad = d.status === 'failed' || d.failed_pages > 0
  return (
    <button
      className={`inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-xs transition hover:bg-raised ${bad ? 'text-bad' : n ? 'text-muted' : 'text-faint'}`}
      onClick={onToggle}
      aria-expanded={open}
      title="Show processing details"
    >
      {n ? `${n} note${n === 1 ? '' : 's'}` : 'Details'}
      <ChevronDown className={`h-3.5 w-3.5 transition ${open ? 'rotate-180' : ''}`} />
    </button>
  )
}

function DocRow({ d, onRetry, onDelete, onUpdate, push }) {
  const [open, setOpen] = useState(false)
  const navigate = useNavigate()
  const m = docMeta(d.filename)
  return (
    <>
      <tr className={`transition hover:bg-raised/40 ${open ? 'bg-raised/30' : ''}`}>
        <td className="td">
          <Live doc={d} onUpdate={onUpdate} />
          <div className="flex items-center gap-3">
            <DocMonogram filename={d.filename} size="sm" />
            <div className="min-w-0">
              <p className="truncate font-medium text-ink" title={m.title}>
                {m.title}
              </p>
              <p className="truncate text-xs text-faint" title={d.filename}>
                {d.filename} · {fmtBytes(d.size_bytes)}
              </p>
            </div>
          </div>
        </td>
        <td className="td">
          <div className="flex flex-col items-start gap-1">
            <StatusChip status={d.status} />
            <NotesToggle d={d} open={open} onToggle={() => setOpen((o) => !o)} />
          </div>
        </td>
        <td className="td w-48">
          <ProgressBar doc={d} compact />
        </td>
        <td className="td text-right font-mono text-xs tabular-nums">{fmtNumber(d.page_count)}</td>
        <td className="td text-right font-mono text-xs tabular-nums">{fmtNumber(d.tables_count)}</td>
        <td className="td text-right font-mono text-xs tabular-nums">{fmtNumber(d.figures_count)}</td>
        <td className="td whitespace-nowrap text-xs text-muted">{timeAgo(d.created_at)}</td>
        <td className="td whitespace-nowrap text-right">
          <div className="flex items-center justify-end gap-1">
            {d.queryable ? (
              <Link className="btn-secondary py-1 text-xs" to={`/workspace?doc=${d.id}`}>
                Ask <ArrowRight className="h-3.5 w-3.5" />
              </Link>
            ) : (
              <span className="btn-ghost pointer-events-none py-1 text-xs opacity-60">
                <Loader2 className="h-3.5 w-3.5 animate-spin" /> Indexing
              </span>
            )}
            <ActionMenu label={`Actions for ${d.filename}`} items={docActions(d, { onRetry, onDelete, push, navigate })} />
          </div>
        </td>
      </tr>
      {open && (
        <tr className="bg-raised/30">
          <td colSpan={8} className="border-t border-line px-4 pb-4 pt-3">
            <DocDetails d={d} />
          </td>
        </tr>
      )}
    </>
  )
}

function DocCard({ d, onRetry, onDelete, onUpdate, push }) {
  const [open, setOpen] = useState(false)
  const navigate = useNavigate()
  const m = docMeta(d.filename)
  return (
    <article className="card flex flex-col p-4">
      <Live doc={d} onUpdate={onUpdate} />
      <div className="flex items-start gap-3">
        <DocMonogram filename={d.filename} />
        <div className="min-w-0 flex-1">
          <h3 className="truncate text-sm font-semibold text-ink" title={m.title}>
            {m.title}
          </h3>
          <p className="mt-0.5 truncate text-xs text-faint" title={d.filename}>
            {d.filename} · {fmtBytes(d.size_bytes)} · {timeAgo(d.created_at)}
          </p>
        </div>
        <ActionMenu label={`Actions for ${d.filename}`} items={docActions(d, { onRetry, onDelete, push, navigate })} />
      </div>
      <div className="mt-3 flex items-center justify-between gap-2">
        <StatusChip status={d.status} />
        <NotesToggle d={d} open={open} onToggle={() => setOpen((o) => !o)} />
      </div>
      <div className="mt-3">
        <ProgressBar doc={d} />
      </div>
      <dl className="mt-3 grid grid-cols-3 gap-2 text-center">
        {[
          ['Pages', d.page_count],
          ['Tables', d.tables_count],
          ['Figures', d.figures_count],
        ].map(([k, v]) => (
          <div key={k} className="rounded-lg bg-raised/60 py-1.5">
            <dd className="font-mono text-sm font-semibold text-ink">{fmtCompact(v)}</dd>
            <dt className="text-[11px] text-muted">{k}</dt>
          </div>
        ))}
      </dl>
      {open && (
        <div className="mt-3 border-t border-line pt-3">
          <DocDetails d={d} />
        </div>
      )}
      <div className="mt-auto pt-4">
        {d.queryable ? (
          <Link className="btn-secondary w-full" to={`/workspace?doc=${d.id}`}>
            <ShieldCheck className="h-4 w-4" /> Ask this document
          </Link>
        ) : (
          <span className="btn-secondary pointer-events-none w-full opacity-60">
            <Loader2 className="h-4 w-4 animate-spin" /> Available when indexed
          </span>
        )}
      </div>
    </article>
  )
}

/** Compact upload strip: drop target + browse button + live upload queue. */
function UploadBar({ onFiles, queue, onClear }) {
  const [drag, setDrag] = useState(false)
  const input = useRef(null)
  const busy = queue.some((q) => q.state === 'uploading')
  return (
    <section
      aria-label="Upload documents"
      onDragOver={(e) => {
        e.preventDefault()
        setDrag(true)
      }}
      onDragLeave={() => setDrag(false)}
      onDrop={(e) => {
        e.preventDefault()
        setDrag(false)
        onFiles([...e.dataTransfer.files].filter((f) => /pdf$/i.test(f.type) || /\.pdf$/i.test(f.name)))
      }}
      className={`rounded-xl border border-dashed bg-surface transition ${drag ? 'border-accent bg-accent-soft/40' : 'border-line hover:border-faint/70'}`}
    >
      <div className="flex flex-wrap items-center gap-4 px-4 py-3">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-accent-soft text-accent-ink">
          <UploadCloud className="h-4 w-4" aria-hidden />
        </span>
        <div className="min-w-0 flex-1">
          <p className="text-sm font-medium text-ink">{drag ? 'Drop to upload' : 'Drag PDFs here to upload'}</p>
          <p className="text-xs text-muted">Digital or scanned PDFs, up to 100 MB and 800 pages each. Indexing starts automatically.</p>
        </div>
        <button className="btn-primary" disabled={busy} onClick={() => input.current?.click()}>
          {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Plus className="h-4 w-4" />}
          {busy ? 'Uploading…' : 'Upload PDFs'}
        </button>
        <input
          ref={input}
          type="file"
          accept="application/pdf,.pdf"
          multiple
          hidden
          onChange={(e) => {
            onFiles([...e.target.files])
            e.target.value = ''
          }}
        />
      </div>
      {queue.length > 0 && (
        <div className="border-t border-line px-4 py-2">
          <ul className="space-y-1">
            {queue.map((q) => (
              <li key={q.key} className="flex items-center gap-2 text-xs">
                {q.state === 'uploading' && <Loader2 className="h-3.5 w-3.5 animate-spin text-accent" />}
                {q.state === 'done' && <CheckCircle2 className="h-3.5 w-3.5 text-ok" />}
                {q.state === 'error' && <XCircle className="h-3.5 w-3.5 text-bad" />}
                <span className="truncate font-medium text-ink">{q.name}</span>
                <span className="truncate text-muted">{q.msg}</span>
              </li>
            ))}
          </ul>
          {!busy && (
            <button className="mt-1 text-xs font-medium text-muted hover:text-ink" onClick={onClear}>
              Clear
            </button>
          )}
        </div>
      )}
    </section>
  )
}

function Library() {
  const [docs, setDocs] = useState(null)
  const [error, setError] = useState('')
  const [queue, setQueue] = useState([])
  const [q, setQ] = useState('')
  const [filter, setFilter] = useState('all')
  const [sort, setSort] = useLocalState('dm-doc-sort', 'recent')
  const [view, setView] = useLocalState('dm-doc-view', 'table')
  const [toDelete, setToDelete] = useState(null)
  const { push } = useToast()

  const refresh = useCallback(async () => {
    try {
      const res = await api.listDocuments()
      setDocs(res.items || [])
      setError('')
    } catch (e) {
      setError(e.message)
    }
  }, [])

  useEffect(() => {
    refresh()
    const t = setInterval(refresh, 5000)
    return () => clearInterval(t)
  }, [refresh])

  const onUpdate = useCallback(() => refresh(), [refresh])

  const upload = async (files) => {
    for (const f of files) {
      const key = `${f.name}-${f.size}-${Date.now()}`
      setQueue((qs) => [{ key, name: f.name, state: 'uploading', msg: 'uploading…' }, ...qs].slice(0, 6))
      try {
        const r = await api.upload(f)
        const msg =
          { new: `processing ${r.page_count ?? ''} pages`, reused: 'already indexed: reused', attached: 'same content as an existing document', resume: 'resuming earlier processing' }[r.action] ||
          r.action
        setQueue((qs) => qs.map((x) => (x.key === key ? { ...x, state: 'done', msg } : x)))
        push({ tone: 'ok', title: `${f.name} uploaded`, body: msg })
      } catch (e) {
        setQueue((qs) => qs.map((x) => (x.key === key ? { ...x, state: 'error', msg: e.message } : x)))
        push({ tone: 'bad', title: `${f.name} was not accepted`, body: e.message })
      }
      refresh()
    }
  }

  const remove = async () => {
    const d = toDelete
    setToDelete(null)
    try {
      await api.deleteDocument(d.id)
      push({ tone: 'ok', title: 'Document deleted', body: d.filename })
      refresh()
    } catch (e) {
      push({ tone: 'bad', title: 'Delete failed', body: e.message })
    }
  }

  const retry = async (d) => {
    try {
      await api.retryJob(d.job_id)
      push({ tone: 'info', title: 'Retrying failed pages', body: d.filename })
      refresh()
    } catch (e) {
      push({ tone: 'bad', title: 'Retry failed', body: e.message })
    }
  }

  const list = useMemo(() => {
    const term = q.trim().toLowerCase()
    const out = (docs || []).filter((d) => matches(d, filter) && (!term || `${d.filename} ${docMeta(d.filename).title}`.toLowerCase().includes(term)))
    return out.sort((SORTS[sort] || SORTS.recent)[1])
  }, [docs, q, filter, sort])

  const totals = useMemo(() => {
    const ds = docs || []
    return {
      docs: ds.length,
      ready: ds.filter((d) => d.queryable).length,
      active: ds.filter(isActive).length,
      pages: ds.reduce((a, d) => a + (d.pages_indexed || 0), 0),
      pageTotal: ds.reduce((a, d) => a + (d.page_count || 0), 0),
      scanned: ds.reduce((a, d) => a + (d.scanned_pages || 0), 0),
      tables: ds.reduce((a, d) => a + (d.tables_count || 0), 0),
      figures: ds.reduce((a, d) => a + (d.figures_count || 0), 0),
    }
  }, [docs])

  const counts = useMemo(() => Object.fromEntries(FILTERS.map(([k]) => [k, (docs || []).filter((d) => matches(d, k)).length])), [docs])
  const loading = docs === null && !error

  return (
    <div className="h-full overflow-auto bg-canvas">
      <div className="mx-auto max-w-7xl space-y-6 px-4 py-6 sm:px-8 sm:py-8">
        <PageHeader
          title="Documents"
          description="Upload PDFs, follow indexing page by page, and open any document for cited, verified Q&A."
          actions={
            <Link className="btn-secondary" to="/workspace">
              <ShieldCheck className="h-4 w-4" /> Ask a question
            </Link>
          }
        />

        <UploadBar onFiles={upload} queue={queue} onClear={() => setQueue([])} />

        <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
          <Kpi icon={Files} label="Documents" value={fmtNumber(totals.docs)} sub={`${totals.ready} ready${totals.active ? ` · ${totals.active} processing` : ''}`} loading={loading} />
          <Kpi icon={FileText} label="Pages indexed" value={fmtCompact(totals.pages)} sub={`of ${fmtNumber(totals.pageTotal)} pages · ${fmtNumber(totals.scanned)} via OCR`} loading={loading} />
          <Kpi icon={Table2} label="Tables extracted" value={fmtCompact(totals.tables)} sub="cell-level citations" loading={loading} />
          <Kpi icon={ImageIcon} label="Figures" value={fmtCompact(totals.figures)} sub="charts and images" loading={loading} />
        </div>

        <section className="card overflow-hidden" aria-label="Documents">
          <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
            <Segmented label="Status filter" value={filter} onChange={setFilter} options={FILTERS.map(([k, l]) => [k, l, counts[k] ?? 0])} />
            <div className="ml-auto flex flex-wrap items-center gap-2">
              <div className="relative">
                <Search className="pointer-events-none absolute left-2.5 top-1/2 h-4 w-4 -translate-y-1/2 text-faint" />
                <input className="input w-56 py-1.5 pl-8" placeholder="Search documents" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search documents" />
              </div>
              <label className="sr-only" htmlFor="doc-sort">
                Sort
              </label>
              <div className="relative">
                <ArrowUpDown className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-faint" />
                <select id="doc-sort" className="select appearance-none pl-8" value={sort} onChange={(e) => setSort(e.target.value)}>
                  {Object.entries(SORTS).map(([k, [l]]) => (
                    <option key={k} value={k}>
                      {l}
                    </option>
                  ))}
                </select>
                <ChevronDown className="pointer-events-none absolute right-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-faint" />
              </div>
              <Segmented
                label="View"
                value={view}
                onChange={setView}
                options={[
                  ['table', <span key="t" className="sr-only">Table</span>, null, List],
                  ['grid', <span key="g" className="sr-only">Grid</span>, null, LayoutGrid],
                ]}
              />
            </div>
          </div>

          {error && (
            <div className="p-4">
              <ErrorBanner onRetry={refresh}>Could not reach the API ({error}). Retrying every few seconds.</ErrorBanner>
            </div>
          )}

          {loading ? (
            <div className="divide-y divide-line">
              {[0, 1, 2, 3].map((i) => (
                <div key={i} className="flex items-center gap-4 px-4 py-3">
                  <div className="skeleton h-8 w-7" />
                  <div className="flex-1 space-y-2">
                    <div className="skeleton h-3.5 w-1/3" />
                    <div className="skeleton h-3 w-1/4" />
                  </div>
                  <div className="skeleton h-2 w-40" />
                </div>
              ))}
            </div>
          ) : docs === null ? null : list.length === 0 ? (
            <EmptyState
              icon={Files}
              title={docs.length ? 'No documents match' : 'No documents yet'}
              body={docs.length ? 'Try another search term or status filter.' : 'Upload a PDF above. You can ask questions as soon as it is indexed.'}
              action={
                docs.length ? (
                  <button
                    className="btn-secondary"
                    onClick={() => {
                      setQ('')
                      setFilter('all')
                    }}
                  >
                    Clear filters
                  </button>
                ) : null
              }
            />
          ) : view === 'grid' ? (
            <div className="grid gap-4 p-4 sm:grid-cols-2 xl:grid-cols-3">
              {list.map((d) => (
                <DocCard key={d.id} d={d} onRetry={retry} onDelete={setToDelete} onUpdate={onUpdate} push={push} />
              ))}
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="min-w-full">
                <thead className="border-b border-line bg-raised/40">
                  <tr>
                    {[
                      ['Document', ''],
                      ['Status', ''],
                      ['Indexed pages', ''],
                      ['Pages', 'text-right'],
                      ['Tables', 'text-right'],
                      ['Figures', 'text-right'],
                      ['Added', ''],
                      ['', 'text-right'],
                    ].map(([h, cls], i) => (
                      <th key={i} className={`th ${cls}`}>
                        {h || <span className="sr-only">Actions</span>}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {list.map((d) => (
                    <DocRow key={d.id} d={d} onRetry={retry} onDelete={setToDelete} onUpdate={onUpdate} push={push} />
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {list.length > 0 && (
            <p className="border-t border-line px-4 py-2 text-xs text-faint">
              Showing {list.length} of {docs?.length ?? 0} documents
            </p>
          )}
        </section>
      </div>
      <ConfirmDialog
        open={!!toDelete}
        title="Delete this document?"
        body={toDelete ? `${toDelete.filename} and everything extracted from it (text, tables, figures and vectors) will be removed.` : ''}
        confirmLabel="Delete"
        onConfirm={remove}
        onCancel={() => setToDelete(null)}
      />
    </div>
  )
}

/* ==================================================================================================== */
/* Page: Ask (sources | conversation | evidence, resizable) */
/* ==================================================================================================== */

function SourcesRail({ docs, selected, setSelected, viewDoc, onView, sessions, sessionId, onOpenSession, onCollapse, loaded }) {
  const [q, setQ] = useState('')
  const list = useMemo(() => {
    const t = q.trim().toLowerCase()
    return docs.filter((d) => !t || `${d.filename} ${docMeta(d.filename).title}`.toLowerCase().includes(t))
  }, [docs, q])
  const all = selected.length === 0
  const toggle = (id) => setSelected((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id]))

  return (
    <div className="flex h-full min-h-0 flex-col bg-surface">
      <div className="flex h-12 shrink-0 items-center gap-2 border-b border-line px-4">
        <Files className="h-4 w-4 shrink-0 text-faint" aria-hidden />
        <p className="flex-1 text-sm font-semibold text-ink">Sources</p>
        <span className="text-xs text-faint">{all ? `All ${docs.length}` : `${selected.length} of ${docs.length}`}</span>
        {onCollapse && (
          <button className="btn-icon h-7 w-7" onClick={onCollapse} aria-label="Hide sources panel" title="Hide sources panel">
            <PanelLeftClose className="h-4 w-4" />
          </button>
        )}
      </div>
      <div className="shrink-0 space-y-2 border-b border-line p-3">
        <div className="relative">
          <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-faint" />
          <input className="input py-1.5 pl-8 text-xs" placeholder="Filter documents" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Filter documents" />
        </div>
        <div className="flex items-center justify-between text-xs">
          <span className="text-muted">{all ? 'Searching every document' : 'Searching the selected documents'}</span>
          <button className="font-medium text-accent-ink hover:underline disabled:text-faint disabled:no-underline" onClick={() => setSelected([])} disabled={all}>
            Use all
          </button>
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-2">
        {!loaded && (
          <div className="space-y-2 p-2">
            {[0, 1, 2, 3].map((i) => (
              <div key={i} className="skeleton h-8" />
            ))}
          </div>
        )}
        {loaded && docs.length === 0 && <EmptyState compact icon={Files} title="No documents ready" body="Documents appear here once indexing finishes." />}
        {loaded && docs.length > 0 && list.length === 0 && <p className="px-2 py-3 text-xs text-muted">No documents match “{q}”.</p>}
        <ul className="space-y-0.5">
          {list.map((d) => {
            const on = selected.includes(d.id)
            const m = docMeta(d.filename)
            return (
              <li key={d.id}>
                <div className={`group flex items-center gap-2 rounded-lg px-2 py-1.5 transition ${on ? 'bg-accent-soft/60' : 'hover:bg-raised/70'} ${viewDoc === d.id ? 'ring-1 ring-inset ring-accent/40' : ''}`}>
                  <button
                    role="checkbox"
                    aria-checked={on}
                    onClick={() => toggle(d.id)}
                    className={`flex h-4 w-4 shrink-0 items-center justify-center rounded border transition ${on ? 'border-accent bg-accent text-white dark:text-[#0e0e11]' : 'border-line bg-surface'}`}
                    aria-label={`Include ${d.filename}`}
                  >
                    {on && <Check className="h-3 w-3" strokeWidth={3} />}
                  </button>
                  <button className="flex min-w-0 flex-1 items-center gap-2 text-left" onClick={() => toggle(d.id)}>
                    <DocMonogram filename={d.filename} size="sm" />
                    <span className="min-w-0">
                      <span className="block truncate text-xs font-medium text-ink" title={m.title}>
                        {m.company || m.title}
                      </span>
                      <span className="block truncate text-[11px] text-faint">
                        {[m.company && [m.year, m.form].filter(Boolean).join(' '), `${fmtNumber(d.page_count)} pages`].filter(Boolean).join(' · ')}
                        {d.partial ? ' · partial' : ''}
                      </span>
                    </span>
                  </button>
                  <button className="btn-icon h-7 w-7 opacity-0 group-hover:opacity-100 focus:opacity-100" onClick={() => onView(d.id)} title="Open in evidence viewer" aria-label={`Open ${d.filename} in the evidence viewer`}>
                    <Eye className="h-3.5 w-3.5" />
                  </button>
                </div>
              </li>
            )
          })}
        </ul>

        {sessions.length > 0 && (
          <>
            <p className="label flex items-center gap-1.5 px-2 pb-1 pt-5">
              <History className="h-3 w-3" /> Recent conversations
            </p>
            <ul className="space-y-0.5">
              {sessions.slice(0, 12).map((s) => (
                <li key={s.id}>
                  <button
                    onClick={() => onOpenSession(s)}
                    className={`flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left transition ${sessionId === s.id ? 'bg-raised' : 'hover:bg-raised/60'}`}
                  >
                    <MessagesSquare className="mt-0.5 h-3.5 w-3.5 shrink-0 text-faint" />
                    <span className="min-w-0">
                      <span className="line-clamp-2 block text-xs text-ink">{s.title || 'Conversation'}</span>
                      <span className="block text-[11px] text-faint">{timeAgo(s.created_at)}</span>
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </>
        )}
      </div>
    </div>
  )
}

/** Vertical drag handle between two panels; keyboard: arrow keys. */
function Resizer({ onDrag, onReset, onStep, label }) {
  const start = (e) => {
    e.preventDefault()
    const move = (ev) => onDrag(ev.clientX)
    const up = () => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      document.body.style.cursor = ''
      document.body.style.userSelect = ''
    }
    document.body.style.cursor = 'col-resize'
    document.body.style.userSelect = 'none'
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
  }
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label={label}
      tabIndex={0}
      onPointerDown={start}
      onDoubleClick={onReset}
      onKeyDown={(e) => {
        if (e.key === 'ArrowLeft') onStep(-1)
        if (e.key === 'ArrowRight') onStep(1)
      }}
      className="group relative hidden w-px shrink-0 cursor-col-resize bg-line lg:block"
      title="Drag to resize · double-click to reset"
    >
      <span className="absolute inset-y-0 -left-1.5 -right-1.5 z-10" />
      <span className="absolute left-1/2 top-1/2 h-8 w-1 -translate-x-1/2 -translate-y-1/2 rounded-full bg-line transition group-hover:bg-accent group-focus:bg-accent" />
    </div>
  )
}

const RAIL = { min: 220, max: 380, def: 272 }
const SPLIT = { min: 35, max: 70, def: 55 }

function Workspace() {
  const [params] = useSearchParams()
  const [docs, setDocs] = useState([])
  const [loaded, setLoaded] = useState(false)
  const [selected, setSelected] = useState(() => (params.get('doc') ? [params.get('doc')] : []))
  const [viewDoc, setViewDoc] = useState(params.get('doc') || null)
  const [highlight, setHighlight] = useState(null)
  const [activeKey, setActiveKey] = useState(null)
  const [evidence, setEvidence] = useState([])
  const [error, setError] = useState('')
  const [sessions, setSessions] = useState([])
  const [chat, setChat] = useState({ key: 0, sessionId: params.get('session') || null })
  const [railOpen, setRailOpen] = useLocalState('dm-rail-open', true)
  const [railW, setRailW] = useLocalState('dm-rail-width', RAIL.def)
  const [split, setSplit] = useLocalState('dm-split', SPLIT.def)
  const [tab, setTab] = useState('chat')
  const panes = useRef(null)

  const load = useCallback(
    () =>
      api
        .listDocuments()
        .then((r) => {
          setDocs((r.items || []).filter((d) => d.queryable))
          setLoaded(true)
          setError('')
        })
        .catch((e) => setError(`Could not load documents (${e.message}). Retrying…`)),
    [],
  )
  useEffect(() => {
    load()
    const t = setInterval(load, 8000)
    return () => clearInterval(t)
  }, [load])

  const loadSessions = useCallback(() => {
    api
      .sessions()
      .then((r) => setSessions(r.sessions || []))
      .catch(() => {})
  }, [])
  useEffect(loadSessions, [loadSessions])

  const show = (c) => {
    setViewDoc(c.document_id)
    setActiveKey(c.key)
    setHighlight({ page_no: c.page_no, bbox: c.bbox, n: c.n, label: c.label, ts: Date.now() })
    if (c.evidence) setEvidence(c.evidence)
  }
  const onCite = useCallback((c) => {
    show(c)
    setTab('doc')
  }, [])

  // a new answer opens its first source, unless the reader is already looking at one
  const highlightRef = useRef(null)
  highlightRef.current = highlight
  const onAutoCite = useCallback((c) => {
    if (c.evidence) setEvidence(c.evidence)
    if (highlightRef.current) return
    show(c)
  }, [])

  const reset = () => {
    setHighlight(null)
    setActiveKey(null)
    setEvidence([])
    setTab('chat')
  }
  const openSession = (s) => {
    setSelected(Array.isArray(s.document_ids) ? s.document_ids.filter((id) => docs.some((d) => d.id === id)) : [])
    setChat((c) => ({ key: c.key + 1, sessionId: s.id }))
    reset()
  }
  const newChat = () => {
    setChat((c) => ({ key: c.key + 1, sessionId: null }))
    reset()
  }

  const onSession = useCallback(
    (id) => {
      if (id) setChat((c) => (c.sessionId === id ? c : { ...c, sessionId: id }))
      loadSessions()
    },
    [loadSessions],
  )

  const rect = () => panes.current?.getBoundingClientRect()
  const dragRail = (x) => {
    const r = rect()
    if (r) setRailW(Math.round(Math.min(RAIL.max, Math.max(RAIL.min, x - r.left))))
  }
  const dragSplit = (x) => {
    const r = rect()
    if (!r) return
    const left = r.left + (railOpen ? railW : 0)
    const width = r.width - (railOpen ? railW : 0)
    setSplit(Math.min(SPLIT.max, Math.max(SPLIT.min, ((x - left) / width) * 100)))
  }

  const names = useMemo(() => Object.fromEntries(docs.map((d) => [d.id, d.filename])), [docs])
  const scopeTitle = !loaded ? 'Conversation' : selected.length === 0 ? `All documents (${docs.length})` : selected.length === 1 ? docMeta(names[selected[0]] || '').title : `${selected.length} selected documents`

  const rail = (
    <SourcesRail
      docs={docs}
      loaded={loaded}
      selected={selected}
      setSelected={setSelected}
      viewDoc={viewDoc}
      onView={(id) => {
        setViewDoc(id)
        setHighlight(null)
        setTab('doc')
      }}
      sessions={sessions}
      sessionId={chat.sessionId}
      onOpenSession={openSession}
      onCollapse={() => setRailOpen(false)}
    />
  )

  return (
    <div className="flex h-full min-h-0 flex-col">
      {/* small screens: one panel at a time */}
      <div className="flex shrink-0 items-center gap-2 border-b border-line bg-surface px-3 py-2 lg:hidden">
        <Segmented
          label="Panel"
          value={tab}
          onChange={setTab}
          options={[
            ['sources', 'Sources', null, Files],
            ['chat', 'Conversation', null, MessagesSquare],
            ['doc', 'Evidence', null, FileText],
          ]}
        />
      </div>
      {error && (
        <div className="shrink-0 p-2">
          <ErrorBanner onRetry={load}>{error}</ErrorBanner>
        </div>
      )}

      <div ref={panes} className="relative flex min-h-0 flex-1">
        {/* sources */}
        <aside className={`min-h-0 shrink-0 border-r border-line ${tab === 'sources' ? 'flex w-full' : 'hidden'} ${railOpen ? 'lg:flex lg:w-[var(--rail)]' : 'lg:hidden'} flex-col`} style={{ '--rail': `${railW}px` }} aria-label="Sources">
          {rail}
        </aside>
        {railOpen && <Resizer label="Resize sources panel" onDrag={dragRail} onReset={() => setRailW(RAIL.def)} onStep={(d) => setRailW((w) => Math.min(RAIL.max, Math.max(RAIL.min, w + d * 16)))} />}
        {!railOpen && (
          <button
            className="hidden w-10 shrink-0 flex-col items-center gap-2 border-r border-line bg-surface pt-3 text-faint transition hover:text-ink lg:flex"
            onClick={() => setRailOpen(true)}
            aria-label="Show sources panel"
            title="Show sources panel"
          >
            <PanelLeftOpen className="h-4 w-4" />
            <span className="text-[11px] font-medium [writing-mode:vertical-rl]">Sources</span>
          </button>
        )}

        {/* conversation */}
        <section className={`min-h-0 min-w-0 flex-col ${tab === 'chat' ? 'flex' : 'hidden'} w-full lg:flex lg:w-[var(--split)] lg:shrink-0`} style={{ '--split': `calc((100% - ${railOpen ? railW : 40}px) * ${split / 100})` }} aria-label="Conversation">
          <ChatPanel
            key={chat.key}
            docs={docs}
            docIds={selected}
            sessionId={chat.sessionId}
            activeKey={activeKey}
            onCite={onCite}
            onAutoCite={onAutoCite}
            onSession={onSession}
            scopeTitle={scopeTitle}
            onNewChat={newChat}
          />
        </section>
        <Resizer label="Resize conversation and evidence panels" onDrag={dragSplit} onReset={() => setSplit(SPLIT.def)} onStep={(d) => setSplit((s) => Math.min(SPLIT.max, Math.max(SPLIT.min, s + d * 2)))} />

        {/* evidence */}
        <section className={`min-h-0 min-w-0 flex-1 flex-col ${tab === 'doc' ? 'flex' : 'hidden'} lg:flex`} aria-label="Evidence viewer">
          <PdfViewer docId={viewDoc} docName={names[viewDoc]} highlight={highlight} evidence={evidence} activeKey={activeKey} onCite={onCite} names={names} />
        </section>
      </div>
    </div>
  )
}

/* ==================================================================================================== */
/* Page: Insights (outcomes, usage, performance, reliability) */
/* ==================================================================================================== */

// Question outcomes are states, so they use the status colours, always with an icon and a label (never colour alone).
const OUTCOMES = [
  ['answered', 'Answered (verified)', 'bg-ok', CheckCircle2, 'text-ok'],
  ['refused', 'Refused (insufficient evidence)', 'bg-faint', ShieldAlert, 'text-muted'],
  ['no_reply', 'No reply (error or stopped)', 'bg-bad', XCircle, 'text-bad'],
]

const ERROR_LABEL = {
  rate_limited: 'Rate limit or quota',
  provider_unavailable: 'Provider overloaded',
  model_unavailable: 'Model withdrawn / not found',
  invalid_output: 'Invalid model output',
  network: 'Network',
  timeout: 'Timeout',
  request_too_large: 'Request too large',
  other: 'Other',
}

const STAGE_ORDER = ['extract', 'figure', 'embed']
const STAGE_INFO = {
  extract: ['Extract', 'Text, layout, tables, OCR'],
  figure: ['Figures', 'Figure descriptions'],
  embed: ['Embed', 'Vectors for semantic search'],
}
const STATE = {
  succeeded: [CheckCircle2, 'text-ok', 'Succeeded'],
  running: [Loader2, 'text-accent-ink', 'Running', true],
  leased: [Loader2, 'text-accent-ink', 'Running', true],
  pending: [Clock3, 'text-muted', 'Pending'],
  retry_wait: [RefreshCw, 'text-warn', 'Waiting to retry'],
  failed: [XCircle, 'text-bad', 'Failed'],
  skipped: [MinusCircle, 'text-faint', 'Skipped'],
}

const pct = (n, d) => (d ? `${Math.round((n / d) * 100)}%` : '0%')
const secs = (ms) => (ms == null ? '–' : ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${ms} ms`)

function Panel({ title, description, right, children, className = '' }) {
  return (
    <section className={`card p-4 ${className}`}>
      <SectionHeader title={title} description={description} right={right} />
      <div className="mt-4">{children}</div>
    </section>
  )
}

/** Hover tooltip shared by the charts: rows = [[label, value]]. */
function Tip({ title, rows, className = '' }) {
  return (
    <div className={`pointer-events-none absolute z-20 w-max min-w-[160px] animate-fade-up rounded-lg border border-line bg-surface p-2 text-xs shadow-lift ${className}`}>
      {title && <p className="mb-1 font-semibold text-ink">{title}</p>}
      {rows.map(([k, v]) => (
        <div key={k} className="flex justify-between gap-4 py-px">
          <span className="text-muted">{k}</span>
          <span className="font-mono text-ink">{v}</span>
        </div>
      ))}
    </div>
  )
}

/** 100% composition of question outcomes: thin segments with 2px gaps, legend with counts. */
function OutcomeComposition({ q }) {
  const [hover, setHover] = useState(null)
  const total = q.questions || 0
  const vals = { answered: q.answered || 0, refused: q.refusals || 0, no_reply: q.no_reply || 0 }
  return (
    <div>
      <div className="relative flex h-3 gap-0.5" role="img" aria-label={OUTCOMES.map(([k, l]) => `${l}: ${vals[k]}`).join(', ')}>
        {OUTCOMES.map(([k, l, bg]) =>
          vals[k] ? (
            <div
              key={k}
              className={`h-full first:rounded-l last:rounded-r ${bg} transition-opacity ${hover && hover !== k ? 'opacity-40' : ''}`}
              style={{ width: `${(vals[k] / Math.max(1, total)) * 100}%` }}
              onMouseEnter={() => setHover(k)}
              onMouseLeave={() => setHover(null)}
            />
          ) : null,
        )}
      </div>
      <ul className="mt-4 grid gap-2 sm:grid-cols-3">
        {OUTCOMES.map(([k, l, bg, Icon, txt]) => (
          <li key={k} className={`flex items-start gap-2 rounded-lg px-2 py-1.5 transition ${hover === k ? 'bg-raised' : ''}`} onMouseEnter={() => setHover(k)} onMouseLeave={() => setHover(null)}>
            <Icon className={`mt-0.5 h-4 w-4 shrink-0 ${txt}`} aria-hidden />
            <span className="min-w-0">
              <span className="block text-xs text-muted">{l}</span>
              <span className="text-lg font-semibold tabular-nums text-ink">{fmtNumber(vals[k])}</span>
              <span className="ml-1.5 text-xs text-faint">{pct(vals[k], total)}</span>
            </span>
          </li>
        ))}
      </ul>
      <p className="mt-3 text-xs text-faint">
        {fmtNumber(vals.answered)} + {fmtNumber(vals.refused)} + {fmtNumber(vals.no_reply)} = {fmtNumber(total)} questions. Every question ends in exactly one of these outcomes.
      </p>
    </div>
  )
}

/** Stacked daily columns (last 30 days), with a table view. */
function DailyOutcomes({ rows }) {
  const [hover, setHover] = useState(null)
  const [asTable, setAsTable] = useState(false)
  const max = Math.max(1, ...rows.map((r) => r.questions))
  const label = (d) => new Date(`${d}T00:00:00`).toLocaleDateString(undefined, { day: 'numeric', month: 'short' })
  return (
    <Panel
      title="Questions per day"
      description="Last 30 days, by outcome"
      right={<Segmented size="sm" label="Display" value={asTable ? 'table' : 'chart'} onChange={(v) => setAsTable(v === 'table')} options={[['chart', 'Chart'], ['table', 'Table']]} />}
    >
      {rows.length === 0 ? (
        <EmptyState compact icon={BarChart3} title="No questions in the last 30 days" />
      ) : asTable ? (
        <div className="max-h-56 overflow-auto">
          <table className="min-w-full text-xs">
            <thead>
              <tr className="text-left text-faint">
                <th className="py-1 pr-4 font-medium">Day</th>
                <th className="py-1 pr-4 text-right font-medium">Questions</th>
                <th className="py-1 pr-4 text-right font-medium">Answered</th>
                <th className="py-1 pr-4 text-right font-medium">Refused</th>
                <th className="py-1 text-right font-medium">No reply</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {rows.map((r) => (
                <tr key={r.day} className="font-mono text-ink">
                  <td className="py-1 pr-4 font-sans">{label(r.day)}</td>
                  <td className="py-1 pr-4 text-right">{r.questions}</td>
                  <td className="py-1 pr-4 text-right">{r.answered}</td>
                  <td className="py-1 pr-4 text-right">{r.refused}</td>
                  <td className="py-1 text-right">{r.no_reply}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div>
          <div className="flex h-44 items-end gap-1 border-b border-line">
            {rows.map((r, i) => (
              <div key={r.day} className="relative flex h-full min-w-[12px] max-w-[40px] flex-1 flex-col justify-end" onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
                <div className="flex flex-col-reverse gap-0.5" style={{ height: `${(r.questions / max) * 100}%` }}>
                  {OUTCOMES.map(([k, , bg]) =>
                    r[k] ? <div key={k} className={`${bg} first:rounded-b-sm last:rounded-t ${hover !== null && hover !== i ? 'opacity-40' : ''}`} style={{ flexGrow: r[k] }} /> : null,
                  )}
                </div>
                {hover === i && (
                  <Tip
                    className={`bottom-full mb-2 ${i > rows.length / 2 ? 'right-0' : 'left-0'}`}
                    title={label(r.day)}
                    rows={[['Questions', r.questions], ['Answered', r.answered], ['Refused', r.refused], ['No reply', r.no_reply]]}
                  />
                )}
              </div>
            ))}
          </div>
          <div className="mt-1 flex justify-between text-[11px] text-faint">
            <span>{label(rows[0].day)}</span>
            {rows.length > 1 && <span>{label(rows[rows.length - 1].day)}</span>}
          </div>
          <ul className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
            {OUTCOMES.map(([k, l, bg]) => (
              <li key={k} className="flex items-center gap-1.5">
                <span className={`h-2 w-2 rounded-sm ${bg}`} /> {l.split(' (')[0]}
              </li>
            ))}
          </ul>
        </div>
      )}
    </Panel>
  )
}

/** Ranked single-series bars with hover details. */
function RankedBars({ rows, value, label, format = fmtNumber, detail, empty = 'Nothing recorded yet.' }) {
  const [hover, setHover] = useState(null)
  const max = Math.max(1, ...rows.map(value))
  if (!rows.length) return <p className="text-sm text-muted">{empty}</p>
  return (
    <ul className="space-y-2">
      {rows.map((r, i) => (
        <li key={i} className="relative" tabIndex={0} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)} onFocus={() => setHover(i)} onBlur={() => setHover(null)}>
          <div className="flex items-baseline justify-between gap-4 text-xs">
            <span className="truncate text-ink">{label(r)}</span>
            <span className="shrink-0 font-mono tabular-nums text-ink">{format(value(r))}</span>
          </div>
          <div className="mt-1 h-2 rounded-sm bg-raised">
            <div className={`h-full rounded-sm transition-all duration-500 ${hover === i ? 'bg-accent-ink' : 'bg-accent'}`} style={{ width: `${Math.max(1.5, (value(r) / max) * 100)}%` }} />
          </div>
          {hover === i && detail && <Tip className="right-0 top-full mt-1" title={label(r)} rows={detail(r)} />}
        </li>
      ))}
    </ul>
  )
}

/** Median and 95th-percentile latency per purpose, as a range on one shared axis. */
function LatencyRanges({ rows }) {
  const [hover, setHover] = useState(null)
  const max = Math.max(1000, ...rows.map((r) => r.p95_ms || 0))
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => Math.round((max * f) / 100) * 100)
  if (!rows.length) return <p className="text-sm text-muted">No successful model calls yet.</p>
  return (
    <div>
      <ul className="space-y-3">
        {rows.map((r, i) => (
          <li key={r.purpose} className="relative grid grid-cols-[110px_1fr] items-center gap-3" onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
            <span className="truncate text-xs capitalize text-ink">{r.purpose.replace(/_/g, ' ')}</span>
            <div className="relative h-4">
              <div className="absolute inset-y-[7px] left-0 right-0 rounded bg-raised" />
              <div className="absolute inset-y-[6px] rounded bg-accent/40" style={{ left: `${(r.p50_ms / max) * 100}%`, width: `${Math.max(0.5, ((r.p95_ms - r.p50_ms) / max) * 100)}%` }} />
              <span className="absolute top-1/2 h-3 w-3 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-surface bg-accent" style={{ left: `${(r.p50_ms / max) * 100}%` }} />
              <span className="absolute top-1/2 h-3 w-3 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-surface bg-accent-ink" style={{ left: `${(r.p95_ms / max) * 100}%` }} />
              {hover === i && <Tip className="right-0 top-full mt-1" title={r.purpose.replace(/_/g, ' ')} rows={[['Median', secs(r.p50_ms)], ['95th percentile', secs(r.p95_ms)], ['Calls', fmtNumber(r.calls)]]} />}
            </div>
          </li>
        ))}
      </ul>
      <div className="ml-[122px] mt-2 flex justify-between text-[11px] text-faint">
        {ticks.map((t, i) => (
          <span key={i}>{secs(t)}</span>
        ))}
      </div>
      <ul className="mt-3 flex flex-wrap gap-x-4 text-xs text-muted">
        <li className="flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-full bg-accent" /> Median
        </li>
        <li className="flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-full bg-accent-ink" /> 95th percentile
        </li>
      </ul>
    </div>
  )
}

/** Recovered vs unresolved model-call failures per error class (two status colours + labels). */
function RecoveryByClass({ rows }) {
  const [hover, setHover] = useState(null)
  const max = Math.max(1, ...rows.map((r) => r.total))
  if (!rows.length) return <EmptyState compact icon={CheckCircle2} title="No failed model calls" />
  return (
    <div>
      <ul className="space-y-2">
        {rows.map((r, i) => {
          const unresolved = r.total - r.recovered
          return (
            <li key={r.error_class} className="relative" onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
              <div className="flex items-baseline justify-between gap-4 text-xs">
                <span className="truncate text-ink">{ERROR_LABEL[r.error_class] || r.error_class}</span>
                <span className="shrink-0 font-mono tabular-nums text-muted">
                  <span className="text-ok">{r.recovered}</span> / <span className="text-bad">{unresolved}</span>
                </span>
              </div>
              <div className="mt-1 flex h-2 gap-0.5" style={{ width: `${Math.max(2, (r.total / max) * 100)}%` }}>
                {r.recovered > 0 && <div className="h-full rounded-l-sm bg-ok last:rounded-r-sm" style={{ flexGrow: r.recovered }} />}
                {unresolved > 0 && <div className="h-full rounded-r-sm bg-bad first:rounded-l-sm" style={{ flexGrow: unresolved }} />}
              </div>
              {hover === i && <Tip className="right-0 top-full mt-1" title={ERROR_LABEL[r.error_class] || r.error_class} rows={[['Failed calls', r.total], ['Recovered', r.recovered], ['Unresolved', unresolved]]} />}
            </li>
          )
        })}
      </ul>
      <ul className="mt-3 flex flex-wrap gap-x-4 text-xs text-muted">
        <li className="flex items-center gap-1.5">
          <CheckCircle2 className="h-3.5 w-3.5 text-ok" /> Recovered by fallback or retry
        </li>
        <li className="flex items-center gap-1.5">
          <XCircle className="h-3.5 w-3.5 text-bad" /> Unresolved
        </li>
      </ul>
    </div>
  )
}

/** Pipeline checkpoints as a left-to-right processing flow, per document scope. */
function PipelineFlow({ rows }) {
  const [scope, setScope] = useState('active')
  const scoped = rows.filter((r) => scope === 'all' || r.scope === scope)
  const byStage = {}
  for (const r of scoped) {
    const s = (byStage[r.stage] = byStage[r.stage] || {})
    s[r.state] = (s[r.state] || 0) + r.n
  }
  const stages = [...STAGE_ORDER.filter((s) => byStage[s]), ...Object.keys(byStage).filter((s) => !STAGE_ORDER.includes(s))]
  const deletedOpen = rows.filter((r) => r.scope === 'deleted' && r.state !== 'succeeded' && r.state !== 'skipped').reduce((a, r) => a + r.n, 0)
  return (
    <Panel
      title="Processing pipeline"
      description="Page checkpoints per stage. Every page resumes from its last checkpoint after a crash or retry."
      right={
        <Segmented
          size="sm"
          label="Document scope"
          value={scope}
          onChange={setScope}
          options={[
            ['active', 'Current documents'],
            ['deleted', 'Deleted documents'],
            ['all', 'All'],
          ]}
        />
      }
    >
      {stages.length === 0 ? (
        <EmptyState compact icon={Layers} title="No checkpoints in this scope" />
      ) : (
        <ol className="flex flex-col gap-2 md:flex-row md:items-stretch">
          {stages.map((st, i) => {
            const counts = byStage[st]
            const total = Object.values(counts).reduce((a, b) => a + b, 0)
            const [name, desc] = STAGE_INFO[st] || [st, '']
            const done = counts.succeeded || 0
            return (
              <Fragment key={st}>
                <li className="flex-1 rounded-lg border border-line bg-raised/30 p-3">
                  <div className="flex items-baseline justify-between gap-2">
                    <p className="text-sm font-semibold text-ink">
                      <span className="mr-1.5 font-mono text-xs text-faint">{i + 1}</span>
                      {name}
                    </p>
                    <span className="font-mono text-xs text-muted">{pct(done, total)}</span>
                  </div>
                  <p className="text-xs text-faint">{desc}</p>
                  <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-raised">
                    <div className="h-full rounded-full bg-ok" style={{ width: pct(done, total) }} />
                  </div>
                  <ul className="mt-2 space-y-0.5">
                    {Object.entries(counts)
                      .sort((a, b) => b[1] - a[1])
                      .map(([state, n]) => {
                        const [Icon, cls, l, spin] = STATE[state] || [HelpCircle, 'text-muted', state]
                        return (
                          <li key={state} className="flex items-center justify-between text-xs">
                            <span className={`flex items-center gap-1.5 ${cls}`}>
                              <Icon className={`h-3.5 w-3.5 ${spin ? 'animate-spin' : ''}`} aria-hidden /> {l}
                            </span>
                            <span className="font-mono tabular-nums text-ink">{fmtNumber(n)}</span>
                          </li>
                        )
                      })}
                  </ul>
                </li>
                {i < stages.length - 1 && (
                  <li aria-hidden className="hidden items-center text-faint md:flex">
                    <ChevronRight className="h-4 w-4" />
                  </li>
                )}
              </Fragment>
            )
          })}
        </ol>
      )}
      {scope === 'active' && deletedOpen > 0 && (
        <p className="mt-3 flex items-center gap-1.5 text-xs text-faint">
          <Info className="h-3.5 w-3.5" /> {fmtNumber(deletedOpen)} unfinished checkpoints belong to deleted documents and need no action.
        </p>
      )}
    </Panel>
  )
}

/** Detailed failure log: model calls and pipeline tasks, filterable; pipeline tasks on current documents can be retried. */
function FailureLog({ data, onRetry, retrying }) {
  const [kind, setKind] = useState('tasks')
  const [state, setState] = useState('unresolved')
  const [scope, setScope] = useState('active')
  const [cls, setCls] = useState('all')
  const [term, setTerm] = useState('')
  const [open, setOpen] = useState(null)
  const [limit, setLimit] = useState(25)

  const tasks = data.failed_task_registry || []
  const calls = data.model_failures || []
  const t = term.trim().toLowerCase()

  const taskRows = tasks.filter(
    (r) =>
      (state === 'all' || (state === 'unresolved' ? !r.resolved_at : !!r.resolved_at)) &&
      (scope === 'all' || (scope === 'active' ? !r.document_deleted : r.document_deleted)) &&
      (!t || `${r.reason} ${r.filename} ${r.stage}`.toLowerCase().includes(t)),
  )
  const callRows = calls.filter(
    (r) =>
      (state === 'all' || (state === 'unresolved' ? !r.recovered : r.recovered)) &&
      (cls === 'all' || r.error_class === cls) &&
      (!t || `${r.error} ${r.model} ${r.purpose} ${r.filename || ''}`.toLowerCase().includes(t)),
  )
  const rows = kind === 'tasks' ? taskRows : callRows
  const classes = [...new Set(calls.map((r) => r.error_class))]
  const stateLabel = kind === 'tasks' ? ['Open', 'Resolved'] : ['Unresolved', 'Recovered']

  return (
    <section className="card overflow-hidden" id="failure-log">
      <div className="space-y-3 border-b border-line p-4">
        <SectionHeader
          title="Failure log"
          description={kind === 'tasks' ? 'Pipeline tasks that exhausted their retries. Nothing is dropped silently.' : 'Individual model calls that failed, and whether the request recovered.'}
          right={
            <Segmented
              label="Log"
              value={kind}
              onChange={(v) => {
                setKind(v)
                setOpen(null)
                setLimit(25)
              }}
              options={[
                ['tasks', 'Pipeline tasks', tasks.length],
                ['calls', 'Model calls', calls.length],
              ]}
            />
          }
        />
        <div className="flex flex-wrap items-center gap-2">
          <Segmented
            size="sm"
            label="State"
            value={state}
            onChange={setState}
            options={[
              ['unresolved', stateLabel[0]],
              ['resolved', stateLabel[1]],
              ['all', 'All'],
            ]}
          />
          {kind === 'tasks' ? (
            <Segmented
              size="sm"
              label="Documents"
              value={scope}
              onChange={setScope}
              options={[
                ['active', 'Current documents'],
                ['deleted', 'Deleted documents'],
                ['all', 'All'],
              ]}
            />
          ) : (
            <div className="relative">
              <select className="select appearance-none py-1 text-xs" value={cls} onChange={(e) => setCls(e.target.value)} aria-label="Error type">
                <option value="all">All error types</option>
                {classes.map((c) => (
                  <option key={c} value={c}>
                    {ERROR_LABEL[c] || c}
                  </option>
                ))}
              </select>
              <ChevronDown className="pointer-events-none absolute right-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-faint" />
            </div>
          )}
          <div className="relative ml-auto">
            <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-faint" />
            <input className="input w-56 py-1 pl-8 text-xs" placeholder="Search errors" value={term} onChange={(e) => setTerm(e.target.value)} aria-label="Search errors" />
          </div>
        </div>
      </div>

      {rows.length === 0 ? (
        <EmptyState
          compact
          icon={CheckCircle2}
          title={state === 'unresolved' ? `No ${kind === 'tasks' ? 'open tasks' : 'unresolved failures'} here` : 'Nothing matches these filters'}
          body={kind === 'tasks' && state === 'unresolved' && scope === 'active' ? 'Every page of every current document finished or was recovered.' : undefined}
        />
      ) : (
        <div className="overflow-x-auto">
          <table className="min-w-full">
            <thead className="border-b border-line bg-raised/40">
              <tr>
                {(kind === 'tasks' ? ['When', 'Document', 'Stage / page', 'Reason', 'Attempts', 'State', ''] : ['When', 'Model', 'Purpose', 'Error type', 'Outcome', '']).map((h, i) => (
                  <th key={i} className="th whitespace-nowrap">
                    {h || <span className="sr-only">Actions</span>}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-line">
              {rows.slice(0, limit).map((r) => {
                const isOpen = open === r.id
                const cols = kind === 'tasks' ? 7 : 6
                return (
                  <Fragment key={r.id}>
                    <tr className="align-top transition hover:bg-raised/40">
                      <td className="td whitespace-nowrap text-xs text-muted" title={new Date(r.created_at).toLocaleString()}>
                        {timeAgo(r.created_at)}
                      </td>
                      {kind === 'tasks' ? (
                        <>
                          <td className="td max-w-[14rem] text-xs">
                            <span className="block truncate text-ink" title={r.filename}>
                              {docMeta(r.filename || '').title}
                            </span>
                            {r.document_deleted && <span className="text-faint">deleted</span>}
                          </td>
                          <td className="td whitespace-nowrap font-mono text-xs">
                            {r.stage || '–'}
                            {r.page_no ? ` · p.${r.page_no}` : ''}
                          </td>
                          <td className="td max-w-md text-xs text-muted">
                            <span className="line-clamp-1">{r.reason}</span>
                          </td>
                          <td className="td text-right font-mono text-xs">{r.attempts}</td>
                          <td className="td">
                            {r.resolved_at ? (
                              <span className="chip bg-ok-soft text-ok">
                                <CheckCircle2 className="h-3 w-3" /> Resolved
                              </span>
                            ) : (
                              <span className="chip bg-bad-soft text-bad">
                                <XCircle className="h-3 w-3" /> Open
                              </span>
                            )}
                          </td>
                        </>
                      ) : (
                        <>
                          <td className="td whitespace-nowrap text-xs">
                            <span className="text-muted">{r.provider} · </span>
                            <span className="font-mono text-ink">{r.model}</span>
                          </td>
                          <td className="td whitespace-nowrap text-xs capitalize text-ink">
                            {String(r.purpose).replace(/_/g, ' ')}
                            <span className="block normal-case text-faint">{r.context === 'ingestion' ? docMeta(r.filename || '').title || 'ingestion' : r.context}</span>
                          </td>
                          <td className="td whitespace-nowrap text-xs text-ink">{ERROR_LABEL[r.error_class] || r.error_class}</td>
                          <td className="td">
                            {r.recovered ? (
                              <span className="chip bg-ok-soft text-ok">
                                <CheckCircle2 className="h-3 w-3" /> Recovered
                              </span>
                            ) : (
                              <span className="chip bg-bad-soft text-bad">
                                <XCircle className="h-3 w-3" /> Unresolved
                              </span>
                            )}
                          </td>
                        </>
                      )}
                      <td className="td whitespace-nowrap text-right">
                        <div className="flex items-center justify-end gap-1">
                          {kind === 'tasks' && !r.resolved_at && !r.document_deleted && (
                            <button className="btn-secondary py-1 text-xs" onClick={() => onRetry(r)} disabled={retrying === r.job_id}>
                              {retrying === r.job_id ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RotateCcw className="h-3.5 w-3.5" />} Retry
                            </button>
                          )}
                          <button className="btn-icon h-7 w-7" onClick={() => setOpen(isOpen ? null : r.id)} aria-expanded={isOpen} aria-label="Show full error" title="Show full error">
                            <ChevronDown className={`h-4 w-4 transition ${isOpen ? 'rotate-180' : ''}`} />
                          </button>
                        </div>
                      </td>
                    </tr>
                    {isOpen && (
                      <tr className="bg-raised/30">
                        <td colSpan={cols} className="px-4 pb-3 pt-2">
                          <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-surface p-3 font-mono text-[11px] text-muted">
                            {kind === 'tasks' ? r.reason : r.error}
                          </pre>
                          {kind === 'tasks' && r.document_deleted && <p className="mt-2 text-xs text-faint">The document was deleted, so this task cannot be retried and needs no action.</p>}
                        </td>
                      </tr>
                    )}
                  </Fragment>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
      <div className="flex items-center justify-between border-t border-line px-4 py-2 text-xs text-faint">
        <span>
          Showing {Math.min(limit, rows.length)} of {rows.length}
          {kind === 'calls' && calls.length >= 300 ? ' (latest 300 failed calls)' : ''}
        </span>
        {rows.length > limit && (
          <button className="font-medium text-accent-ink hover:underline" onClick={() => setLimit((l) => l + 25)}>
            Show more
          </button>
        )}
      </div>
    </section>
  )
}

function Admin() {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [at, setAt] = useState(null)
  const [retrying, setRetrying] = useState(null)
  const { push } = useToast()

  const load = useCallback(
    () =>
      api
        .usage()
        .then((d) => {
          setData(d)
          setError('')
          setAt(new Date())
        })
        .catch((e) => setError(e.message)),
    [],
  )
  useEffect(() => {
    load()
    const t = setInterval(load, 15000)
    return () => clearInterval(t)
  }, [load])

  const byModel = useMemo(() => {
    const m = {}
    for (const r of data?.by_purpose || []) {
      const k = `${r.provider} · ${r.model}`
      const a = (m[k] = m[k] || { label: k, calls: 0, failures: 0, tokens_in: 0, tokens_out: 0, ms: 0 })
      a.calls += r.calls || 0
      a.failures += r.failures || 0
      a.tokens_in += r.tokens_in || 0
      a.tokens_out += r.tokens_out || 0
      a.ms += (r.avg_latency_ms || 0) * (r.calls || 0)
    }
    return Object.values(m)
      .map((a) => ({ ...a, tokens: a.tokens_in + a.tokens_out, avg_latency_ms: a.calls ? Math.round(a.ms / a.calls) : 0 }))
      .sort((a, b) => b.calls - a.calls)
  }, [data])

  const byPurpose = useMemo(() => {
    const m = {}
    for (const r of data?.by_purpose || []) {
      const a = (m[r.purpose] = m[r.purpose] || { label: r.purpose, calls: 0, tokens_in: 0, tokens_out: 0 })
      a.calls += r.calls || 0
      a.tokens_in += r.tokens_in || 0
      a.tokens_out += r.tokens_out || 0
    }
    return Object.values(m).sort((a, b) => b.calls - a.calls)
  }, [data])

  const retry = async (r) => {
    setRetrying(r.job_id)
    try {
      const res = await api.retryJob(r.job_id)
      push({ tone: 'ok', title: 'Retry queued', body: `${res.requeued_pages ?? 0} page(s) requeued for ${docMeta(r.filename || '').title}` })
      load()
    } catch (e) {
      push({ tone: 'bad', title: 'Retry failed', body: e.message })
    } finally {
      setRetrying(null)
    }
  }

  const q = data?.queries || {}
  const qu = data?.query_usage || {}
  const rel = data?.reliability || {}
  const totalCalls = byModel.reduce((a, r) => a + r.calls, 0)
  const totalTokens = byModel.reduce((a, r) => a + r.tokens, 0)
  const providers = new Set((data?.by_purpose || []).map((r) => r.provider)).size
  const openTasks = (data?.failed_task_registry || []).filter((r) => !r.resolved_at && !r.document_deleted).length
  const detail = (r) => [
    ['Calls', fmtNumber(r.calls)],
    ['Tokens in', fmtNumber(r.tokens_in)],
    ['Tokens out', fmtNumber(r.tokens_out)],
    ...(r.avg_latency_ms != null ? [['Avg latency', secs(r.avg_latency_ms)]] : []),
  ]
  const nav = [
    ['outcomes', 'Question outcomes'],
    ['usage', 'Model usage'],
    ['performance', 'Performance'],
    ['reliability', 'Reliability'],
  ]

  return (
    <div className="h-full overflow-auto bg-canvas">
      <div className="mx-auto max-w-7xl space-y-8 px-4 py-6 sm:px-8 sm:py-8">
        <PageHeader
          title="Insights"
          description="Question outcomes, model usage, performance and reliability, computed from recorded events. All time unless noted."
          actions={
            <>
              <span className="flex items-center gap-1.5 text-xs text-faint">
                <span className={`h-1.5 w-1.5 rounded-full ${error ? 'bg-bad' : 'animate-pulse bg-ok'}`} /> {error ? 'Not updating' : `Live · updated ${at ? timeAgo(at.toISOString()) : '…'}`}
              </span>
              <button className="btn-secondary py-1 text-xs" onClick={load}>
                <RefreshCw className="h-3.5 w-3.5" /> Refresh
              </button>
            </>
          }
        />
        <nav className="-mt-4 flex flex-wrap gap-1 border-b border-line" aria-label="Sections">
          {nav.map(([id, l]) => (
            <a key={id} href={`#${id}`} className="-mb-px border-b-2 border-transparent px-3 py-2 text-xs font-medium text-muted transition hover:border-line hover:text-ink">
              {l}
            </a>
          ))}
        </nav>

        {error && <ErrorBanner onRetry={load}>Could not load insights: {error}</ErrorBanner>}

        {!data && !error ? (
          <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            {[...Array(8)].map((_, i) => (
              <Kpi key={i} label=" " loading />
            ))}
          </div>
        ) : data ? (
          <>
            {/* 1. question outcomes */}
            <section className="space-y-4" id="outcomes">
              <SectionHeader title="Question outcomes" description="What happened to every question asked." />
              <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
                <Kpi icon={MessageSquareText} label="Questions asked" value={fmtNumber(q.questions)} sub={`${fmtNumber(q.cached)} answers served from cache`} />
                <Kpi icon={ShieldCheck} tone="ok" label="Answered (verified)" value={fmtNumber(q.answered)} sub={`${pct(q.answered, q.questions)} of questions`} />
                <Kpi icon={ShieldAlert} tone="neutral" label="Refused" value={fmtNumber(q.refusals)} sub={`${pct(q.refusals, q.questions)} · not supported by the documents`} />
                <Kpi icon={XCircle} tone="bad" label="No reply" value={fmtNumber(q.no_reply)} sub={`${pct(q.no_reply, q.questions)} · error or stopped`} />
              </div>
              <div className="grid gap-4 lg:grid-cols-5">
                <Panel title="Outcome breakdown" description="Share of all questions" className="lg:col-span-3">
                  <OutcomeComposition q={q} />
                </Panel>
                <Panel title="Answered questions by type" description="As classified when the question was analysed" className="lg:col-span-2">
                  <RankedBars rows={data.answer_types || []} value={(r) => r.n} label={(r) => String(r.type).replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase())} />
                </Panel>
              </div>
              <DailyOutcomes rows={data.outcomes_by_day || []} />
            </section>

            {/* 2. model usage */}
            <section className="space-y-4" id="usage">
              <SectionHeader title="Model usage" description="Every model call, including local embeddings, across the provider fallback chain." />
              <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
                <Kpi icon={Cpu} label="Model calls" value={fmtCompact(totalCalls)} sub={`${byModel.length} models · ${providers} providers`} />
                <Kpi icon={Coins} label="Tokens processed" value={fmtCompact(totalTokens)} sub="ingestion and questions" />
                <Kpi icon={MessageSquareText} label="Question tokens" value={fmtCompact((qu.tokens_in || 0) + (qu.tokens_out || 0))} sub={`${fmtCompact(qu.tokens_in)} in · ${fmtCompact(qu.tokens_out)} out`} />
                <Kpi icon={Gauge} label="Calls per question" value={q.questions ? ((qu.calls || 0) / q.questions).toFixed(1) : '–'} sub={`${fmtNumber(qu.calls)} calls for ${fmtNumber(q.questions)} questions`} />
              </div>
              <div className="grid gap-4 lg:grid-cols-2">
                <Panel title="Calls by model" description="Hover a bar for tokens and latency">
                  <RankedBars rows={byModel} value={(r) => r.calls} label={(r) => r.label} detail={detail} />
                </Panel>
                <Panel title="Tokens by model" description="Input plus output tokens">
                  <RankedBars rows={[...byModel].filter((r) => r.tokens > 0).sort((a, b) => b.tokens - a.tokens)} value={(r) => r.tokens} label={(r) => r.label} format={fmtCompact} detail={detail} empty="No token usage recorded." />
                </Panel>
              </div>
              <Panel title="Calls by purpose" description="Where model calls are spent">
                <div className="grid gap-x-8 lg:grid-cols-2">
                  <RankedBars rows={byPurpose.slice(0, Math.ceil(byPurpose.length / 2))} value={(r) => r.calls} label={(r) => r.label.replace(/_/g, ' ')} detail={detail} />
                  <div className="mt-2 lg:mt-0">
                    <RankedBars rows={byPurpose.slice(Math.ceil(byPurpose.length / 2))} value={(r) => r.calls} label={(r) => r.label.replace(/_/g, ' ')} detail={detail} empty="" />
                  </div>
                </div>
              </Panel>
            </section>

            {/* 3. performance */}
            <section className="space-y-4" id="performance">
              <SectionHeader title="Performance" description="Latency of successful model calls and ingestion time per document." />
              <div className="grid gap-4 lg:grid-cols-5">
                <Panel title="Latency by purpose" description="Median and 95th percentile; hover for values" className="lg:col-span-3">
                  <LatencyRanges rows={data.latency || []} />
                </Panel>
                <div className="grid gap-4 lg:col-span-2">
                  <Kpi icon={Gauge} label="Avg model latency (questions)" value={secs(qu.avg_latency_ms)} sub="mean per model call while answering" />
                  <Kpi icon={Clock3} label="Median ingestion time" value={(() => {
                    const s = (data.per_document || []).map((d) => d.processing_seconds).filter((x) => x != null).sort((a, b) => a - b)
                    return s.length ? `${fmtNumber(s[Math.floor(s.length / 2)])} s` : '–'
                  })()} sub="per current document, upload to ready" />
                </div>
              </div>
              <section className="card overflow-hidden">
                <div className="border-b border-line px-4 py-3">
                  <SectionHeader title="Ingestion per document" description="Calls, tokens and wall-clock time for each current document" />
                </div>
                <div className="overflow-x-auto">
                  <table className="min-w-full">
                    <thead className="border-b border-line bg-raised/40">
                      <tr>
                        {['Document', 'Status', 'Pages', 'Model calls', 'Tokens in', 'Tokens out', 'Time'].map((h, i) => (
                          <th key={h} className={`th ${i > 1 ? 'text-right' : ''}`}>
                            {h}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-line">
                      {(data.per_document || []).length === 0 && (
                        <tr>
                          <td className="td text-muted" colSpan={7}>
                            No documents yet.
                          </td>
                        </tr>
                      )}
                      {(data.per_document || []).map((r) => (
                        <tr key={r.document_id} className="transition hover:bg-raised/40">
                          <td className="td">
                            <div className="flex items-center gap-2">
                              <DocMonogram filename={r.filename} size="sm" />
                              <span className="max-w-[16rem] truncate font-medium">{docMeta(r.filename).title}</span>
                            </div>
                          </td>
                          <td className="td">
                            <StatusChip status={r.status} />
                          </td>
                          {['page_count', 'api_calls', 'tokens_in', 'tokens_out'].map((k) => (
                            <td key={k} className="td text-right font-mono text-xs tabular-nums">
                              {fmtNumber(r[k])}
                            </td>
                          ))}
                          <td className="td text-right font-mono text-xs tabular-nums">{r.processing_seconds != null ? `${fmtNumber(r.processing_seconds)} s` : '–'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </section>
            </section>

            {/* 4. reliability */}
            <section className="space-y-4" id="reliability">
              <SectionHeader title="Reliability" description="Failures are recorded, retried and, where possible, absorbed by a fallback model." />
              <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
                <Kpi icon={AlertTriangle} tone="warn" label="Failed model calls" value={fmtNumber(rel.total)} sub={`${pct(rel.total, totalCalls)} of all calls`} />
                <Kpi icon={CheckCircle2} tone="ok" label="Recovered" value={fmtNumber(rel.recovered)} sub="fallback model or retry succeeded" />
                <Kpi icon={XCircle} tone="bad" label="Unresolved" value={fmtNumber(rel.unresolved)} sub="request did not complete" />
                <Kpi icon={openTasks ? XCircle : CheckCircle2} tone={openTasks ? 'bad' : 'ok'} label="Open pipeline tasks" value={fmtNumber(openTasks)} sub="on current documents" />
              </div>
              <div className="grid gap-4 lg:grid-cols-5">
                <Panel title="Failed calls by cause" description="Recovered vs unresolved; hover for counts" className="lg:col-span-2">
                  <RecoveryByClass rows={rel.by_class || []} />
                </Panel>
                <div className="lg:col-span-3">
                  <PipelineFlow rows={data.stage_states_by_scope || []} />
                </div>
              </div>
              <FailureLog data={data} onRetry={retry} retrying={retrying} />
            </section>
          </>
        ) : null}
      </div>
    </div>
  )
}

/* ==================================================================================================== */
/* App shell: collapsible navigation, routing */
/* ==================================================================================================== */

const NAV = [
  { to: '/', end: true, icon: Files, label: 'Documents', hint: 'Upload and track documents' },
  { to: '/workspace', icon: MessagesSquare, label: 'Ask', hint: 'Cited, verified answers' },
  { to: '/admin', icon: BarChart3, label: 'Insights', hint: 'Outcomes, usage, reliability' },
]

function ThemeSwitch({ collapsed }) {
  const [mode, setMode] = useTheme()
  const opts = [
    ['light', Sun, 'Light'],
    ['dark', Moon, 'Dark'],
    ['system', Monitor, 'System'],
  ]
  if (collapsed) {
    const next = { light: 'dark', dark: 'system', system: 'light' }[mode]
    const [, Icon] = opts.find((o) => o[0] === mode)
    return (
      <button className="btn-icon mx-auto flex" onClick={() => setMode(next)} title={`Theme: ${mode} (click to change)`} aria-label="Change theme">
        <Icon className="h-4 w-4" />
      </button>
    )
  }
  return (
    <div className="flex rounded-lg border border-line bg-raised/60 p-0.5" role="radiogroup" aria-label="Theme">
      {opts.map(([v, Icon, label]) => (
        <button
          key={v}
          role="radio"
          aria-checked={mode === v}
          onClick={() => setMode(v)}
          title={label}
          className={`flex flex-1 items-center justify-center gap-1.5 rounded-md py-1 text-[11px] font-medium transition ${mode === v ? 'bg-surface text-ink shadow-sm' : 'text-faint hover:text-muted'}`}
        >
          <Icon className="h-3.5 w-3.5" />
          {label}
        </button>
      ))}
    </div>
  )
}

function Sidebar({ collapsed, onToggle, onNavigate }) {
  return (
    <div className="flex h-full flex-col gap-2 bg-surface px-3 py-4">
      <div className={`flex h-10 items-center ${collapsed ? 'justify-center' : 'justify-between'} px-1`}>
        <Logo collapsed={collapsed} />
        {!collapsed && onToggle && (
          <button className="btn-icon hidden h-7 w-7 lg:inline-flex" onClick={onToggle} aria-label="Collapse navigation" title="Collapse navigation">
            <PanelLeftClose className="h-4 w-4" />
          </button>
        )}
      </div>
      <nav aria-label="Main" className="mt-4 flex flex-col gap-1">
        {!collapsed && <p className="label px-2 pb-1">Workspace</p>}
        {NAV.map(({ to, end, icon: Icon, label, hint }) => (
          <NavLink
            key={to}
            to={to}
            end={end}
            onClick={onNavigate}
            title={collapsed ? `${label}: ${hint}` : hint}
            className={({ isActive }) =>
              `group relative flex h-9 items-center gap-2 rounded-lg px-2 text-sm font-medium transition ${isActive ? 'bg-accent-soft text-accent-ink' : 'text-muted hover:bg-raised hover:text-ink'} ${
                collapsed ? 'justify-center' : ''
              }`
            }
          >
            {({ isActive }) => (
              <>
                {isActive && <span className="absolute -left-3 top-1/2 h-5 w-0.5 -translate-y-1/2 rounded-r-full bg-accent" />}
                <Icon className="h-4 w-4 shrink-0" aria-hidden />
                {!collapsed && <span className="truncate">{label}</span>}
              </>
            )}
          </NavLink>
        ))}
      </nav>
      <div className="mt-auto space-y-2">
        <HealthIndicator collapsed={collapsed} />
        <ThemeSwitch collapsed={collapsed} />
        {collapsed && onToggle && (
          <button className="btn-icon mx-auto flex" onClick={onToggle} aria-label="Expand navigation" title="Expand navigation">
            <PanelLeftOpen className="h-4 w-4" />
          </button>
        )}
      </div>
    </div>
  )
}

function AppShell() {
  const [collapsed, setCollapsed] = useLocalState('dm-sidebar-collapsed', false)
  const [mobileOpen, setMobileOpen] = useState(false)
  const loc = useLocation()
  useEffect(() => setMobileOpen(false), [loc.pathname])

  return (
    <div className="flex h-full bg-canvas">
      <aside className={`hidden shrink-0 border-r border-line bg-surface transition-[width] duration-200 lg:block ${collapsed ? 'w-16' : 'w-56'}`}>
        <Sidebar collapsed={collapsed} onToggle={() => setCollapsed((c) => !c)} />
      </aside>

      {mobileOpen && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-black/40" onClick={() => setMobileOpen(false)} />
          <aside className="absolute inset-y-0 left-0 w-64 animate-fade-up border-r border-line bg-surface">
            <button className="btn-icon absolute right-3 top-5" onClick={() => setMobileOpen(false)} aria-label="Close menu">
              <X className="h-4 w-4" />
            </button>
            <Sidebar collapsed={false} onNavigate={() => setMobileOpen(false)} />
          </aside>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center gap-3 border-b border-line bg-surface px-4 lg:hidden">
          <button className="btn-icon" onClick={() => setMobileOpen(true)} aria-label="Open menu">
            <Menu className="h-5 w-5" />
          </button>
          <Logo />
        </header>
        <main className="min-h-0 flex-1 overflow-hidden">
          <Routes>
            <Route path="/" element={<Library />} />
            <Route path="/workspace" element={<Workspace />} />
            <Route path="/admin" element={<Admin />} />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </main>
      </div>
    </div>
  )
}

/* ==================================================================================================== */
/* Root: toasts around the app shell                                                                     */
/* ==================================================================================================== */

export default function App() {
  return (
    <ToastProvider>
      <AppShell />
    </ToastProvider>
  )
}
