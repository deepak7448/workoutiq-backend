# Workouts as the phone sends them

Hand-written, one file per kind of workout; `sync_fixtures()` in `tests/helpers.py` reads them. The requests the phone
itself wrote are in `tests/fixtures/phone_sync/`.

Note the skipped sets: the phone gives a `client_uuid` only to logged sets, so a skipped set is sent with
`"client_uuid": null` (`AwSession.loggedOf`).
