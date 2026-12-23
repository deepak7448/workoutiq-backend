# First deploy: staging, then production (AWS Mumbai)

The step-by-step for you (DECISIONS D-1: AWS ap-south-1; D-13: Sentry; D-20: this folder as its own private
GitHub repo). Everything here was written and checked locally in phase 11, but **nothing has run on AWS or
GitHub yet**: expect to fix small things on the first staging run. Never put a secret in a file in the repo;
secrets go into AWS Secrets Manager or GitHub secrets only.

## What runs where

| Piece | AWS service | Notes |
|---|---|---|
| api | ECS Fargate behind an ALB (HTTPS, ACM certificate) | the HTTPS listener forwards only `Host: <api_domain>` (anything else: a fixed 404), and the app checks Host again (`ALLOWED_HOSTS`); health check `/readyz` (target-group checks go straight to each task with its IP as Host, so neither host check applies to them): 503 only when the database or Redis is out of reach; the migration state is in its body (the smoke test and the "migrations differ" alarm check it), so old tasks keep serving through a deploy's migrations and after a rollback |
| worker, email-worker, video-worker | ECS Fargate (no inbound traffic) | `arq` with `WorkerSettings`, `EmailWorkerSettings`, `VideoWorkerSettings`; the video worker has its own security group, the only one the encoder lets in |
| encoder | ECS Fargate in isolated subnets | ffmpeg for admin videos: no secrets, no AWS role, no route to the internet (only the ECR and logs endpoints, and S3 through a gateway endpoint whose policy allows our buckets and ECR's image layers only; DNS still resolves); turns a second request away (503) instead of buffering it |
| migrations, database roles, weekly dump | one-off ECS tasks | run by the deploy, by hand once, and by EventBridge Scheduler |
| database | RDS PostgreSQL 16, encrypted, private, point-in-time recovery 14 days | the app connects as `workoutiq_app`, migrations as `workoutiq_owner` |
| Redis | two ElastiCache Redis 7 (TLS + AUTH): `main` (noeviction), `cache` (allkeys-lru) | |
| files | S3: `private` (versioned, old versions 30 days, `staging/` and `exports/` 1 day), `media` (CloudFront on `media_domain`, TLS 1.2 at least; S3-managed encryption so CloudFront can read it), `backups` (30 days), `logs` (1-year archive) | the S3 gateway endpoint's policy lets the VPC reach these buckets (and ECR's layers) only |
| secrets | Secrets Manager: `<env>/generated` (made by OpenTofu), `<env>/provided` (you fill it) | |
| logs, metrics, alarms | CloudWatch Logs 30 days + Firehose copy to S3 Glacier for 1 year; metric filters; alarms to email; a dashboard | |
| errors | Sentry (staging and prod) | |

Code: `infra/global` (image repositories, GitHub sign-in, budget), `infra/modules/workoutiq` (one environment),
`infra/envs/staging` and `infra/envs/prod`, `infra/build_images.sh`, `infra/tag_images.sh`,
`infra/release_digests.sh`, `infra/deploy.sh`, `.github/workflows/ci.yml` and `deploy.yml`,
`.github/dependabot.yml`. The OpenTofu code targets **OpenTofu 1.10** (and Terraform 1.10+).

**Rough monthly cost, staging (estimate, check the AWS pricing calculator):** NAT gateway ~$35, three interface
endpoints in two zones ~$45, ALB ~$20, RDS db.t4g.micro ~$15, two cache.t4g.micro ~$25, Fargate (api 0.5 vCPU,
three small workers, the 2 vCPU encoder) ~$110, the rest (S3, CloudWatch, Secrets Manager, CloudFront) ~$15:
**about $265**. The encoder is the biggest line; lower its size in `ecs.tf` if admin videos are rare. Production
is roughly double (multi-AZ database, two API tasks, Redis replicas).

## You need

- An AWS account with billing set up, MFA on the root user, and an admin login for yourself (IAM Identity
  Center). Install the AWS CLI v2, `jq` and **OpenTofu 1.10+** (or Terraform 1.10+; the commands below say
  `tofu`).
