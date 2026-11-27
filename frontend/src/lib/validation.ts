import { z } from 'zod'

/** Mirrors backend/app/schemas.py. The server re-validates everything; this is for fast feedback. */

export const FREE_EMAIL_DOMAINS = [
  'gmail.com', 'googlemail.com', 'yahoo.com', 'yahoo.in', 'yahoo.co.in', 'outlook.com', 'hotmail.com', 'live.com', 'msn.com',
  'aol.com', 'icloud.com', 'me.com', 'proton.me', 'protonmail.com', 'gmx.com', 'mail.com', 'rediffmail.com', 'zoho.com', 'yandex.com',
]

/** The enquiry API accepts the interest value 'sitevision' (backend schema). Product page slugs can differ from it. */
export const interestForProduct = (slug: string | null) => {
  if (slug === 'site-vision') return 'sitevision'
  // products that are still in development are not in the list: "Register interest" on them preselects "Something else"
  if (slug === 'progress-tracker' || slug === 'robotic-dog') return 'other'
  return slug
}

export const interests = [
  { value: 'anviksha', label: 'Anviksha: AI construction inspection' },
  { value: 'sitevision', label: 'SiteVision: 360° site capture' },
  { value: 'digi-reco', label: 'Digi Reco: steel reconciliation' },
  { value: 'parichay', label: 'Parichay: worker registration and entry passes' },
  { value: 'custom-ai', label: 'Custom AI / software engineering' },
  { value: 'other', label: 'Something else' },
] as const

const values = <T extends readonly { value: string }[]>(a: T) => a.map((x) => x.value) as [string, ...string[]]

/** The longest "Project requirements" message. The API enforces the same limit (backend/app/schemas.py). */
export const MESSAGE_MAX = 500

/** Digits with an optional leading +, and the usual spaces, dashes, dots and brackets; 7 to 15 digits in all. Mirrors the API. */
const isPhone = (v: string) => /^\+?\(?[0-9][0-9 ().-]*$/.test(v.replace(/\s+/g, ' ')) && v.replace(/\D/g, '').length >= 7 && v.replace(/\D/g, '').length <= 15

export const enquirySchema = z.object({
  kind: z.literal('demo'), // the form is a demo request
  name: z.string().trim().min(2, 'Please enter your name').max(120, 'That name is too long').refine((v) => (v.match(/\p{L}/gu) ?? []).length >= 2, 'Please enter your full name'),
  email: z
    .string().trim()
    .email('Enter a valid email address')
    .max(254)
    .refine((e) => !FREE_EMAIL_DOMAINS.includes(e.split('@')[1]?.toLowerCase() ?? ''), 'Please use your business email address'),
  company: z.string().trim().min(2, 'Please enter your company').max(160).refine((v) => (v.match(/[\p{L}\p{N}]/gu) ?? []).length >= 2, 'Please enter your company name'),
  phone: z.string().trim().min(1, 'Please enter your phone number').max(32, 'That phone number is too long').refine(isPhone, 'Please enter a valid phone number, for example +91 98765 43210'),
  interest: z.enum(values(interests), 'Please choose a product or service'),
  message: z.string().trim().min(20, 'Please share a little more detail (at least 20 characters)').max(MESSAGE_MAX, `Please keep this under ${MESSAGE_MAX} characters`),
  consent: z.boolean().refine((v) => v === true, 'Please confirm you have read the privacy notice'),
  website: z.string().max(0).optional(),
})

export type EnquiryForm = z.infer<typeof enquirySchema>
