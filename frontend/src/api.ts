import type { SpeechSegment } from './audio/vad'
import type { FaceStats } from './face/stats'
export type InterviewType = 'behavioural' | 'technical' | 'mixed' | 'case' | 'roleplay'
export type Stage = 'screen' | 'full' | 'final'
export type Difficulty = 'easy' | 'medium' | 'hard'
export type Style = 'friendly' | 'neutral' | 'tough'

export interface PackOptions {
  interview_type: InterviewType
  stage: Stage
  num_questions: number
  minutes: number | null
  difficulty: Difficulty
  style: Style
  interviewer_name: string
  voice: string
  /** Your own questions for the interviewer (older packs carry none: treat as []). */
  my_questions?: MyQuestion[]
  /** Ask the must-ask questions in list order. */
  my_questions_in_order?: boolean
}

export type MyQuestionMode = 'must' | 'may'

/** One of your own questions (`options.my_questions`). `station` is required for a stations brief, null otherwise. */
export interface MyQuestion {
  text: string
  mode: MyQuestionMode
  category: string | null
  station: string | null
}

/** Contract caps on `options.my_questions`. */
export const MY_QUESTIONS_MAX = 10
export const MY_QUESTIONS_MAX_MUST = 5
export const MY_QUESTION_MAX_CHARS = 300

export type MaterialKind = 'job' | 'candidate' | 'organisation' | 'format' | 'other'
export type MaterialSource = 'paste' | 'pdf' | 'text_file' | 'research'

export interface MaterialInput {
  name: string
  kind: MaterialKind
  source: MaterialSource
  text: string
}

export interface Material extends MaterialInput {
  id: string
  position: number
  /** A legacy pack's text shown as a material; saving the pack stores it for real. */
  synthetic?: boolean
}

/** Characters of material text a pack may hold (the backend returns 413 above it). */
export const MAX_PACK_CHARS = 150_000

export interface PackInput {
  title: string
  role: string
  company: string
  /** Replaces the old jd / profile / company_notes fields, which older packs still carry. */
  materials: MaterialInput[]
  options: PackOptions
}

export type FormatKind = 'conversation' | 'stations' | 'panel'

export interface CriterionDef {
  key: string
  name: string
  description: string
  anchors: { '1': string; '3': string; '5': string }
  /** provided: from your mark scheme; inferred: written by Claude; default: the app's standard four. */
  source: 'provided' | 'inferred' | 'default'
  scale_note: string
}

export interface BriefCategory {
  key: string
  label: string
  description: string
  structure_hint: string
  scoring_note: string
  target_seconds: [number, number] | null
}

export interface Station {
  key: string
  name: string
  minutes: number
  category: string
  brief: string
  scenario: string | null
}

export interface Assumption {
  id: string
  section: string
  text: string
  question: string
  answer: string
  confirmed: boolean
}

export interface Brief {
  version: number
  field: string
  role: string
  organisation: string
  level: string
  format: {
    kind: FormatKind
    summary: string
    total_minutes: number | null
    opening: boolean
    candidate_questions: boolean
    panel: { name: string; role: string; focus: string }[]
    stations: Station[]
  }
  criteria: CriterionDef[]
  categories: BriefCategory[]
  competencies: string[]
  likely_questions: { question: string; category: string; why: string }[]
  probes: string[]
  facts: string[]
  candidate_summary: string
  candidate_facts: string
  assumptions: Assumption[]
}

export interface BriefState {
  brief: Brief
  /** No brief saved: the standard interview (today's prompts). */
  is_default: boolean
  /** The materials changed since the brief was generated. */
  stale: boolean
  /** The pack has scored sessions: changing criteria or categories starts History fresh. */
  frozen: boolean
  scored_sessions: number
  origin: 'generated' | 'edited' | 'standard'
  updated_at: number | null
}

export interface BriefMeta {
  exists: boolean
  kind: FormatKind
  total_minutes: number | null
  stations: { name: string; minutes: number }[]
  stale: boolean
  to_confirm: number
}

