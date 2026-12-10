# Temporary sync fixtures

Hand-written from `workoutiq-mobile/lib/app/data/services/sync_service.dart` `payload()` (BUILD_PLAN phase 3,
"until step 1 exists"). Once flutter-engineer's test writes the real payloads to
`workoutiq-mobile/test/fixtures/sync/*.json`, `tests/contract/test_sync_contract.py` reads those instead and these
files can be deleted.

Note the skipped sets: the phone gives a `client_uuid` only to logged sets, so a skipped set is sent with
`"client_uuid": null` (`SyncService.prepare`, `AwSession.loggedOf`).
