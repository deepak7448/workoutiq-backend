# Shared by staging and prod (DECISIONS D-1, AWS Mumbai): the image repositories, GitHub's sign-in to AWS
# (OIDC, no long-lived keys) with one deploy role per environment, and the account's billing alert.

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws = { source = "hashicorp/aws", version = "~> 6.0" }
  }
  backend "s3" {
    key = "workoutiq/global.tfstate"
  }
}

provider "aws" {
  region = "ap-south-1"
  default_tags {
    tags = { app = "workoutiq", managed_by = "opentofu" }
  }
}

data "aws_caller_identity" "current" {}

locals {
  account = data.aws_caller_identity.current.account_id
  region  = "ap-south-1"
  # infra env name => the GitHub environment its deploy job runs in (production needs a reviewer's approval).
  deploy_environments = { staging = "staging", prod = "production" }
  images              = ["api", "worker", "backup"]
}

# --- images: one repository per image, shared by both environments; tags never overwritten ---
# Tags: <sha> (pushed by staging), staged-<sha> (staging passed it), release-<sha> (production ran it).
# Production deploys only the digests its commit's main-branch deploy run recorded when it built them, and
# only if staged-<sha> points at exactly those (docs/DEPLOY.md "How a release is fenced"). IAM can't limit
# which tag names a role writes (ECR has no condition key for the tag), so both roles could write any tag: the
# scripts check every tag against the recorded digests instead. Separate repositories per environment would
# need a copy step with a role that can read one and write the other; the immutable record is simpler.

resource "aws_ecr_repository" "image" {
  for_each             = toset(local.images)
  name                 = "workoutiq-${each.key}"
  image_tag_mutability = "IMMUTABLE"
  image_scanning_configuration {
    scan_on_push = true
  }
}

resource "aws_ecr_lifecycle_policy" "image" {
  for_each   = aws_ecr_repository.image
  repository = each.value.name
  # ECR never lets a lower-priority rule expire an image a higher-priority rule matched: an image production
  # ran (tag release-<sha>, infra/tag_images.sh) is kept by rule 1, whatever rule 2 counts. Only the prod job
  # writes release-* tags, but IAM can't stop the staging role writing one too: at worst that keeps an extra
  # image (rule 1 caps them at 1000), and a release-<sha> on the wrong digest stops that release
  # (infra/tag_images.sh), it is never deployed.
  policy = jsonencode({
    rules = [
      {
        rulePriority = 1
        description  = "keep every image production ran (release-*), up to 1000"
        selection    = { tagStatus = "tagged", tagPrefixList = ["release-"], countType = "imageCountMoreThan", countNumber = 1000 }
        action       = { type = "expire" }
      },
      {
        rulePriority = 2
        description  = "keep the last 50 other images (staging rollbacks)"
        selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 50 }
        action       = { type = "expire" }
      },
    ]
  })
}

# --- GitHub Actions signs in with OIDC: short-lived credentials, only from this repo's environments ---

resource "aws_iam_openid_connect_provider" "github" {
  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
}

data "aws_iam_policy_document" "deploy_trust" {
  for_each = local.deploy_environments
  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]
    principals {
      type        = "Federated"
      identifiers = [aws_iam_openid_connect_provider.github.arn]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:sub"
      values   = ["repo:${var.github_owner}/${var.github_repo}:environment:${each.value}"]
    }
  }
}

resource "aws_iam_role" "deploy" {
  for_each             = local.deploy_environments
  name                 = "workoutiq-${each.key}-deploy"
  assume_role_policy   = data.aws_iam_policy_document.deploy_trust[each.key].json
  max_session_duration = 3600
}