export interface Pack extends Omit<PackInput, 'materials'> {
  id: string
  created_at: number
  jd: string | null
  profile: string | null
  company_notes: string | null
  /** Present on GET /packs/{id} and on create/update responses, not in the pack list. */
  materials?: Material[]
  brief_meta?: BriefMeta
}

export type ExtractedFile = { name: string; chars: number; text: string } | { name: string; error: string }

export interface Expression {
  tag: string
  char_index: number
}

export interface WordTiming {
  word: string
  start_ms: number
  end_ms: number
}

/** Events streamed (NDJSON) by POST /sessions and POST /sessions/{id}/turn. */
export type InterviewEvent =
  | { type: 'session'; session_id: string }
  | { type: 'transcript'; text: string; stt_ms: number | null; turn_idx: number }
  | {
      type: 'sentence'
      index: number
      turn_idx: number
      text: string
      expressions: Expression[]
      audio_wav_base64: string | null
      duration_ms: number
      word_timings: WordTiming[]
      tts_error: string | null
    }
  | {
      type: 'done'
      turn_idx: number | null
      reply_text: string
      expressions: Expression[]
      is_final: boolean
      timings: { first_sentence_ms: number | null; total_ms: number }
    }
  | { type: 'error'; message: string }
  /** A stations brief: the interviewer opened station `number` of `of`. */
  | { type: 'station'; index: number; number: number; of: number; key: string; name: string; minutes: number; scenario: string | null }

export interface TurnTiming {
  turn_idx: number
  t_start_ms: number | null
  t_end_ms: number | null
  t_listen_ms?: number | null
}

export interface Turn {
  idx: number
  speaker: 'interviewer' | 'candidate'
  text: string
  expressions: Expression[]
  t_start_ms: number | null
  t_end_ms: number | null
  /** Set by the backend when it knows whether an answer WAV was saved; the Voice tab otherwise finds out from /voice. */
  has_audio?: boolean
}

export type ReportStatus = 'pending' | 'ready' | 'error' | 'none'

export interface SessionInfo {
  id: string
  pack_id: string
  started_at: number
  ended_at: number | null
  overall_score: number | null
  has_recording: boolean
  pack: Pack | null
  turns: Turn[]
  report_status: ReportStatus | null
  /** The brief snapshot taken at session start (JSON text), null for the standard interview. */
  brief_json?: string | null
}

export interface SessionListItem {
  id: string
  pack_id: string
  pack_title: string
  role: string
  company: string
  started_at: number
  ended_at: number | null
  overall_score: number | null
  report_status: ReportStatus | null
}

export const CATEGORY_LABEL: Record<string, string> = {
  intro: 'Intro',
  motivation: 'Motivation',
  behavioural: 'Behavioural',
  technical: 'Technical',
  case: 'Case',
  roleplay: 'Role-play',
  logistics: 'Logistics',
  other: 'Other',
}

/** A criterion key: the standard four, or a brief's own. */
export type Criterion = string

export interface RubricCriterion {
  key: string
  name: string
}
export interface RubricCategory {
  key: string
  label: string
  target_seconds: [number, number] | null
}

/** The rubric stored on reports and drill results since Phase I; older ones carry none and mean the standard four. */
export interface Scored {
  criteria?: RubricCriterion[]
  criteria_hash?: string
  categories?: RubricCategory[]
}

export const DEFAULT_CRITERIA: RubricCriterion[] = [
  { key: 'relevance', name: 'Relevance' },
  { key: 'structure', name: 'Structure' },
  { key: 'specificity', name: 'Specificity' },
  { key: 'evidence', name: 'Evidence' },
]
/** brief.DEFAULT_CRITERIA_HASH in the backend: what reports without a stored rubric were scored with. */
export const DEFAULT_CRITERIA_HASH = '18e9488f346db144f25fb3fb5e79b9db254b1d34'

/** The criteria a report or drill result was scored with (the standard four when it carries none). */
export function reportCriteria(r: Scored | null | undefined): RubricCriterion[] {
  return r?.criteria?.length ? r.criteria : DEFAULT_CRITERIA
}

