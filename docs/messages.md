# Messages

Generated from `app/core/messages.py` by `make messages`; don't edit by hand. The master English
wording for content-curator: the API sends only the key, the apps show their copy. `{name}` is
filled from the error's `params`.

## Error codes (`message_key` = `errors.<code>`)

| Code | HTTP | English |
|---|---|---|
| `bad_request` | 400 | The request couldn't be read. |
| `unauthenticated` | 401 | Please sign in. |
| `token_expired` | 401 | Your session has expired. Please sign in again. |
| `token_reused` | 401 | For your security you've been signed out. Please sign in again. |
| `invalid_credentials` | 401 | Wrong email or password. |
| `forbidden` | 403 | You don't have permission to do this. |
| `account_suspended` | 403 | This account is suspended. Contact support. |
| `csrf_failed` | 403 | Your session check failed. Reload the page and try again. |
| `premium_required` | 403 | This is part of Premium. |
| `not_found` | 404 | Not found. |
| `method_not_allowed` | 405 | This action isn't allowed here. |
| `conflict` | 409 | This can't be done right now. |
| `payload_too_large` | 413 | That's too much to send at once. |
| `unsupported_media_type` | 415 | The request must be sent as JSON. |
| `validation_failed` | 422 | Some fields need fixing. |
| `code_invalid` | 422 | That code is wrong or has expired. Request a new one. |
| `not_staff` | 422 | This account doesn't have admin access. |
| `rate_limited` | 429 | Too many tries. Wait {retry_after_s} seconds and try again. |
| `server_error` | 500 | Something went wrong on our side. Please try again. |

## Field keys (`fields[path].key` = `errors.<key>`)

| Key | English |
|---|---|
| `field_required` | Required. |
| `field_invalid` | This value isn't valid. |
| `too_short` | Use at least {min} characters. |
| `too_long` | Use at most {max} characters. |
| `too_small` | Must be at least {min}. |
| `too_large` | Must be at most {max}. |
| `email_invalid` | Enter a valid email address. |
| `password_too_short` | Use at least {min} characters. |
| `password_too_long` | Use at most {max} characters. |
| `password_common` | This password is too common. Choose another one. |
| `password_wrong` | That's not your current password. |
| `age_under_18` | You must be {min} or older to use workoutIQ. |
