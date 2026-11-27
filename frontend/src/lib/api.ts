import type { EnquiryForm } from './validation'

const BASE = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, '') ?? ''

export class ApiError extends Error {
  constructor(
    message: string,
    public status: number,
    public code: string,
    public fields?: Record<string, string>,
    public retryAfter?: number,
  ) { super(message) }
}

export interface EnquiryResponse { id: string; status: 'received'; message: string }
export interface CodeRequested { challenge_id: string; expires_in: number; resend_after: number }
export interface EmailVerified { email: string; verification_token: string; valid_for: number }

type Payload = Omit<EnquiryForm, 'consent' | 'website'> & {
  consent: true
  website: string
  form_elapsed_ms: number
  turnstile_token?: string
  /** Proof from verifyEmailCode that the visitor can read mail sent to `email`. Single use. */
  email_token: string
}

/** POSTs JSON to the FastAPI backend. Never fakes success: any non-2xx or network failure throws an ApiError. */
async function post<T>(path: string, body: unknown, signal?: AbortSignal): Promise<T> {
  let res: Response
  try {
    res = await fetch(`${BASE}${path}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
      body: JSON.stringify(body),
      signal,
    })
  } catch (e) {
    if ((e as Error).name === 'AbortError') throw e
    throw new ApiError('We could not reach the server. Please check your connection and try again.', 0, 'network_error')
  }

  const data = await res.json().catch(() => null)
  if (res.ok) return data as T

  const err = data?.error
  throw new ApiError(
    err?.message ?? 'Something went wrong on our side. Please try again in a moment.',
    res.status,
    err?.code ?? 'server_error',
    err?.fields,
    Number(res.headers.get('Retry-After')) || undefined,
  )
}

export const submitEnquiry = (payload: Payload, signal?: AbortSignal) => post<EnquiryResponse>('/api/enquiries', payload, signal)

/** Sends a 6-digit code to the address. */
export const requestEmailCode = (email: string, signal?: AbortSignal) => post<CodeRequested>('/api/email-verification/request', { email }, signal)

/** Checks the code the visitor typed. A correct one returns the token submitEnquiry needs. */
export const verifyEmailCode = (challengeId: string, code: string, signal?: AbortSignal) =>
  post<EmailVerified>('/api/email-verification/verify', { challenge_id: challengeId, code }, signal)