/** Comparable criteria: equal hashes, with no stored hash meaning the standard four. */
export function criteriaHash(r: { criteria_hash?: string | null } | null | undefined): string {
  return r?.criteria_hash ?? DEFAULT_CRITERIA_HASH
}

/** A category's label: the known ones, else the report's own label, else the key. */
export function categoryLabel(key: string, r?: Scored | null): string {
  return r?.categories?.find((c) => c.key === key)?.label ?? CATEGORY_LABEL[key] ?? key
}

export interface VoiceStats {
  pitch_range_st: number | null
  loudness_range_db: number | null
  trail_off_pct: number | null
  voiced_s: number
  /** Flat stretches stored with the report (Voice tab); absent on older reports. */
  sections?: VoiceSection[]
}

export type VoiceFlag = 'flat' | 'lively' | 'trailing'

/** The voice part of a delivery object; absent on reports written before voice stats existed. */
export interface VoiceDelivery {
  voice?: VoiceStats | null
  voice_flags?: VoiceFlag[]
  voice_usual?: (Pick<VoiceStats, 'pitch_range_st' | 'loudness_range_db' | 'trail_off_pct'> & { window_range_st?: number | null }) | null
}

/** Advice for one flat stretch (V6). Written in the report request; behaviour words only. */
export interface VoiceAdvice {
  section?: string
  stress: string[]
  say_it: string
  why: string
}

/** A flat stretch of one turn's audio. Times are WAV time. The report's stored copy may also carry `session_start_ms`, `session_end_ms`, `turn_idx`, `words` and `advice`; every extra is optional. */
export interface VoiceSection {
  id: string
  start_ms: number
  end_ms: number
  range_st: number | null
  pitched_s?: number | null
  turn_idx?: number
  session_start_ms?: number | null
  session_end_ms?: number | null
  advice_ok?: boolean
  provisional?: boolean
  words?: string | string[]
  advice?: VoiceAdvice | null
}

export interface TurnVoiceWord {
  w: string
  start_ms: number
  end_ms: number
}

/** GET /sessions/{id}/turns/{idx}/voice (and, with the same shape, the drill attempt's /voice). */
export interface TurnVoice {
  duration_ms: number
  frame_ms: number
  /** Semitones relative to your usual centre (or this turn's median), null where unpitched. */
  pitch_st: (number | null)[]
  center_hz: number | null
  usual: { p10_st: number; p90_st: number } | null
  /** Number of measured answers behind `usual`, when the backend says. */
  baseline_n?: number
  segments: { start_ms: number; end_ms: number }[] | null
  joins: { wav_ms: number; cut_ms: number }[]
  words: TurnVoiceWord[] | null
  words_pending: boolean
  sections: VoiceSection[]
  sections_stored: boolean
  stats: Partial<VoiceStats> & Record<string, unknown>
  reason: null | 'typed' | 'no_audio' | 'too_short'
}

export const VOICE_FLAG_LABEL: Record<VoiceFlag, string> = { flat: 'flat', lively: 'lively', trailing: 'trailing off' }

/** "pitch range 3.1 st (your usual 5.4) · trails off in 45% of phrases (usual 20%)", or '' with no voice stats. */
export function voiceTooltip(d: VoiceDelivery): string {
  const v = d.voice
  if (!v) return ''
  const u = d.voice_usual
  const parts: string[] = []
  if (v.pitch_range_st != null) parts.push(`pitch range ${v.pitch_range_st.toFixed(1)} st` + (u?.pitch_range_st != null ? ` (your usual ${u.pitch_range_st.toFixed(1)})` : ''))
  if (v.trail_off_pct != null) parts.push(`trails off in ${Math.round(v.trail_off_pct)}% of phrases` + (u?.trail_off_pct != null ? ` (usual ${Math.round(u.trail_off_pct)}%)` : ''))
  return parts.join(' · ')
}

export interface FaceMoment {
  kind: 'down' | 'away' | 'still'
  start_ms: number
  end_ms: number
  /** What you were saying (about 15 words); absent for typed answers and older sessions. */
  quote?: string
}

