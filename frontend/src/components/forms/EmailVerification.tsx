import { useCallback, useEffect, useRef, useState } from 'react'
import { AlertCircle, CheckCircle2, MailCheck } from 'lucide-react'
import { Button } from '@/components/ui/Button'
import { ApiError, requestEmailCode, verifyEmailCode } from '@/lib/api'
import { enquirySchema } from '@/lib/validation'

/*
 * E-mail verification for the enquiry form: the visitor asks for a 6-digit code, it is e-mailed to the address they
 * typed, they enter it, and the server hands back a single-use token that the enquiry must carry. The server refuses an
 * enquiry without one, so this is the visible half of a check the API enforces on its own.
 *
 * Everything is tied to the address as typed: change it after asking for a code, or after verifying, and the form
 * starts over for the new address.
 */

type Busy = 'sending' | 'checking' | null

const clean = (v: string) => v.trim().toLowerCase()

export function useEmailVerification(rawEmail: string) {
  const email = clean(rawEmail)
  const looksValid = enquirySchema.shape.email.safeParse(rawEmail).success
  const [challenge, setChallenge] = useState<{ id: string; email: string } | null>(null)
  const [proof, setProof] = useState<{ token: string; email: string; until: number } | null>(null)
  const [busy, setBusy] = useState<Busy>(null)
  const [error, setError] = useState<string | null>(null)
  const [resendAt, setResendAt] = useState(0)
  const [now, setNow] = useState(() => Date.now())

  const verified = proof !== null && proof.email === email && proof.until > now
  const awaitingCode = !verified && challenge !== null && challenge.email === email

  // Ticks only while there is something to count down to.
  useEffect(() => {
    if (resendAt <= Date.now()) return
    const id = window.setInterval(() => setNow(Date.now()), 500)
    return () => window.clearInterval(id)
  }, [resendAt])

  const resendIn = Math.max(0, Math.ceil((resendAt - now) / 1000))

  const send = useCallback(async () => {
    if (!looksValid || busy) return
    setBusy('sending'); setError(null)
    try {
      const r = await requestEmailCode(email)
      setChallenge({ id: r.challenge_id, email })
      setResendAt(Date.now() + r.resend_after * 1000)
    } catch (e) {
      const err = e as ApiError
      if (err.retryAfter && err.code === 'too_soon') setResendAt(Date.now() + err.retryAfter * 1000)
      setError(err.fields?.email ?? err.message ?? 'We could not send the code. Please try again.')
    } finally {
      setNow(Date.now()); setBusy(null)
    }
  }, [busy, email, looksValid])

  const confirm = useCallback(async (code: string) => {
    if (!challenge || busy) return
    if (!/^\d{6}$/.test(code)) { setError('Enter the 6-digit code from the email.'); return }
    setBusy('checking'); setError(null)
    try {
      const r = await verifyEmailCode(challenge.id, code)
      setProof({ token: r.verification_token, email: clean(r.email), until: Date.now() + r.valid_for * 1000 })
      setChallenge(null)
    } catch (e) {
      const err = e as ApiError
      // a burned or expired code cannot be retried: go back to asking for a new one
      if (err.code === 'too_many_attempts' || err.code === 'code_expired') setChallenge(null)
      setError(err.message ?? 'We could not check the code. Please try again.')
    } finally {
      setNow(Date.now()); setBusy(null)
    }
  }, [busy, challenge])

  /** Forget everything: after an enquiry is sent, or when the server says the proof is no longer good. */
  const reset = useCallback((message?: string) => {
    setChallenge(null); setProof(null); setBusy(null); setResendAt(0); setError(message ?? null)
  }, [])

  const changeEmail = useCallback(() => { setChallenge(null); setError(null) }, [])

  return {
    email, looksValid, verified, awaitingCode, busy, error, resendIn,
    challengeId: challenge?.id ?? '',
    token: verified && proof ? proof.token : null,
    send, confirm, reset, changeEmail, setError,
  }
}

export type EmailVerificationState = ReturnType<typeof useEmailVerification>

/** The part of the form under the e-mail field: ask for a code, enter it, see that the address is verified. */
export function EmailVerificationPanel({ v, inputClassName }: { v: EmailVerificationState; inputClassName: string }) {
  const [code, setCode] = useState('')
  const codeRef = useRef<HTMLInputElement>(null)
  const askedFor = v.awaitingCode

  // Focus the code box when it appears.
  useEffect(() => { if (askedFor) codeRef.current?.focus() }, [askedFor])

  if (v.verified) {
    return (
      <p role="status" className="mt-3 flex items-center gap-2 text-[0.9rem] text-[var(--color-fg)]">
        <CheckCircle2 size={18} className="shrink-0 text-[var(--color-accent)]" aria-hidden="true" />
        Email verified
      </p>
    )
  }

  const error = v.error && (
    <p id="email-verify-err" role="alert" className="mt-2 flex items-start gap-1.5 text-[0.85rem] text-[var(--color-signal)]">
      <AlertCircle size={14} className="mt-0.5 shrink-0" aria-hidden="true" />{v.error}
    </p>
  )

  if (!askedFor) {
    return (
      <div className="mt-3">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <Button variant="secondary" size="sm" onClick={v.send} loading={v.busy === 'sending'} disabled={!v.looksValid}>
            <span className="inline-flex items-center gap-2"><MailCheck size={16} aria-hidden="true" />Send verification code</span>
          </Button>
          <p className="t-caption max-w-[30ch]">We email a 6-digit code to confirm this address is yours.</p>
        </div>
        {error}
      </div>
    )
  }

  const submitCode = () => { void v.confirm(code.trim()) }
  const waiting = v.resendIn > 0

  return (
    <div className="mt-3 rounded-[var(--radius-md)] border border-[var(--c-line-strong)] p-4" role="group" aria-labelledby="email-code-title">
      <p id="email-code-title" className="text-[0.9rem]">
        We sent a 6-digit code to <span className="font-medium text-[var(--color-fg)] break-all">{v.email}</span>. It works for 10 minutes. Check your spam folder if you do not see it.
      </p>
      <div className="mt-3 flex flex-wrap items-center gap-3">
        <input
          ref={codeRef}
          id="email-code"
          inputMode="numeric"
          autoComplete="one-time-code"
          maxLength={6}
          pattern="[0-9]*"
          spellCheck={false}
          placeholder="123456"
          aria-label="6-digit verification code"
          aria-invalid={v.error ? true : undefined}
          aria-describedby={v.error ? 'email-verify-err' : undefined}
          value={code}
          onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))}
          // Enter must confirm the code, not submit the whole enquiry
          onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); submitCode() } }}
          className={`${inputClassName} !w-[11rem] text-center font-mono text-xl tracking-[0.35em]`}
        />
        <Button variant="primary" size="sm" onClick={submitCode} loading={v.busy === 'checking'} disabled={code.length !== 6}>Confirm</Button>
      </div>
      {error}
      <p className="t-caption mt-3 flex flex-wrap items-center gap-x-4 gap-y-1">
        <button type="button" onClick={() => { void v.send() }} disabled={waiting || v.busy !== null} className="tap text-[var(--color-fg)] underline underline-offset-4 enabled:hover:text-[var(--color-accent)] disabled:cursor-not-allowed disabled:no-underline disabled:opacity-60">
          {waiting ? `Send a new code in ${v.resendIn}s` : 'Send a new code'}
        </button>
        <button type="button" onClick={v.changeEmail} className="tap text-[var(--color-fg)] underline underline-offset-4 hover:text-[var(--color-accent)]">Use a different email</button>
      </p>
    </div>
  )
}
