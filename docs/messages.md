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
| `session_replaced` | 401 | You were signed out because your account was signed in on another device. |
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
| `google_sign_in_failed` | 422 | Google couldn't confirm it's you. Check your connection and try again. |
| `google_email_unsupported` | 422 | This Google account uses an email that isn't Gmail. Use that email and a password instead. |
| `google_other_account` | 422 | That's a different Google account. Choose the one you log in with. |
| `sign_up_needed` | 422 | Confirm that you're 18 or older and agree to the terms to create your account. |
| `client_uuid_mismatch` | 422 | This workout couldn't be saved to your account. |
| `workout_not_synced` | 422 | This workout couldn't be saved to your account. |
| `idempotency_key_reused` | 422 | This couldn't be saved. Please try again. |
| `hr_sync_off` | 422 | Heart rate isn't saved to your account while that setting is off. |
| `activity_sync_off` | 422 | Activity isn't saved to your account while that setting is off. |
| `photo_limit_reached` | 422 | You have kept the most progress photos an account can hold. Delete some to add more. |
| `not_granted` | 422 | The health app didn't allow workoutIQ to read this. |
| `out_of_range` | 422 | This value is outside what one day or session can hold. |
| `file_type_not_allowed` | 422 | This file type isn't allowed. Use a JPEG, PNG or WebP photo. |
| `file_too_large` | 422 | This file is too large. |
| `file_unreadable` | 422 | This file couldn't be read. Try another photo. |
| `file_has_hidden_content` | 422 | This file can't be used. Try another photo. |
| `upload_failed` | 503 | We couldn't check this photo. Please upload it again. |
| `image_too_small` | 422 | This image is too small. |
| `video_too_long` | 422 | This video is too long. |
| `rate_limited` | 429 | Too many tries. Wait {retry_after_s} seconds and try again. |
| `coach_daily_limit` | 429 | You've used today's {daily_limit} coach messages. You can ask again tomorrow. |
| `server_error` | 500 | Something went wrong on our side. Please try again. |
| `unavailable` | 503 | We can't be reached right now. Please try again in a moment. |
| `coach_disabled` | 503 | The coach is unavailable right now. |
| `coach_quota_reached` | 503 | The coach is unavailable until next month. |
| `purchase_invalid` | 422 | The store couldn't confirm this purchase. You haven't been given Premium. |
| `purchase_linked_elsewhere` | 409 | This purchase belongs to another workoutIQ account. Sign in to that account to use it. |
| `store_unavailable` | 503 | We can't check purchases with the store right now. Please try again in a moment. |
| `video_uploads_off` | 503 | Video uploads are off on this server. |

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
| `password_wrong` | That password didn't work. Check it, then try again. |
| `age_under_18` | You must be {min} or older to use workoutIQ. |
| `already_used` | This is already used. Choose another one. |