export interface FaceStatsSummary {
  on_screen_pct: number | null
  looked_down_pct: number | null
  expressiveness: number | null
  face_found_pct: number | null
  frames: number
  t_start_ms: number
  t_end_ms: number
  moments?: FaceMoment[]
}

export type FaceFlag = 'looking_down' | 'low_eye_contact' | 'still'

/** The face part of a delivery object; absent on reports written before face stats existed, or with no camera. */
export interface FaceDelivery {
  face?: FaceStatsSummary | null
  face_flags?: FaceFlag[]
  face_usual?: { expressiveness: number | null } | null
}

export const FACE_FLAG_LABEL: Record<FaceFlag, string> = {
  looking_down: 'mostly looking down',
  low_eye_contact: 'low eye contact',
  still: 'still face',
}
export const FACE_MOMENT_LABEL: Record<FaceMoment['kind'], string> = { down: 'Looked down', away: 'Looked away', still: 'Still face' }

/** "looked down 35% of the answer · expressiveness 2.0 (your usual 5.0)", or '' with no face stats. */
export function faceTooltip(d: FaceDelivery): string {
  const f = d.face
  if (!f) return ''
  const parts: string[] = []
  if (f.on_screen_pct != null) parts.push(`on screen ${Math.round(f.on_screen_pct)}% of the answer`)
  if (f.looked_down_pct != null) parts.push(`looked down ${Math.round(f.looked_down_pct)}%`)
  if (f.expressiveness != null) {
    const u = d.face_usual?.expressiveness
    parts.push(`expressiveness ${f.expressiveness.toFixed(1)}` + (u != null ? ` (your usual ${u.toFixed(1)})` : ''))
  }
  return parts.join(' · ')
}

export interface AnswerDelivery extends VoiceDelivery, FaceDelivery {
  seconds: number
  first_answer_seconds: number
  wpm: number | null
  fillers: number
  hedges: number
  i_count: number
  we_count: number
  numbers: number
  /** Unexplained jargon and acronyms (count of occurrences); missing on reports made before it was measured. */
  jargon?: number
  /** Up to 5 distinct unexplained terms, first appearance first. */
  jargon_terms?: string[]
  pauses_over_1s: number | null
  target: [number, number] | null
  flag: 'short' | 'long' | null
}

export interface AnswerFeedback {
  question_turn: number | null
  question: string
  category: string
  competency: string
  answer_summary: string
  scores: Record<Criterion, number>
  average: number
  better_answer: string
  tips: string[]
  delivery?: AnswerDelivery
  /** The station key, in a stations interview. */
  station?: string
  /** Unscored per-question feedback inside a station entry. */
  parts?: AnswerPart[]
  /** An answer to one of your own questions: scored, but left out of the overall score. */
  custom?: boolean
  /** 1-based index into the pack's `my_questions`, with `custom`. */
  mine?: number
}

/** One question inside a station (stations reports only; no scores). */
export interface AnswerPart {
  question_turn: number | null
  question: string
  answer_summary: string
  tips: string[]
  better_answer: string
}

export interface Report extends Scored {
  overall_score: number
  summary: string
  answers: AnswerFeedback[]
  filler_words: { count: number; examples: string[]; by_word: Record<string, number> }
  avg_answer_seconds: number | null
  top_fixes: string[]
  previous_fixes?: { fix: string; status: 'improved' | 'partly' | 'not_yet' | 'not_tested'; evidence: string }[]
}

export interface ReportResponse {
  status: ReportStatus
  report: Report | null
  report_md: string | null
  error: string | null
}

export interface HistorySession {
  id: string
  pack_id: string
  started_at: number
  ended_at: number | null
  overall_score: number | null
  has_recording: number | boolean
  report_status: ReportStatus | null
  /** Average per criterion key; null for a criterion no answer was scored on. */
  criteria: Record<Criterion, number | null> | null
  criteria_hash: string | null
  criteria_names: Record<Criterion, string> | null
  /** Labels of the categories the report was scored with. */
  category_labels: Record<string, string>
  filler_count: number | null
  avg_answer_seconds: number | null
  answers: number | null
  partial: boolean
  by_category: Record<string, { average: number; answers: number }>
  /** Medians per session; `wpm` is missing on responses from before it was added. */
  delivery_trend: { wpm?: number | null; pitch_range_st: number | null; trail_off_pct: number | null; on_screen_pct: number | null } | null
}