# One account holds both environments (user decision 2026-12-12), so each deploy role reaches only its own:
# its cluster, services, one-off tasks, task-definition list, schedule and roles.
data "aws_iam_policy_document" "deploy" {
  for_each = local.deploy_environments
  statement {
    sid       = "EcrLogin"
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    sid = "ReadImages"
    actions = [
      "ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:DescribeImages", "ecr:GetDownloadUrlForLayer",
    ]
    resources = [for repo in aws_ecr_repository.image : repo.arn]
  }
  # Only staging builds and pushes. Production only adds the release-<sha> tag to an image staging passed
  # (PutImage of an existing manifest: it can't upload layers, but like staging it may write any tag name).
  statement {
    sid = "PushImages"
    actions = each.key == "staging" ? [
      "ecr:InitiateLayerUpload", "ecr:UploadLayerPart", "ecr:CompleteLayerUpload", "ecr:PutImage",
    ] : ["ecr:PutImage"]
    resources = [for repo in aws_ecr_repository.image : repo.arn]
  }
  statement {
    sid       = "ReadTemplates"
    actions   = ["ecs:DescribeTaskDefinition"] # has no resource-level scope
    resources = ["*"]
  }
  statement {
    sid       = "TemplateList"
    actions   = ["ssm:GetParameter"]
    resources = ["arn:aws:ssm:${local.region}:${local.account}:parameter/workoutiq-${each.key}/task-definitions"]
  }
  # RegisterTaskDefinition may have no resource-level scope; a revision must at least carry this
  # environment's tag, and PassRole (below) lets it name this environment's roles only, so a revision one
  # environment registers can never read the other's secrets or buckets. The other environment's families are
  # also denied by name, which takes effect wherever IAM checks the family. Deploys register from their own
  # templates and run only the revisions they registered (infra/deploy.sh).
  statement {
    sid       = "RegisterOwnTaskDefinitions"
    actions   = ["ecs:RegisterTaskDefinition"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/env"
      values   = [each.key]
    }
  }
  statement {
    sid       = "TagOnRegister"
    actions   = ["ecs:TagResource"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "ecs:CreateAction"
      values   = ["RegisterTaskDefinition"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:RequestTag/env"
      values   = [each.key]
    }
  }
  statement {
    sid     = "NotTheOtherEnvironmentsFamilies"
    effect  = "Deny"
    actions = ["ecs:RegisterTaskDefinition", "ecs:RunTask"]
    resources = [
      for other in keys(local.deploy_environments) :
      "arn:aws:ecs:${local.region}:${local.account}:task-definition/workoutiq-${other}-*" if other != each.key
    ]
  }
  statement {
    sid     = "RunOneOffTasks"
    actions = ["ecs:RunTask"]
    resources = [
      for task in ["migrate", "db-roles"] :
      "arn:aws:ecs:${local.region}:${local.account}:task-definition/workoutiq-${each.key}-${task}:*"
    ]
    condition {
      test     = "ArnEquals"
      variable = "ecs:cluster"
      values   = ["arn:aws:ecs:${local.region}:${local.account}:cluster/workoutiq-${each.key}"]
    }
  }
  statement {
    sid     = "UpdateServices"
    actions = ["ecs:DescribeServices", "ecs:UpdateService", "ecs:DescribeTasks"]
    resources = [
      "arn:aws:ecs:${local.region}:${local.account}:service/workoutiq-${each.key}/*",
      "arn:aws:ecs:${local.region}:${local.account}:task/workoutiq-${each.key}/*",
    ]
  }
  statement {
    sid       = "PinTheBackupSchedule"
    actions   = ["scheduler:GetSchedule", "scheduler:UpdateSchedule"]
    resources = ["arn:aws:scheduler:${local.region}:${local.account}:schedule/default/workoutiq-${each.key}-weekly-backup"]
  }
  statement {
    sid       = "HandRolesToTasks"
    actions   = ["iam:PassRole"]
    resources = ["arn:aws:iam::${local.account}:role/workoutiq-${each.key}-*"]
    condition {
      test     = "StringEquals"
      variable = "iam:PassedToService"
      values   = ["ecs-tasks.amazonaws.com", "scheduler.amazonaws.com"]
    }
  }
}

resource "aws_iam_role_policy" "deploy" {
  for_each = local.deploy_environments
  name     = "deploy"
  role     = aws_iam_role.deploy[each.key].id
  policy   = data.aws_iam_policy_document.deploy[each.key].json
}

# --- billing: an email at 80 % of the monthly budget and when the month's forecast passes it ---

resource "aws_budgets_budget" "monthly" {
  name         = "workoutiq-monthly"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.billing_email]
  }
  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.billing_email]
  }
}
