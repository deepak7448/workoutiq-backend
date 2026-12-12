#!/usr/bin/env bash
# Deploys one commit's images to staging or prod (docs/DEPLOY.md):
#   1. takes each image's digest from <digest dir> (the run's own build on staging; on prod the digests the
#      commit's deploy run on main built, which infra/tag_images.sh has checked `staged-<sha>` points at);
#      everything runs `image@digest`, never a tag;
#   2. registers new task definitions from the templates OpenTofu registered from infra/modules/workoutiq/ecs.tf
#      (their exact revisions are listed in the SSM parameter /workoutiq-<env>/task-definitions; never "the
#      latest revision", which anyone allowed to register one could have made), with the digest and
#      SENTRY_RELEASE = the SHA;
#   3. runs the migrations (and the app role's grants and the seed) as a one-off task; stops if they fail;
#   4. points the five services at their new revisions, waits, and checks that each one finished its rollout on
#      exactly that revision (ECS rolls a failing service back by itself: that is a failed deploy too); then
#      pins the weekly backup schedule to the backup revision registered here.
# Migrations must work with the release before them (expand, migrate, contract): old tasks keep serving while
# new ones start, and after a rollback.
# Usage: infra/deploy.sh staging|prod <sha> <digest dir> [--first]
#   (AWS credentials of the deploy role; aws CLI, jq)
# --first: the environment's first deploy, which creates the database roles before the migrations.
set -euo pipefail

env=$1
sha=$2
digests=$3
first=${4:-}
cluster="workoutiq-$env"
registry="$(aws sts get-caller-identity --query Account --output text).dkr.ecr.ap-south-1.amazonaws.com"
services=(api worker email-worker video-worker encoder)
declare -A image=([api]=api [migrate]=api [db-roles]=api [backup]=backup [worker]=worker
                  [email-worker]=worker [video-worker]=worker [encoder]=worker)
declare -A digest registered
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

templates=$(aws ssm get-parameter --name "/$cluster/task-definitions" --query Parameter.Value --output text)
for repo in api worker backup; do
  digest[$repo]=$(cat "$digests/$repo")
  if ! [[ ${digest[$repo]} =~ ^sha256:[0-9a-f]{64}$ ]]; then
    echo "$digests/$repo holds no image digest" >&2
    exit 1
  fi
done

# Registers a new revision of "$cluster-$1" from its template and records its ARN in `registered`.
register() {
  local name=$1
  aws ecs describe-task-definition --task-definition "$(jq -r --arg name "$name" '.[$name]' <<< "$templates")" \
    --query taskDefinition --output json |
    jq --arg image "$registry/workoutiq-${image[$name]}@${digest[${image[$name]}]}" --arg sha "$sha" \
       --arg env "$env" '
      .containerDefinitions[0].image = $image
      # Containers with secrets report errors to Sentry; tag the reports with this release.
      | if (.containerDefinitions[0].secrets // []) != [] then
          .containerDefinitions[0].environment =
            [(.containerDefinitions[0].environment // [])[] | select(.name != "SENTRY_RELEASE")]
            + [{name: "SENTRY_RELEASE", value: $sha}]
        else . end
      | {family, taskRoleArn, executionRoleArn, networkMode, containerDefinitions, volumes,
         requiresCompatibilities, cpu, memory, runtimePlatform}
      | with_entries(select(.value != null))
      # The deploy roles may only register revisions tagged with their own environment.
      | .tags = [{key: "env", value: $env}]' > "$work/$name.json"
  registered[$name]=$(aws ecs register-task-definition --cli-input-json "file://$work/$name.json" \
    --query taskDefinition.taskDefinitionArn --output text)
}

# Runs a one-off task to the end; stops the deploy if it fails.
run_once() {
  local name=$1 task code
  task=$(aws ecs run-task --cluster "$cluster" --task-definition "${registered[$name]}" --launch-type FARGATE \
    --network-configuration "$network" --query 'tasks[0].taskArn' --output text)
  aws ecs wait tasks-stopped --cluster "$cluster" --tasks "$task"
  code=$(aws ecs describe-tasks --cluster "$cluster" --tasks "$task" \
    --query 'tasks[0].containers[0].exitCode' --output text)
  if [ "$code" != "0" ]; then
    echo "$name failed (exit $code); no service changed. Logs: /ecs/$cluster/$name" >&2
    exit 1
  fi
}

# One-off tasks run where the workers run (private subnets, database access).
network=$(aws ecs describe-services --cluster "$cluster" --services worker \
  --query 'services[0].networkConfiguration' --output json)
if [ "$first" = "--first" ]; then
  echo "== $env: database roles"
  register db-roles
  run_once db-roles
fi
echo "== $env: migrations"
register migrate
run_once migrate

echo "== $env: services"
for name in "${services[@]}" backup; do
  register "$name"
done
for name in "${services[@]}"; do
  aws ecs update-service --cluster "$cluster" --service "$name" --task-definition "${registered[$name]}" \
    --query service.serviceName --output text
done
aws ecs wait services-stable --cluster "$cluster" --services "${services[@]}"
failed=0
for name in "${services[@]}"; do
  read -r state running < <(aws ecs describe-services --cluster "$cluster" --services "$name" \
    --query 'services[0].deployments[?status==`PRIMARY`] | [0].[rolloutState, taskDefinition]' --output text)
  if [ "$state" != COMPLETED ] || [ "$running" != "${registered[$name]}" ]; then
    echo "$name: rollout $state on $running, not ${registered[$name]} (rolled back?). Logs: /ecs/$cluster/$name" >&2
    failed=1
  fi
done
[ "$failed" = 0 ] || exit 1

echo "== $env: weekly backup on ${registered[backup]}"
aws scheduler get-schedule --name "$cluster-weekly-backup" --output json |
  jq --arg arn "${registered[backup]}" '
    {Name, GroupName, Description, ScheduleExpression, ScheduleExpressionTimezone, StartDate, EndDate, State,
     KmsKeyArn, FlexibleTimeWindow, ActionAfterCompletion, Target: (.Target | .EcsParameters.TaskDefinitionArn = $arn)}
    | with_entries(select(.value != null))' > "$work/schedule.json"
aws scheduler update-schedule --cli-input-json "file://$work/schedule.json" > /dev/null
echo "== $env: $sha deployed"