export interface PackHistory {
  pack: Pack
  sessions: HistorySession[]
  last_used: number
}

export interface PrepStory {
  title: string
  competencies: string[]
  situation: string
  task: string
  action: string
  result: string
  numbers: string[]
}

export interface PrepSheet {
  likely_questions: { question: string; category: string; why: string }[]
  gaps: { requirement: string; cv_evidence: string | null; how_to_address: string }[]
  stories: PrepStory[]
  questions_to_ask: string[]
}

export interface PrepResponse {
  prep: PrepSheet | null
  created_at?: number
  /** True when the materials (or, with a brief, the brief) changed since the sheet was written. */
  stale?: boolean
  /** Category labels of the pack's brief. */
  labels: Record<string, string>
}

export type DrillSource = 'mine' | 'starter' | 'brief' | 'plain' | 'report' | 'prep' | 'custom'

/** The pack's stored "Explain it simply" questions (null before the first generation). */
export interface PlainState {
  created_at: number
  count: number
  /** True when the pack's materials changed since the questions were written. */
  stale: boolean
}

export interface DrillQuestionsResponse {
  questions: DrillQuestion[]
  labels: Record<string, string>
  plain: PlainState | null
}

export interface DrillQuestion {
  key: string
  question: string
  category: string | null
  source: DrillSource
  /** Set on your own questions (source `mine`). */
  mode?: MyQuestionMode
  /** An "Explain it simply" question: scored with the usual criteria, tips on plain language. */
  plain_language?: boolean
  attempts: number
  latest: number | null
  best: number | null
}

export interface DrillResult extends Omit<Scored, 'categories'> {
  scores: Record<Criterion, number>
  average: number
  tips: string[]
  improved: string[]
  better_answer: string
  /** Set on an "Explain it simply" attempt. */
  plain_language?: boolean
  delivery?: (Record<string, unknown> & { seconds?: number | null; jargon?: number; jargon_terms?: string[] }) & VoiceDelivery & FaceDelivery
}

export interface DrillAttempt {
  id: string
  pack_id: string
  question_key: string
  question: string
  category: string | null
  answer_text: string
  seconds: number | null
  has_audio: boolean
  result: DrillResult | null
  created_at: number
}

// ------------------------------------------------------- quick practice --- //

/** practice.build_stats: delivery stats for one quick practice answer (no scores). */
export interface PracticeStats extends VoiceDelivery, FaceDelivery {
  words: number
  fillers: number
  hedges: number
  /** null until the backend counts jargon. */
  jargon?: number | null
  jargon_terms?: string[]
  seconds: number | null
  target_seconds: number
  target: [number, number]
  flag: 'short' | 'long' | null
  wpm: number | null
  fillers_per_min: number | null
  hedges_per_min: number | null
  jargon_per_min?: number | null
  pauses_over_1s: number | null
}

export interface PracticeAttempt {
  id: string
  topic: string
  transcript: string
  seconds: number | null
  has_audio: boolean
  stats: PracticeStats | null
  /** 2-3 tips, only once asked for (one Claude request). */
  tips: string[] | null
  created_at: number
}

export type PracticeTrendKey = 'wpm' | 'fillers_per_min' | 'jargon_per_min'

export interface PracticeTrend {
  ready: boolean
  min: number
  count: number
  points: ({ id: string; created_at: number } & Record<PracticeTrendKey, number | null>)[]
  change: Record<PracticeTrendKey, { first: number | null; latest: number | null; delta: number | null }>
}

export interface PracticeTopics {
  topics: string[]
  target_seconds: number
  max_seconds: number
  min_trend: number
}

export interface TtsSentence {
  text: string
  audio_wav_base64: string | null
  word_timings: WordTiming[]
  expressions: Expression[]
}

export interface ModelState {
  model: string
  status: 'not loaded' | 'loading' | 'loaded' | 'unavailable'
  error: string | null
}