- A domain whose DNS you can edit (for `api-staging.<domain>`, `api.<domain>`, `media-staging.<domain>` and
  `media.<domain>`).
- A GitHub account (private repos for `workoutiq-backend` and `fitzone-design`).
- A Sentry account: one project (platform Python / FastAPI) per environment, or one project with two
  environments. In its settings keep "Data Scrubber" and "Prevent Storing of IP Addresses" on.
- An SMTP sender (DECISIONS D-5; Amazon SES in Mumbai is the simplest here): a verified sending domain with
  SPF, DKIM and DMARC, SMTP credentials, and (for prod) SES production access.

## 1. GitHub

1. Create the private repo `workoutiq-backend` and push this folder to `main` (you run `git`; Claude doesn't).
   `.gitignore` keeps `.env`, OpenTofu state and `terraform.tfvars` out.
2. Push `fitzone-design` to its own private repo `fitzone-design` under the same owner. Put the commit to test
   against in `fitzone-design.ref` (one line, the full SHA; today `3c1ed26…`, the local `master`, which must be
   pushed). Update it whenever the seed data changes.
3. In `fitzone-design`: Settings → Deploy keys → add a **read-only** key; in `workoutiq-backend`: Settings →
   Secrets and variables → Actions → `FITZONE_DESIGN_DEPLOY_KEY` = its private half, and the same secret again
   under Secrets and variables → **Dependabot** (Dependabot's pull requests get only those secrets, and CI
   checks out the seed data with it). If the repo belongs to an organisation (not your personal account), also
   add `GITLEAKS_LICENSE` (free from gitleaks.io) in both places; the `secrets` job needs it there.
4. In `workoutiq-backend`: Settings → Environments → create `staging` and `production`.
   - `staging`: Deployment branches and tags → **Selected branches: `main` only**. The deploy workflow also
     refuses any other ref, and the staging AWS role trusts only this environment, so nothing but `main` can
     reach staging (and only a main-branch run's recorded digests can be released; "How a release is fenced"
     below).
   - `production`: add yourself as a required reviewer (that is the manual approval), tick **Prevent
     self-review** (once there is a second maintainer: whoever pushed the tag can't approve it), and allow
     only tags `v*`.
   - Settings → Rules → Rulesets → New **tag** ruleset: target `v*`, restrict creations, updates and
     deletions, bypass list = the maintainers (Repository admin role) only. Without it anyone with write access
     could push a `v*` tag on any commit and, with the reviewer's approval, run that commit's own
     `deploy.yml` with the production role ("How a release is fenced").
5. Fill in the pins ("Pins" below), then open a pull request: the `ci` workflow (pins, lint, types, migrations
   round-trip, tests with coverage, OpenAPI up to date, pip-audit, gitleaks, image builds of api, worker and
   backup) must be green before going on. On `main`, CI runs as the first job of the `deploy` workflow.

## 2. The state bucket (once)

The state holds the generated secrets (database and Redis passwords, JWT key, OTP pepper): this bucket is
private, encrypted, TLS-only and readable by your admin role only. (OpenTofu 1.11's write-only arguments would
keep those secrets out of the state; this code targets 1.10, so that is a later change: pending.md.)

```sh
bucket=<you>-workoutiq-tfstate
aws s3api create-bucket --bucket $bucket --region ap-south-1 \
  --create-bucket-configuration LocationConstraint=ap-south-1
aws s3api put-bucket-versioning --bucket $bucket --versioning-configuration Status=Enabled
aws s3api put-public-access-block --bucket $bucket --public-access-block-configuration \
  BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true
aws s3api put-bucket-encryption --bucket $bucket --server-side-encryption-configuration \
  '{"Rules":[{"ApplyServerSideEncryptionByDefault":{"SSEAlgorithm":"aws:kms"},"BucketKeyEnabled":true}]}'
# Old state versions go after 90 days (they hold old secrets too).
aws s3api put-bucket-lifecycle-configuration --bucket $bucket --lifecycle-configuration \
  '{"Rules":[{"ID":"old-versions-90-days","Status":"Enabled","Filter":{},"NoncurrentVersionExpiration":{"NoncurrentDays":90},"AbortIncompleteMultipartUpload":{"DaysAfterInitiation":1}}]}'
```

Then the policy: TLS only, and nobody but your admin role (IAM Identity Center's `AdministratorAccess`
permission set; the account's root user can always replace a bucket policy, so you can't lock yourself out).
Put your account id in it:

```sh
cat > /tmp/state-policy.json <<JSON
{"Version": "2012-10-17", "Statement": [
  {"Sid": "TlsOnly", "Effect": "Deny", "Principal": "*", "Action": "s3:*",
   "Resource": ["arn:aws:s3:::$bucket", "arn:aws:s3:::$bucket/*"],
   "Condition": {"Bool": {"aws:SecureTransport": "false"}}},
  {"Sid": "AdminOnly", "Effect": "Deny", "Principal": "*", "Action": "s3:*",
   "Resource": ["arn:aws:s3:::$bucket", "arn:aws:s3:::$bucket/*"],
   "Condition": {"ArnNotLike": {"aws:PrincipalArn":
     "arn:aws:iam::<account id>:role/aws-reserved/sso.amazonaws.com/*/AWSReservedSSO_AdministratorAccess_*"}}}
]}
JSON
aws s3api put-bucket-policy --bucket $bucket --policy file:///tmp/state-policy.json && rm /tmp/state-policy.json
cp infra/backend.hcl.example infra/backend.hcl      # put the bucket name in it
```

## 3. Shared pieces

```sh
cd infra/global
cp terraform.tfvars.example terraform.tfvars        # your GitHub owner, monthly budget, billing email
tofu init -backend-config=../backend.hcl
tofu plan                                           # read it
tofu apply
tofu output deploy_role_arns
```

Put the prod role ARN in the `production` GitHub environment as the **variable** `AWS_DEPLOY_ROLE_ARN` now; keep
the staging one for step 6 (until it is there, a push to `main` stops before building anything, so the first
manual deploy builds its commit itself). Confirm the budget email when it arrives.

## 4. Staging infrastructure

```sh
cd infra/envs/staging
cp terraform.tfvars.example terraform.tfvars        # domains (API, media), admin origin (https://), SMTP, alarm email
tofu init -backend-config=../../backend.hcl
tofu apply -target=module.workoutiq.aws_acm_certificate.api -target=module.workoutiq.aws_acm_certificate.media
tofu output                                         # workoutiq.certificate_validation: two CNAMEs
```

Add those CNAMEs at your DNS provider (the media certificate is in us-east-1, where CloudFront takes them
from), then:

```sh
tofu plan && tofu apply                             # waits until the certificate is issued
tofu output                                         # load_balancer_dns_name, provided_secret_name, ...
```

Then point `api-staging.<domain>` at `load_balancer_dns_name` and `media-staging.<domain>` at `media_cdn_domain`
(CNAMEs). The five services show failing tasks until the first deploy (step 6): their task definitions (the
templates every deploy copies) name a `bootstrap` image that doesn't exist. Confirm the alarm email (SNS) when
it arrives.

Check once, with the IAM policy simulator, that the staging deploy role can't register a task definition in a
prod family (`aws iam simulate-principal-policy --policy-source-arn <staging deploy role ARN> --action-names
ecs:RegisterTaskDefinition --resource-arns arn:aws:ecs:ap-south-1:<account>:task-definition/workoutiq-prod-api:1
--context-entries ContextKeyName=aws:RequestTag/env,ContextKeyValues=staging,ContextKeyType=string`). If it says
`allowed`, ECS doesn't check that action's family, and the other fences hold ("How a release is fenced").

## 5. The secrets you provide

Write a file **outside the repo**, e.g. `~/provided-staging.json`:

```json
{"SMTP_USERNAME": "…", "SMTP_PASSWORD": "…", "SENTRY_DSN": "https://…@….ingest.sentry.io/…"}
```

```sh
aws secretsmanager put-secret-value --secret-id workoutiq-staging/provided \
  --secret-string file://$HOME/provided-staging.json
rm ~/provided-staging.json
```

Later keys (the AI key `AI_API_KEY`, the store keys `PLAY_*`, `APPSTORE_*`) go into the same secret; add each name
to `provided_secret_keys` and their plain settings (`AI_MODEL`, `PLAY_PACKAGE_NAME`, …) to `extra_environment`
in `terraform.tfvars`, then `tofu apply` and deploy. Staging and prod refuse to start with a placeholder, half a
store, no Sentry DSN, console email, an `ADMIN_ORIGIN` that isn't `https://`, `FORWARDED_ALLOW_IPS=*`
(the module sets it to the ALB's subnets), or an `ALLOWED_HOSTS` with `*` or a local name (the module sets it to
`["<api_domain>"]`; it is a plain setting, not a secret).

## 6. First deploy of staging

Add the staging role ARN as the variable `AWS_DEPLOY_ROLE_ARN` of the `staging` environment (step 3), then
straight away GitHub → Actions → **deploy** → Run workflow on `main` with **First deploy** ticked. (If a push
to `main` ran a deploy after the variable was added, that run built the commit's images and then failed for
want of the database roles, and a manual run of that commit stops on the images it didn't build: remove the
variable, push a new commit, wait for its run to stop, add the variable back and start again.) It runs CI, then
builds and pushes the three images (tag = the commit SHA; a re-run of the same run reuses the images its
earlier attempt pushed, after checking their digests) and keeps their digests as the run's `image-digests`
artifact, creates the three
database roles (`scripts/db_roles.py create`, as the RDS admin, checking the server's certificate), runs the
migrations as `workoutiq_owner` (then the app role's grants and `python -m app.seed`), deploys the five services
by image digest, checks each finished its rollout on the new revision, pins the weekly backup to it, smoke-tests
`/readyz` (migrations included) and a sign-in, and tags the images `staged-<sha>`. After this, every merge to
`main` deploys staging by itself, once CI passed. (Production releases only commits whose **push** to `main`
deployed staging, so this manual first run doesn't count: release the first merge after it.)

The smoke test also signs in: create a staging test account (sign up in a staging build of the app, or with
`curl` against `/api/v1/auth/register` and the emailed code), then add the **secrets** `SMOKE_EMAIL` and
`SMOKE_PASSWORD` to the `staging` environment and the variable `API_HOST` (`api-staging.<domain>`). Use this
account for nothing else: each smoke run signs its other device out.

Check: `curl -s https://api-staging.<domain>/readyz` → `{"status":"ok","db":"ok","redis":"ok","migrations":"ok"}`;
the dashboard `workoutiq-staging` in CloudWatch shows requests; Sentry shows the environment once an error
happens.

## 7. Staging checks before production

- The restore drill (`docs/runbooks/restore.md`, "On AWS", on staging), log kept in the incident folder.
- The load test against staging (`loadtest/locustfile.py`, with a handful of staging test accounts:
  `scripts/loadtest_users.py` writes its tokens to a local file and never prints them, so it is for local runs).
  On staging every simulated phone shares your machine's IP (the load balancer's `X-Forwarded-For` entry is
  the only one believed), so the per-IP rate limits answer 429 sooner than for real phones: count those apart
  from errors, or run from several machines. Paste p50/p95 and the error rate into BUILD_PLAN.
- The Schemathesis run against staging (`docs/SECURITY.md`).
- The store sandbox checks (pending.md "Phase 8") and a real email to a real inbox (D-5).
- The Flutter debug build and the admin pointed at the staging URL.

## 8. Production

1. `cd infra/envs/prod`, the same as step 4 with `api.<domain>` and `media.<domain>`, and step 5 with
   `workoutiq-prod/provided` (the prod Sentry DSN, the prod SMTP login).
2. Tag a commit staging already passed (its push to `main` ran a green deploy, within the last 90 days: the
   digests artifact is kept that long): `git tag v1.0.0 <sha> && git push origin v1.0.0`. The first time, run
   the deploy workflow by hand on that tag with **First deploy** ticked; later, pushing the tag is enough. A
   reviewer approves the `production` environment; the job reads the digests that commit's deploy run on
   `main` built, checks `staged-<sha>` points at exactly those, tags them `release-<sha>` and deploys them.
3. **The first production deploy ends red, on purpose.** Production refuses to start while the grievance
   contact is empty (DECISIONS D-11), so the API tasks never become healthy, ECS rolls the services back, and
   the deploy job fails after the migrations. Then set it: start a one-off task from the `workoutiq-prod-migrate`
   revision the deploy registered (its log names it) with the command
   `python -m app.seed --set grievance_contact '<the JSON>'` (`aws ecs run-task … --overrides`, as in the
   restore runbook), and re-run the failed deploy job: this time it goes green.

## Day to day

- **Deploy:** merge to `main` (CI, then staging), tag `v*` (production, after approval). Re-running a failed
  deploy job is safe: images already pushed or tagged are checked against the run's recorded digests and left
  as they are. If a re-run stops with "which this run didn't push" or "a tag this commit's run didn't write",
  someone else wrote that tag: tags can't be changed, so look into it (CloudTrail `PutImage`) and release a
  new commit. When several merges land while a deploy runs, GitHub keeps only the newest waiting run and
  cancels the older waiting ones (newest wins): only the last commit is deployed and gets `staged-<sha>`,
  so release that one.
- **Roll back:** push a new tag on the previous good commit (`git tag v1.0.1-rollback <old sha>`; its
  `staged-<sha>` images are still there, `release-*` images are never expired, and its run's digests artifact
  is kept 90 days), or `aws ecs update-service
  --cluster workoutiq-prod --service api --task-definition workoutiq-prod-api:<previous revision>` for each
  service (only revisions tagged `env=prod` are the deploy's). ECS also rolls back a deployment whose tasks don't
  become healthy; the deploy job then fails. Migrations must stay compatible with the release before them
  (expand → migrate → contract), so the old code runs on the new schema; `/readyz` stays 200 for it, and the
  "migrations differ" alarm reminds you after 15 minutes.
- **New content goes one release after the code it needs:** a deploy seeds before it replaces the services, so
  a new kind of content (a new exercise type, say) reaches the old code first. Once any environment is live,
  release the code and migration first, the new content (`fitzone-design.ref`) in the next release.
- **Migrations start at `0001`** (2026-12-16): one file with the whole schema replaced the first 27, before any
  environment was deployed. A database made by the old files can't be upgraded: drop it, migrate and seed again.
- **Squashed again on 2026-12-23** (D-23): `0002`–`0008` are now inside `0001`. The live database must be empty: no
  tables, view or functions left (the user drops them all, `alembic_version` too), then run `alembic upgrade head` once and
  seed (`make seed`). Running it on a database still at `0008` fails: Alembic doesn't know that revision.
- **Logs:** CloudWatch → Log groups `/ecs/workoutiq-<env>/<service>` (30 days); older ones are in the `logs`
  bucket under `logs/` (Glacier: a restore takes hours).
- **Backups:** RDS keeps 14 days of point-in-time recovery; the weekly dump (as `workoutiq_backup`, which can
  only read) is uploaded to `incoming/` in the `backups` bucket on Saturdays 03:30 IST, read back in full
  (`pg_restore --file=/dev/null`), and only then moved to `weekly/`, where it stays 30 days (`incoming/` is
  emptied after a day). A failed or never-started backup task emails the alarm list, and so does a week
  (7 whole UTC days) without a saved dump: a schedule disabled or never firing. Restore:
  `docs/runbooks/restore.md`. Deleting a database instance leaves a `<name>-final` snapshot that never expires:
  it holds everyone's data, so delete it by hand once you no longer need it (and before a second delete, which
  would want the same name).
- **Alarms** (email): 5xx rate over 5 %, `/readyz` failing (database or Redis), the code and the schema at
  different migrations for 15 minutes, a queue stuck for 15 minutes (or the worker not reporting), a failed
  weekly backup or none saved for a week, database storage at 80 %, the monthly budget.
- **Orphan heart-rate sweep:** the nightly purge looks only at `workout` heart-rate summaries 30 to 37 days old
  (the ones older were looked at on their own nights; review S3). If the purge was ever off for more than a
  week, delete the older ones once, as the owner:
  `DELETE FROM heart_rate_summaries h WHERE subject_kind = 'workout' AND created_at < now() - interval '37 days'
  AND NOT EXISTS (SELECT 1 FROM user_workouts w WHERE w.user_id = h.user_id AND w.client_uuid =
  h.subject_ref::uuid);` (nothing to do on a new environment).
- **Secrets rotation:** `tofu apply -replace='module.workoutiq.random_password.generated["jwt_key"]'` (signs
  everyone out), then deploy; database passwords (`db_owner`, `db_app`, `db_backup`): first make sure the
  latest commit on `main` has a green deploy run (the passwords change under a deploy that hasn't started,
  which then fails until the roles are updated), then replace, apply, and run the deploy workflow by hand with
  **First deploy** ticked (it updates the roles and deploys): on `main` for staging (it reuses the images that
  push run built and staged, after checking `<sha>` and `staged-<sha>` against its recorded digests, and builds
  nothing), on the current release tag for production.

## How a release is fenced (one AWS account for staging and prod)

User decision 2026-12-12 (DECISIONS D-1): one account, locked down. What keeps staging from reaching prod:

- **Only `main` reaches staging.** The `staging` GitHub environment allows the `main` branch only, the deploy
  workflow's staging job runs only for `refs/heads/main`, and the staging AWS role trusts only that environment
  (OIDC `sub` = `repo:<owner>/workoutiq-backend:environment:staging`).
- **CI first.** On `main` the deploy workflow calls `ci.yml` and staging `needs` it: a commit whose CI failed is
  never deployed.
- **Production runs only the digests a main-branch run built and staged.** Images live in one set of
  repositories with immutable tags. The staging job builds and pushes them (`infra/build_images.sh`) and keeps
  the pushed digests (from `buildx --metadata-file`, one manifest each with `--provenance=false`) as the run's
  `image-digests` artifact. An existing `<sha>` tag is accepted only on a digest the run already holds: one its earlier
  attempt recorded (a re-run) or, for a manual run of a commit already staged, the digest its push run recorded,
  with `staged-<sha>` on it too. Anything else means someone else pushed it, and the build stops. Staging
  deploys those digests and, after the smoke test, tags them `staged-<sha>` (`infra/tag_images.sh`, which
  stops if a tag already exists on another digest). Production (`infra/release_digests.sh`) asks GitHub for
  this commit's successful run of `.github/workflows/deploy.yml` for a **push** to `main` of this repository
  (not a pull request, a fork, a manual run or another workflow; the newest wins), takes the digests from that
  run's artifact, requires `staged-<sha>` to point at exactly those, tags them `release-<sha>` and deploys
  them by digest (task definitions name `image@sha256:…`, never a tag). So a forged `<sha>`, `staged-<sha>`
  or `release-<sha>` tag stops a release; it never gets deployed. Why not separate repositories per
  environment: copying images between them needs a role that can read one and write the other, which is more
  to secure than one checked record. Why not GitHub's artifact attestations: they need GitHub Enterprise Cloud
  for a private repository.
- **What actually gates production: the reviewer and who may tag.** Both deploy roles can write any image tag
  (ECR has no IAM condition key for a tag's name), and the production job runs the `deploy.yml` of the tagged
  commit, so a `v*` tag on a commit with a changed workflow could skip the checks above. What stops that:
  the `production` environment's **required reviewer** (with **Prevent self-review**) and the **tag
  ruleset** that lets only maintainers create `v*` tags (step 1.4). Read the commit's changes to `.github/`
  and `infra/` before approving.
- **Released images are kept.** Production tags what it deploys `release-<sha>` (its role may only add a tag to
  an existing image: no layer uploads); the ECR lifecycle's first rule keeps every `release-*` image, the second
  keeps the last 50 others. Only the production job writes `release-*`, but IAM can't stop the staging role
  writing one too: at worst that keeps an extra image (rule 1 caps them at 1000), and a `release-<sha>` on the
  wrong digest stops that release.
- **Staging tasks can be placed in production's subnets, without production's credentials.** `RunTask` and
  `UpdateService` take any subnets and security groups, and the staging role's policy doesn't limit them, so a
  staging task could be started in a production subnet with a production security group (reaching the prod
  database's and Redis' ports). It still runs only a staging task definition with staging roles
  (`iam:PassRole` is limited to `workoutiq-staging-*`), so it gets no production secret (the database and Redis
  passwords are in the prod secret, readable only by prod's execution role) and no production bucket. Scoping
  it: this was written without network access, and no ECS IAM condition key for a task's subnets or security
  groups could be confirmed here (the ones used, `ecs:cluster` and `aws:RequestTag`, are long-standing). Check
  ECS's page in the IAM Service Authorization Reference: if it lists one, add a Deny on `ecs:RunTask`,
  `ecs:CreateService` and `ecs:UpdateService` when a subnet or security group isn't the role's own
  environment's (pending.md).
- **Each role stays in its environment.** It can run tasks and update services only in its own cluster, read
  only its own template list, pass only its own roles (so any task definition it registers can only ever carry
  its own environment's secrets and bucket rights), register task definitions only tagged with its own
  environment, and is denied the other environment's families by name.
- **Deploys copy templates, not "the latest revision".** OpenTofu registers each task definition from
  `infra/modules/workoutiq/ecs.tf` and lists those exact revisions in the SSM parameter
  `/workoutiq-<env>/task-definitions`; `infra/deploy.sh` copies them with the new digest, points the services at
  the copies, checks each service's rollout `COMPLETED` on exactly that revision, and pins the weekly backup
  schedule to the backup revision it registered. OpenTofu ignores both changes, so an apply never rolls back an
  image; a changed template takes effect at the next deploy.

## Pins

Every GitHub Action is pinned to a full commit SHA, every outside image to a digest (BuildKit's included),
every downloaded file to a checksum, every tool CI fetches to a version (security reviews M1 and M-2): a tag
can be moved to other code, a SHA can't. They were written without network
access, so **they are placeholders today** and the `pins` job in `ci.yml` (`scripts/check_pins.py`) fails until
all of them are filled in. Dependabot (`.github/dependabot.yml`) proposes updates afterwards.

| Where | What to pin | How |
|---|---|---|
| `ci.yml`, `deploy.yml` | `actions/checkout@v5`, `astral-sh/setup-uv@v7`, `gitleaks/gitleaks-action@v2`, `docker/setup-buildx-action@v3`, `aws-actions/configure-aws-credentials@v5`, `aws-actions/amazon-ecr-login@v2`, `actions/upload-artifact@v4` | the release's commit: `git ls-remote https://github.com/<owner>/<repo> refs/tags/<tag>` (for an annotated tag use the `^{}` line); write `uses: owner/repo@<40-character SHA> # <tag>` |
| `ci.yml` services | `postgres:16-alpine`, `redis:7-alpine` | `docker buildx imagetools inspect <image:tag>` → `image: <image:tag>@sha256:<digest>` |
| `ci.yml`, `deploy.yml` setup-buildx `driver-opts` | BuildKit, `moby/buildkit:buildx-stable-1` today | pick a release (`moby/buildkit:v0.x.y`), then as above: `image=moby/buildkit:v0.x.y@sha256:<digest>`. The `docker-container` driver stays: with the runner's classic image store the `docker` driver reports a digest that isn't the pushed manifest's, and the release fence relies on that digest. Dependabot doesn't move this one: update it by hand with buildx |
| `ci.yml` | uv (`setup-uv` `version: "0.13.5"`) and pip-audit (`uvx pip-audit@2.9.0`) | already at versions (not hashes: uv and PyPI serve them by version); Dependabot doesn't move these two, so raise them by hand when you update uv or want a newer pip-audit |
| `docker/Dockerfile` | `python:3.12-slim` (twice), `ghcr.io/astral-sh/uv:0.13`, `postgres:16-alpine` | as above, `FROM <image:tag>@sha256:<digest>` and `COPY --from=<image:tag>@sha256:<digest>` |
| `docker/Dockerfile` | the RDS CA bundle (`https://truststore.pki.rds.amazonaws.com/ap-south-1/ap-south-1-bundle.pem`) | `curl -fsS <url> \| sha256sum` → `ADD --checksum=sha256:<hash> --chmod=644 <url> /rds-ca.pem` |

`uv run python -m scripts.check_pins` lists what is still open.
