import { useEffect, useRef, useState } from 'react'
import { api, FACE_FLAG_LABEL, VOICE_FLAG_LABEL, faceTooltip, voiceTooltip, type PracticeAttempt, type PracticeTopics, type PracticeTrend, type PracticeTrendKey } from '../api'
import { TurnListener, type SpeechSegment } from '../audio/vad'
import { encodeWav } from '../audio/wav'
import { FaceTracker, faceModelAvailable, getFaceTracking } from '../face/FaceTracker'
import { Chevron } from '../components/Dropdown'

const mmss = (s: number) => `${Math.floor(Math.round(s) / 60)}:${String(Math.round(s) % 60).padStart(2, '0')}`
const num = (n: number | null | undefined, digits = 1) => (n == null ? '–' : n.toFixed(digits))
const when = (ms: number) => new Date(ms).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })

const TREND_LABEL: Record<PracticeTrendKey, string> = {
  wpm: 'Words per minute',
  fillers_per_min: 'Fillers per minute',
  jargon_per_min: 'Jargon per minute',
}

function pickTopic(topics: string[], not?: string): string {
  const pool = topics.length > 1 ? topics.filter((t) => t !== not) : topics
  return pool[Math.floor(Math.random() * pool.length)] ?? ''
}

/** #/practice: a 2-minute answer on any topic, no pack. Stats are local; tips are one Claude request, only when asked. */
export default function Practice() {
  const [meta, setMeta] = useState<PracticeTopics | null>(null)
  const [topic, setTopic] = useState('')
  const [own, setOwn] = useState('')
  const [attempts, setAttempts] = useState<PracticeAttempt[]>([])
  const [trend, setTrend] = useState<PracticeTrend | null>(null)
  const [shown, setShown] = useState<PracticeAttempt | null>(null)
  const [phase, setPhase] = useState<'idle' | 'recording' | 'saving'>('idle')
  const [elapsed, setElapsed] = useState(0) // seconds since Start
  const [voiceReady, setVoiceReady] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [tipsBusy, setTipsBusy] = useState(false)
  const [camStream, setCamStream] = useState<MediaStream | null>(null)
  const selfView = useRef<HTMLVideoElement>(null)
  const faceRef = useRef<FaceTracker | null>(null)
  const listenerRef = useRef<TurnListener | null>(null)
  const originRef = useRef(performance.now()) // face and speech times count from the start of the answer
  const clockNow = () => performance.now() - originRef.current
  const topicRef = useRef('')
  const phaseRef = useRef(phase)
  phaseRef.current = phase

  const maxSeconds = meta?.max_seconds ?? 240
  const target = meta?.target_seconds ?? 120
  const chosen = own.trim() || topic

  const reload = async () => {
    const r = await api.practiceAttempts()
    setAttempts(r.attempts)
    setTrend(r.trend)
    return r
  }

  useEffect(() => {
    void (async () => {
      try {
        const m = await api.practiceTopics()
        setMeta(m)
        setTopic(pickTopic(m.topics))
        await reload()
      } catch (e) {
        setError((e as Error).message)
      }
    })()
  }, [])

  // Whisper loads in the background after the backend starts; keep asking until it's ready.
  useEffect(() => {
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const check = () =>
      void api
        .health()
        .then((h) => {
          if (cancelled) return
          setVoiceReady(h.voice_ready)
          if (!h.voice_ready) timer = setTimeout(check, 3000)
        })
        .catch(() => {
          if (!cancelled) timer = setTimeout(check, 3000)
        })
    check()
    return () => {
      cancelled = true
      clearTimeout(timer)
      void listenerRef.current?.destroy()
      listenerRef.current = null
    }
  }, [])

  // Same rule as Drill: the camera opens only when the Setup toggle is on and the model exists, and is released on leaving.
  useEffect(() => {
    let cancelled = false
    let stream: MediaStream | null = null
    void (async () => {
      if (!getFaceTracking() || !(await faceModelAvailable())) return
      try {
        stream = await navigator.mediaDevices.getUserMedia({ video: { width: 640, height: 480 }, audio: false })
      } catch (e) {
        if (!cancelled) setNotice(`Camera not available (${(e as Error).name === 'NotAllowedError' ? 'permission denied' : (e as Error).message}). Practising without face stats.`)
        return
      }
      if (cancelled) {
        stream.getTracks().forEach((t) => t.stop())
        return
      }
      const tracker = await FaceTracker.create(stream, clockNow)
      if (cancelled || !tracker) {
        tracker?.stop()
        stream.getTracks().forEach((t) => t.stop())
        if (!cancelled) setNotice('Face tracking could not start. Practising without face stats.')
        return
      }
      faceRef.current = tracker
      setCamStream(stream)
    })()
    return () => {
      cancelled = true
      faceRef.current?.stop()
      faceRef.current = null
      stream?.getTracks().forEach((t) => t.stop())
    }
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (selfView.current) selfView.current.srcObject = camStream
  }, [camStream])

  const stop = () => {
    if (phaseRef.current !== 'recording') return
    setPhase('saving')
    void listenerRef.current?.finish()
  }

  // The timer counts up while recording and stops the answer at the hard cap.
  useEffect(() => {
    if (phase !== 'recording') return
    const id = setInterval(() => {
      const s = clockNow() / 1000
      setElapsed(s)
      if (s >= maxSeconds) stop()
    }, 250)
    return () => clearInterval(id)
  }, [phase, maxSeconds]) // eslint-disable-line react-hooks/exhaustive-deps

  const submit = async (audio: Float32Array, segments: SpeechSegment[]) => {
    const seconds = Math.min(clockNow() / 1000, maxSeconds)
    setElapsed(seconds)
    const face = faceRef.current?.endSegment() ?? null
    try {
      const r = await api.practiceAttempt({ topic: topicRef.current, wav: encodeWav(audio), seconds, face, segments })
      setShown(r.attempt)
      await reload()
    } catch (e) {
      setError((e as Error).message)
    }
    setPhase('idle')
  }

  const start = async () => {
    setError(null)
    setNotice(null)
    setShown(null)
    try {
      if (!listenerRef.current) {
        const l = new TurnListener(
          {
            onTurn: (audio, _bySilence, segments) => void submit(audio, segments),
            onEmpty: () => {
              faceRef.current?.endSegment()
              setNotice("I didn't hear anything. Try again.")
              setPhase('idle')
            },
          },
          0, // stop only by button (or the hard cap): pauses are part of talking
          clockNow,
        )
        await l.init()
        listenerRef.current = l
      }
      topicRef.current = chosen
      originRef.current = performance.now()
      setElapsed(0)
      faceRef.current?.endSegment()
      faceRef.current?.startSegment('answer')
      setPhase('recording')
      await listenerRef.current.listen()
    } catch (e) {
      faceRef.current?.endSegment()
      setPhase('idle')
      setError(`Could not start the microphone: ${(e as Error).message}`)
    }
  }

  const askTips = async (a: PracticeAttempt) => {
    setTipsBusy(true)
    setError(null)
    try {
      const updated = await api.practiceTips(a.id)
      setShown(updated)
      setAttempts((xs) => xs.map((x) => (x.id === updated.id ? updated : x)))
    } catch (e) {
      setError((e as Error).message)
    }
    setTipsBusy(false)
  }

  const remove = async (a: PracticeAttempt) => {
    if (!window.confirm(`Delete the practice from ${when(a.created_at)} with its audio? This can't be undone.`)) return
    setError(null)
    try {
      await api.deletePractice(a.id)
      if (shown?.id === a.id) setShown(null)
      await reload()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const recording = phase === 'recording'
  const pct = Math.min(100, (elapsed / target) * 100)

  return (
    <div className="practice">
      <div className="page-head">
        <div>
          <p className="eyebrow">Quick practice</p>
          <h1 className="page-title">Talk for two minutes</h1>
          <p className="muted lede">
            A daily speaking habit, no pack needed. Pick a topic, talk for about 2:00 and see your pace, fillers and jargon. Stats are counted on this
            computer; tips use one Claude request, only if you ask.
          </p>
        </div>
      </div>
      {error && <div className="banner error">{error}</div>}

      <div className="home-grid">
        <section className="card practice-main">
          <span className="eyebrow">Topic</span>
          <h2 className="practice-topic">{chosen || 'Type a topic below'}</h2>
          <div className="actions">
            <button type="button" className="small" disabled={recording || phase === 'saving' || !meta || !!own.trim()} onClick={() => setTopic((t) => pickTopic(meta?.topics ?? [], t))}>
              New topic
            </button>
            <input
              className="practice-own"
              value={own}
              onChange={(e) => setOwn(e.target.value)}
              placeholder="Or type your own topic"
              aria-label="Your own topic"
              maxLength={300}
              disabled={recording || phase === 'saving'}
            />
          </div>

          {camStream && (
            <figure className="drill-self">
              <video ref={selfView} className="self-view-inline" autoPlay muted playsInline />
              <figcaption className="muted small">Camera on for eye contact stats; nothing is recorded. Turn it off in Setup.</figcaption>
            </figure>
          )}

          <div className="practice-timer" aria-live="off">
            <span className={`practice-clock ${elapsed > target ? 'over' : ''}`}>{mmss(elapsed)}</span>
            <span className="muted"> / {mmss(target)}</span>
            {recording && <span className="status hot practice-rec"><span className="dot" /> Recording</span>}
          </div>
          <div className="practice-bar" role="progressbar" aria-label="Time against the 2:00 target" aria-valuemin={0} aria-valuemax={target} aria-valuenow={Math.round(elapsed)}>
            <span style={{ width: `${pct}%` }} />
          </div>
          <p className="muted small">Recording stops by itself at {mmss(maxSeconds)}.</p>

          <div className="actions">
            {recording ? (
              <button className="primary" onClick={stop}>
                Stop
              </button>
            ) : (
              <button className="primary" onClick={() => void start()} disabled={!voiceReady || phase !== 'idle' || !chosen}>
                {phase === 'saving' ? 'Working out your stats…' : 'Start talking'}
              </button>
            )}
          </div>
          {!voiceReady && <p className="muted small">Recording appears once speech recognition has loaded…</p>}
          {notice && <div className="banner">{notice}</div>}

          {shown && <AttemptResult a={shown} busy={tipsBusy} onTips={() => void askTips(shown)} />}
        </section>

        <aside className="practice-side">
          <section className="card">
            <h2 className="side-title">Trend</h2>
            <TrendView trend={trend} />
          </section>
        </aside>
      </div>

      {attempts.length > 0 && (
        <section className="card spaced">
          <h2 className="side-title">
            Past practice <span className="count">{attempts.length}</span>
          </h2>
          <div className="table-scroll">
            <table className="sessions">
              <thead>
                <tr>
                  <th>When</th>
                  <th>Topic</th>
                  <th className="num">Length</th>
                  <th className="num">wpm</th>
                  <th className="num">Fillers/min</th>
                  <th className="num">Jargon/min</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {[...attempts].reverse().map((a) => (
                  <tr key={a.id} className={shown?.id === a.id ? 'on' : ''}>
                    <td>{when(a.created_at)}</td>
                    <td className="practice-topic-cell" title={a.topic}>
                      {a.topic || '–'}
                    </td>
                    <td className="num">{a.stats?.seconds != null ? mmss(a.stats.seconds) : '–'}</td>
                    <td className="num">{a.stats?.wpm ?? '–'}</td>
                    <td className="num">{num(a.stats?.fillers_per_min)}</td>
                    <td className="num">{num(a.stats?.jargon_per_min)}</td>
                    <td className="num">
                      <button type="button" className="small ghost" onClick={() => setShown(a)}>
                        Show
                      </button>
                      <button type="button" className="small ghost" aria-label={`Delete the practice from ${when(a.created_at)}`} onClick={() => void remove(a)}>
                        Delete
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </div>
  )
}

/** One attempt's stats, transcript, audio and (on request) tips. Numbers and behaviour only, no score. */
function AttemptResult({ a, busy, onTips }: { a: PracticeAttempt; busy: boolean; onTips: () => void }) {
  const s = a.stats
  return (
    <div className="practice-result">
      <h3>
        Your stats <span className="muted small">{when(a.created_at)}</span>
      </h3>
      {s ? (
        <div className="stats">
          <div className="stat">
            <div className={`n ${s.flag ? 'out-of-target' : ''}`}>{s.seconds != null ? mmss(s.seconds) : '–'}</div>
            <div className="muted small">
              length (aim {mmss(s.target[0])}-{mmss(s.target[1])}){s.flag === 'short' ? ', on the short side' : s.flag === 'long' ? ', on the long side' : ''}
            </div>
          </div>
          <div className="stat">
            <div className="n">{s.wpm ?? '–'}</div>
            <div className="muted small">words per minute ({s.words} words)</div>
          </div>
          <div className="stat">
            <div className="n">{s.fillers}</div>
            <div className="muted small">fillers, {num(s.fillers_per_min)} per minute</div>
          </div>
          <div className="stat">
            <div className="n">{s.hedges}</div>
            <div className="muted small">hedges, {num(s.hedges_per_min)} per minute</div>
          </div>
          {s.jargon != null && (
            <div className="stat" title={s.jargon_terms?.length ? s.jargon_terms.join(', ') : undefined}>
              <div className="n">{s.jargon}</div>
              <div className="muted small">
                jargon, {num(s.jargon_per_min)} per minute
                {s.jargon_terms?.length ? `: ${s.jargon_terms.join(', ')}` : ''}
              </div>
            </div>
          )}
        </div>
      ) : (
        <p className="muted small">No stats for this attempt.</p>
      )}
      {s?.voice && (
        <p className="small" title={voiceTooltip(s) || undefined}>
          Voice: pitch range {num(s.voice.pitch_range_st)} st
          {s.voice_usual?.pitch_range_st != null && ` (your usual ${num(s.voice_usual.pitch_range_st)})`}
          {(s.voice_flags?.length ?? 0) > 0 && ' · '}
          {s.voice_flags?.map((f, i) => (
            <span key={f}>
              {i > 0 && ', '}
              <span className="out-of-target">{VOICE_FLAG_LABEL[f]}</span>
            </span>
          ))}
        </p>
      )}
      {s?.face && (
        <p className="small" title={faceTooltip(s) || undefined}>
          {s.face.on_screen_pct != null ? `Eye contact ${Math.round(s.face.on_screen_pct)}%` : 'Face not found often enough to measure'}
          {(s.face_flags?.length ?? 0) > 0 && ': '}
          {s.face_flags?.map((f, i) => (
            <span key={f}>
              {i > 0 && ', '}
              <span className="out-of-target">{FACE_FLAG_LABEL[f]}</span>
            </span>
          ))}
        </p>
      )}
      {a.has_audio && <audio className="practice-audio" controls preload="none" src={api.practiceAudioUrl(a.id)} />}
      <details className="disclosure plain">
        <summary>
          <h3>Transcript</h3>
          <Chevron />
        </summary>
        <p className="practice-transcript">{a.transcript}</p>
      </details>
      {a.tips ? (
        <>
          <strong>Tips on clarity and structure</strong>
          <ul className="small">
            {a.tips.map((t, i) => (
              <li key={i}>{t}</li>
            ))}
          </ul>
        </>
      ) : (
        <div className="actions">
          <button type="button" onClick={onTips} disabled={busy}>
            {busy ? 'Writing tips…' : 'Get 2-3 tips'}
          </button>
          <span className="muted small">Uses one Claude request; the tips are kept with this attempt.</span>
        </div>
      )}
    </div>
  )
}

function TrendView({ trend }: { trend: PracticeTrend | null }) {
  if (!trend) return <p className="muted small">Loading…</p>
  if (!trend.ready) {
    const left = trend.min - trend.count
    return (
      <p className="muted small empty">
        The trend shows after {trend.min} practices. {left} more to go.
      </p>
    )
  }
  const keys = (Object.keys(TREND_LABEL) as PracticeTrendKey[]).filter((k) => trend.points.some((p) => p[k] != null))
  return (
    <div className="practice-trend">
      {keys.map((k) => (
        <Spark key={k} label={TREND_LABEL[k]} values={trend.points.map((p) => p[k])} change={trend.change[k]} digits={k === 'wpm' ? 0 : 1} />
      ))}
      <p className="muted small">Change compares the mean of your first three practices with your latest three.</p>
    </div>
  )
}

/** A tiny line chart of one number over attempts; gaps where a value is missing. */
function Spark({ label, values, change, digits }: { label: string; values: (number | null)[]; change: PracticeTrend['change'][PracticeTrendKey]; digits: number }) {
  const W = 300
  const H = 56
  const pad = 6
  const present = values.filter((v): v is number => v != null)
  const lo = Math.min(...present)
  const hi = Math.max(...present)
  const span = hi - lo || 1
  const x = (i: number) => pad + (values.length > 1 ? (i * (W - 2 * pad)) / (values.length - 1) : (W - 2 * pad) / 2)
  const y = (v: number) => H - pad - ((v - lo) / span) * (H - 2 * pad)
  let d = ''
  let pen = false
  values.forEach((v, i) => {
    if (v == null) {
      pen = false
      return
    }
    d += `${pen ? 'L' : 'M'}${x(i).toFixed(1)},${y(v).toFixed(1)} `
    pen = true
  })
  const latest = present[present.length - 1]
  const delta = change.delta
  return (
    <figure className="chart practice-spark">
      <figcaption className="small">
        <span>{label}</span>
        <span className="muted">
          latest {latest.toFixed(digits)}
          {delta != null && ` · ${delta > 0 ? '+' : ''}${delta.toFixed(digits)} since your first three`}
        </span>
      </figcaption>
      <svg viewBox={`0 0 ${W} ${H}`} width="100%" role="img" aria-label={`${label}: ${present.map((v) => v.toFixed(digits)).join(', ')}`}>
        <line className="grid" x1={pad} x2={W - pad} y1={H - pad} y2={H - pad} />
        <path className="series" d={d.trim()} />
        {values.map((v, i) =>
          v == null ? null : (
            <circle key={i} className="dot" cx={x(i)} cy={y(v)} r={3}>
              <title>{v.toFixed(digits)}</title>
            </circle>
          ),
        )}
      </svg>
    </figure>
  )
}