export interface Health {
  ok: boolean
  problems: string[]
  whisper: ModelState
  kokoro: ModelState
  voice_ready: boolean
}

async function errorFrom(res: Response): Promise<Error> {
  const body = await res.json().catch(() => null)
  const detail = body?.detail ?? body?.problems?.join(' ') ?? res.statusText
  const err = new Error(typeof detail === 'string' ? detail : JSON.stringify(detail))
  ;(err as Error & { status?: number }).status = res.status
  return err
}

/** POST and yield each line of the NDJSON response as it arrives. */
async function* streamEvents<T = InterviewEvent>(path: string, init: RequestInit): AsyncGenerator<T> {
  const res = await fetch(`/api${path}`, { method: 'POST', ...init })
  if (!res.ok || !res.body) throw await errorFrom(res)
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader()
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (value) buf += value
    let nl: number
    while ((nl = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, nl).trim()
      buf = buf.slice(nl + 1)
      if (line) yield JSON.parse(line) as T
    }
    if (done) break
  }
  if (buf.trim()) yield JSON.parse(buf) as T
}

// ------------------------------------------------------------ assistant --- //

export interface AssistantChange {
  id: string
  pack_id: string
  kind: 'pack' | 'brief'
  summary: string
  status: 'proposed' | 'applied' | 'discarded' | 'undone'
  created_at: number
  updated_at: number
  diff: { field: string; before: string; after: string }[]
}

export interface AssistantMessage {
  role: 'user' | 'assistant'
  text: string
}

export type AssistantEvent =
  | { type: 'text'; text: string }
  | { type: 'change'; change: AssistantChange }
  | { type: 'navigate'; hash: string }
  | { type: 'error'; message: string }
  | { type: 'done' }

/** One chat message to the in-app assistant; yields its reply as it streams. */
export function assistantChat(messages: AssistantMessage[], page: string, autoApply: boolean) {
  return streamEvents<AssistantEvent>('/assistant', {
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ messages, page, auto_apply: autoApply }),
  })
}

export function assistantChangeAction(id: string, action: 'apply' | 'discard' | 'undo') {
  return request<AssistantChange>(`/assistant/changes/${id}/${action}`, { method: 'POST' })
}

