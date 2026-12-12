# Runbook: personal data breach — DRAFT

> **DRAFT for legal review. Not legal advice and not yet approved.** The duties below follow our reading of the
> Digital Personal Data Protection Act 2023 and the DPDP Rules 2025 (DECISIONS D-11). A lawyer must confirm who
> is told, what they are told and within what time before launch. Until then, treat every time limit here as the
> shortest we believe applies, and call the lawyer at step 1.

**A breach** is any unauthorised access to, or loss, change or disclosure of, personal data we hold: account
details, workouts, health-related data (heart rate, activity, measurements, photos), coach chats, store purchase
records. A lost laptop with a database dump counts. So does a log line or a bucket link that exposed someone's
data.

## Who

| Role | Who | How to reach |
|---|---|---|
| Incident lead (decides, keeps the record) | the founder until named | — |
| Breach contact | `grievance_contact.breach_contact_email` (admin Config) | — |
| Grievance officer (answers people) | `grievance_contact.officer_name` / `.email` | — |
| Lawyer | to be named | — |
| Hosting provider support | per D-1 | — |

## 1. First hour: contain

1. Open an incident record (time found, who found it, what was seen). Write facts, not guesses.
2. Stop the leak without destroying evidence:
   - leaked or misused secret (DB, S3, JWT, OTP pepper, AI, store, SMTP keys): rotate it in the secret store and
     redeploy. A new `JWT_SECRET` signs everyone out, which is acceptable;
   - a staff account misused: suspend it in the admin (`users.suspend`; its sessions end at once);
   - a public bucket or link: make it private; presigned links die within 5 minutes;
   - a bug exposing other people's rows: turn the feature off or roll back the deploy.
3. Keep logs (30 days retention, D-9), the audit log and a database snapshot; do not edit or purge them.
4. Call the lawyer.

## 2. First day: assess

- What data, whose (how many people; any by name), since when, still accessible?
- Health-related or children's data? (We serve 18+ only.)
- Was it encrypted or otherwise unreadable to whoever got it?
- Sources: `audit_logs` (staff actions), the access logs (request ids, routes, never bodies), the storage
  provider's access logs, the host's security alerts.

## 3. Notify (times to be confirmed by the lawyer)

- **Data Protection Board of India:** our reading of the Rules: an intimation without delay, and a detailed
  report within 72 hours of becoming aware (nature, extent, timing, likely impact, measures, notified people).
- **Each affected person:** without delay, in plain language, through the app and email: what happened, what
  data, what it could mean for them, what we did, what they can do (for example change their password), and
  the grievance contact.
- **CERT-In:** certain cyber incidents must be reported within 6 hours (CERT-In directions, 2022); the lawyer
  confirms whether this incident is one.
- **Stores and processors:** Google / Apple if store credentials were involved; the AI or email provider if
  their keys leaked.

Draft every message for the lawyer to approve. Never include other people's data in a notice.

## 4. Afterwards

- Fix the cause, with a test that would have caught it.
- Write the post-incident review: timeline, cause, impact, what changed. Keep it with the incident record.
- Review this runbook.
