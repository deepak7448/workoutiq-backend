# The phone's sync requests

`requests.json` is a copy of `test/fixtures/sync/requests.json` of the phone app, which the phone's own test
`test/data/sync/account_sync_test.dart` writes (`flutter test --update-goldens`): a list of `{route, body}` in the
order sent, first one of everything saved, then all of it removed. Copied 2026-12-16 from
`.stage2/review/workoutiq-mobile/` (a frozen copy of the phone's new sync, later merged into `workoutiq-mobile/`).
Never edit it here: copy it again when the phone's changes. Last copied 2026-12-24 (warm-up sets removed).

`DELETE /v1/health-connections/uuid-health_connect` has the id of the phone's fake server; the tests put in the real one.