export function assistantChanges(packId?: string) {
  return request<AssistantChange[]>(`/assistant/changes${packId ? `?pack_id=${encodeURIComponent(packId)}` : ''}`)
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`/api${path}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...(init?.headers ?? {}) },
  })
  if (!res.ok) throw await errorFrom(res)
  return (await res.json()) as T
}

export const api = {
  health: async (): Promise<Health> => {
    const res = await fetch('/api/health')
    if (!res.ok && res.status !== 503) throw new Error('Backend not reachable on :8000')
    return res.json()
  },
  /** Text of each uploaded .pdf / .txt / .md file; a file that fails gets its own error. */
  extractText: async (files: File[]) => {
    const form = new FormData()
    for (const f of files) form.append('files', f)
    const res = await fetch('/api/extract-text', { method: 'POST', body: form })
    if (!res.ok) throw await errorFrom(res)
    return (await res.json()) as ExtractedFile[]
  },
  research: (company: string, role: string, jd: string) =>
    request<{ notes: string; sources: string[] }>('/research', {
      method: 'POST',
      body: JSON.stringify({ company, role, jd }),
    }),
  listPacks: () => request<Pack[]>('/packs'),
  getPack: (id: string) => request<Pack>(`/packs/${id}`),
  updatePack: (id: string, pack: PackInput) =>
    request<Pack>(`/packs/${id}`, { method: 'PUT', body: JSON.stringify(pack) }),
  deletePack: (id: string) => request<{ deleted: string }>(`/packs/${id}`, { method: 'DELETE' }),
  history: () => request<PackHistory[]>('/history'),
  packHistory: (id: string) => request<HistorySession[]>(`/packs/${id}/history`),
  deleteSession: (id: string) => request<{ deleted: string }>(`/sessions/${id}`, { method: 'DELETE' }),
  createPack: (pack: PackInput) =>
    request<Pack>('/packs', { method: 'POST', body: JSON.stringify(pack) }),
  voices: () => request<{ default: string; voices: string[] }>('/voices'),
  startSession: (packId: string) =>
    streamEvents('/sessions', {
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pack_id: packId }),
    }),
  sendText: (sessionId: string, text: string, face?: FaceStats | null) =>
    streamEvents(`/sessions/${sessionId}/turn`, {
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(face ? { text, face } : { text }),
    }),
  sendAudio: (sessionId: string, wav: Blob, face?: FaceStats | null, segments?: SpeechSegment[]) => {
    const form = new FormData()
    form.append('audio', wav, 'answer.wav')
    if (face) form.append('face', JSON.stringify(face))
    if (segments?.length) form.append('segments', JSON.stringify(segments))
    return streamEvents(`/sessions/${sessionId}/turn`, { body: form })
  },
  /** Ask the interviewer to ask this as the next main question (next turn only; never stored). 404 not live, 409 ended. */
  queueQuestion: (sessionId: string, text: string) =>
    request<{ queued: true }>(`/sessions/${sessionId}/queue`, { method: 'POST', body: JSON.stringify({ text }) }),
  endSession: (sessionId: string, timeline: TurnTiming[] = [], score = true) =>
    request<{ ended: boolean }>(`/sessions/${sessionId}/end`, {
      method: 'POST',
      body: JSON.stringify({ timeline, score }),
    }),
  uploadRecording: async (sessionId: string, blob: Blob) => {
    const form = new FormData()
    form.append('recording', blob, 'recording.webm')
    const res = await fetch(`/api/sessions/${sessionId}/recording`, { method: 'POST', body: form })
    if (!res.ok) throw await errorFrom(res)
    return (await res.json()) as { bytes: number }
  },
  listSessions: (limit = 10) => request<SessionListItem[]>(`/sessions?limit=${limit}`),
  getSession: (sessionId: string) => request<SessionInfo>(`/sessions/${sessionId}`),
  getReport: (sessionId: string) => request<ReportResponse>(`/sessions/${sessionId}/report`),
  regenerateReport: (sessionId: string) =>
    request<{ status: ReportStatus }>(`/sessions/${sessionId}/report`, { method: 'POST' }),
  getBrief: (packId: string) => request<BriefState>(`/packs/${packId}/brief`),
  /** One Claude request. */
  generateBrief: (packId: string, replaceCriteria = false) =>
    request<BriefState>(`/packs/${packId}/brief`, { method: 'POST', body: JSON.stringify({ replace_criteria: replaceCriteria }) }),
  /** Free. 409 when it changes a frozen pack's criteria or categories without `freshStart`. */
  saveBrief: (packId: string, brief: Brief, opts: { freshStart?: boolean; acceptMaterials?: boolean } = {}) =>
    request<BriefState>(`/packs/${packId}/brief`, {
      method: 'PUT',
      body: JSON.stringify({ brief, fresh_start: !!opts.freshStart, accept_materials: !!opts.acceptMaterials }),
    }),
  resetBrief: (packId: string) => request<BriefState>(`/packs/${packId}/brief`, { method: 'DELETE' }),
  getPrep: (packId: string) => request<PrepResponse>(`/packs/${packId}/prep`),
  /** One Claude request. */
  writePrep: (packId: string) => request<PrepResponse>(`/packs/${packId}/prep`, { method: 'POST' }),
  drillQuestions: (packId: string) => request<DrillQuestionsResponse>(`/packs/${packId}/drill`),
  /** One Claude request: write (or rewrite) the pack's "Explain it simply" questions. Returns the drill list. */
  writePlainQuestions: (packId: string) => request<DrillQuestionsResponse>(`/packs/${packId}/drill/plain`, { method: 'POST' }),
  drillAttempts: (packId: string, key: string) =>
    request<{ attempts: DrillAttempt[] }>(`/packs/${packId}/drill/attempts?key=${encodeURIComponent(key)}`),
  /** One Claude request. Typed answer (`text`) or a spoken one (`wav` plus its length in seconds). */
  drillAttempt: async (
    packId: string,
    a: { question: string; category: string | null; text?: string; wav?: Blob; seconds?: number; face?: FaceStats | null; segments?: SpeechSegment[]; plainLanguage?: boolean },
  ) => {
    const path = `/packs/${packId}/drill/attempts`
    if (a.wav) {
      const form = new FormData()
      form.append('audio', a.wav, 'answer.wav')
      form.append('question', a.question)
      form.append('category', a.category ?? '')
      if (a.seconds) form.append('seconds', String(a.seconds))
      if (a.face) form.append('face', JSON.stringify(a.face))
      if (a.segments?.length) form.append('segments', JSON.stringify(a.segments))
      if (a.plainLanguage) form.append('plain_language', '1')
      const res = await fetch(`/api${path}`, { method: 'POST', body: form })
      if (!res.ok) throw await errorFrom(res)
      return (await res.json()) as { attempt: DrillAttempt; previous: DrillAttempt | null }
    }
    return request<{ attempt: DrillAttempt; previous: DrillAttempt | null }>(path, {
      method: 'POST',
      body: JSON.stringify({ question: a.question, category: a.category ?? '', text: a.text, seconds: a.seconds, plain_language: !!a.plainLanguage }),
    })
  },
  practiceTopics: () => request<PracticeTopics>('/practice/topics'),
  practiceAttempts: () => request<{ attempts: PracticeAttempt[]; trend: PracticeTrend }>('/practice/attempts'),
  /** Transcribes the answer and returns its stats. No Claude request. */
  practiceAttempt: async (a: { topic: string; wav: Blob; seconds: number; face?: FaceStats | null; segments?: SpeechSegment[] }) => {
    const form = new FormData()
    form.append('audio', a.wav, 'answer.wav')
    form.append('topic', a.topic)
    form.append('seconds', String(a.seconds))
    if (a.face) form.append('face', JSON.stringify(a.face))
    if (a.segments?.length) form.append('segments', JSON.stringify(a.segments))
    const res = await fetch('/api/practice/attempts', { method: 'POST', body: form })
    if (!res.ok) throw await errorFrom(res)
    return (await res.json()) as { attempt: PracticeAttempt; trend: PracticeTrend }
  },
  /** One Claude request the first time; the stored tips after that. */
  practiceTips: (id: string) => request<PracticeAttempt>(`/practice/attempts/${id}/tips`, { method: 'POST' }),
  deletePractice: (id: string) => request<{ deleted: string }>(`/practice/attempts/${id}`, { method: 'DELETE' }),
  practiceAudioUrl: (id: string) => `/api/practice/attempts/${id}/audio`,
  tts: (text: string, voice?: string) =>
    request<{ sentences: TtsSentence[] }>('/tts', { method: 'POST', body: JSON.stringify({ text, voice }) }),
  recordingUrl: (sessionId: string, download = false) =>
    `/api/sessions/${sessionId}/recording${download ? '?download=1' : ''}`,
  reportMdUrl: (sessionId: string) => `/api/sessions/${sessionId}/report.md`,
  /** The saved WAV of one candidate turn (byte ranges supported). */
  turnAudioUrl: (sessionId: string, idx: number) => `/api/sessions/${sessionId}/turns/${idx}/audio`,
  turnVoiceUrl: (sessionId: string, idx: number) => `/api/sessions/${sessionId}/turns/${idx}/voice`,
  getTurnVoice: (sessionId: string, idx: number) => request<TurnVoice>(`/sessions/${sessionId}/turns/${idx}/voice`),
  /** Drill attempt audio and voice (V12). The routes may not exist yet; callers treat a failure as "no graph". */
  drillAudioUrl: (packId: string, attemptId: string) => `/api/packs/${packId}/drill/attempts/${attemptId}/audio`,
  drillVoiceUrl: (packId: string, attemptId: string) => `/api/packs/${packId}/drill/attempts/${attemptId}/voice`,
  getDrillVoice: (packId: string, attemptId: string) => request<TurnVoice>(`/packs/${packId}/drill/attempts/${attemptId}/voice`),
}
