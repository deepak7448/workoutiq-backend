-- Runs once when the compose Postgres volume is first created.
-- Extensions come from migration 0000, which runs on every database (test and managed ones too).
CREATE DATABASE workoutiq_test OWNER workoutiq;
