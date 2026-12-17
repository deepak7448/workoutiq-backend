# ECS Fargate: five long-running services from two images, plus one-off tasks (migrations, database roles,
# the weekly backup). The task definitions here are the templates: each deploy (infra/deploy.sh) registers a
# copy of exactly these revisions (listed in the SSM parameter below) with the image digest it deploys, and
# points the services and the backup schedule at those copies. The services and the schedule ignore that
# change, so an apply never rolls an image back; a changed template takes effect at the next deploy.

data "aws_ecr_repository" "image" {
  for_each = toset(["api", "worker", "backup"])
  name     = "workoutiq-${each.key}"
}

resource "aws_ecs_cluster" "main" {
  name = local.name
}

resource "aws_service_discovery_private_dns_namespace" "internal" {
  name = "${local.name}.internal"
  vpc  = aws_vpc.main.id
}

resource "aws_service_discovery_service" "encoder" {
  name = "encoder"
  dns_config {
    namespace_id   = aws_service_discovery_private_dns_namespace.internal.id
    routing_policy = "MULTIVALUE"
    dns_records {
      type = "A"
      ttl  = 10
    }
  }
}

locals {
  image = { for name, repo in data.aws_ecr_repository.image : name => "${repo.repository_url}:${var.image_tag}" }

  app_environment = [for name, value in merge({
    ENV                 = var.env
    LOG_LEVEL           = "info"
    ADMIN_ORIGIN        = var.admin_origin
    ALLOWED_HOSTS       = jsonencode([var.api_domain])
    APP_PUBLIC_URL      = var.app_public_url
    EMAIL_BACKEND       = "smtp"
    SMTP_HOST           = var.smtp_host
    SMTP_FROM           = var.smtp_from
    S3_REGION           = local.region
    S3_PRIVATE_BUCKET   = aws_s3_bucket.bucket["private"].id
    VIDEO_ENCODER_URL   = "http://encoder.${aws_service_discovery_private_dns_namespace.internal.name}:8080"
    # X-Forwarded-For is trusted only from the load balancer, whose nodes live in the public subnets.
    FORWARDED_ALLOW_IPS = join(",", aws_subnet.public[*].cidr_block)
  }, var.extra_environment) : { name = name, value = value } if value != ""]

  # Long-running services. stop_timeout: seconds between SIGTERM and SIGKILL (120 is Fargate's maximum).
  services = {
    api = {
      image = local.image["api"], command = null, cpu = var.api_cpu, memory = var.api_memory
      count = var.api_count, port = 8000, stop_timeout = 30, subnets = aws_subnet.private[*].id
      security_group = aws_security_group.api.id, secrets = local.app_secrets, task_role = "app"
    }
    worker = {
      image = local.image["worker"], command = ["arq", "app.worker.main.WorkerSettings"], cpu = 512
      memory = 1024, count = 1, port = null, stop_timeout = 60, subnets = aws_subnet.private[*].id
      security_group = aws_security_group.worker.id, secrets = local.app_secrets, task_role = "app"
    }
    email-worker = { # sends email only: no storage
      image = local.image["worker"], command = ["arq", "app.worker.main.EmailWorkerSettings"], cpu = 256
      memory = 512, count = 1, port = null, stop_timeout = 30, subnets = aws_subnet.private[*].id
      security_group = aws_security_group.worker.id, secrets = local.app_secrets, task_role = null
    }
    # Hands each video to the encoder and keeps the clean copy (up to 100 MB each way in memory).
    # VIDEO_STOP_GRACE_S in app/worker/main.py: arq lets a running encode finish for 110 s.
    video-worker = {
      image = local.image["worker"], command = ["arq", "app.worker.main.VideoWorkerSettings"], cpu = 256
      memory = 1024, count = 1, port = null, stop_timeout = 120, subnets = aws_subnet.private[*].id
      security_group = aws_security_group.video_worker.id, secrets = local.app_secrets, task_role = "app"
    }
    # ffprobe + ffmpeg on untrusted files: no secrets, no AWS role, no route to the internet (ARCHITECTURE §11a
    # step 8; network.tf).
    encoder = {
      image   = local.image["worker"]
      command = ["uvicorn", "app.encoder:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log"]
      cpu     = 2048, memory = 4096, count = 1, port = 8080, stop_timeout = 120
      subnets = aws_subnet.isolated[*].id, security_group = aws_security_group.encoder.id, secrets = []
      task_role = null
    }
  }

  # One-off tasks, run by the deploy (migrate), once by hand (db-roles) or weekly (backup).
  tasks = {
    migrate = {
      # The app's role: the restore runbook runs scripts.after_restore from this task, and its purge deletes
      # files.
      image = local.image["api"], cpu = 512, memory = 1024, secrets = local.owner_secrets, task_role = "app"
      # The schema, the app role's rights on any new table, then the catalogue from the seed files.
      command = ["sh", "-c", "alembic upgrade head && python -m scripts.db_roles grant && python -m app.seed"]
      environment = local.app_environment
    }
    db-roles = {
      image = local.image["api"], cpu = 256, memory = 512, secrets = local.roles_secrets, task_role = null
      command = ["python", "-m", "scripts.db_roles", "create"] # checks the server's certificate (verify-full)
      environment = [
        { name = "DB_HOST", value = local.db_host },
        { name = "DB_NAME", value = "workoutiq" },
      ]
    }
    # pg_dump as the read-only backup role; libpq reads the connection from PG* variables, so the password is
    # never on a command line.
    backup = {
      image   = local.image["backup"], cpu = 512, memory = 1024, task_role = "backup", command = null
      secrets = [{ name = "PGPASSWORD", valueFrom = "${local.generated}:DB_BACKUP_PASSWORD::" }]
      environment = [
        { name = "PGHOST", value = local.db_host },
        { name = "PGDATABASE", value = "workoutiq" },
        { name = "PGUSER", value = "workoutiq_backup" },
        { name = "PGSSLMODE", value = "verify-full" },
        { name = "BACKUP_BUCKET", value = aws_s3_bucket.bucket["backups"].id },
      ]
    }
  }

  log_groups = toset(concat(keys(local.services), keys(local.tasks)))
}

resource "aws_cloudwatch_log_group" "task" {
  for_each          = local.log_groups
  name              = "/ecs/${local.name}/${each.key}"
  retention_in_days = 30 # searchable for 30 days; the 1-year archive copy is in S3 (observability.tf)
}

resource "aws_ecs_task_definition" "service" {
  for_each                 = local.services
  family                   = "${local.name}-${each.key}"
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  cpu                      = each.value.cpu
  memory                   = each.value.memory
  execution_role_arn       = aws_iam_role.execution[length(each.value.secrets) > 0 ? "secrets" : "plain"].arn
  task_role_arn            = each.value.task_role == null ? null : aws_iam_role.task[each.value.task_role].arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
  # Only the encoder's root file system is read-only; its temp files go to this scratch volume.
  dynamic "volume" {
    for_each = each.key == "encoder" ? [1] : []
    content {
      name = "tmp"
    }
  }
  # Null keys left out: no `command` = the image's own CMD.
  container_definitions = jsonencode([{ for key, value in {
    name                   = each.key
    image                  = each.value.image
    essential              = true
    command                = each.value.command
    portMappings           = each.value.port == null ? [] : [{ containerPort = each.value.port, protocol = "tcp" }]
    environment            = each.key == "encoder" ? [] : local.app_environment
    secrets                = each.value.secrets
    stopTimeout            = each.value.stop_timeout
    readonlyRootFilesystem = each.key == "encoder"
    mountPoints            = each.key == "encoder" ? [{ sourceVolume = "tmp", containerPath = "/tmp" }] : []
    linuxParameters        = { initProcessEnabled = true, capabilities = { drop = ["ALL"] } }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.task[each.key].name
        awslogs-region        = local.region
        awslogs-stream-prefix = each.key
      }
    }
  } : key => value if value != null }])
}

resource "aws_ecs_task_definition" "task" {
  for_each                 = local.tasks
  family                   = "${local.name}-${each.key}"
  network_mode             = "awsvpc"
  requires_compatibilities = ["FARGATE"]
  cpu                      = each.value.cpu
  memory                   = each.value.memory
  execution_role_arn       = aws_iam_role.execution["secrets"].arn
  task_role_arn            = each.value.task_role == null ? null : aws_iam_role.task[each.value.task_role].arn
  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }
  container_definitions = jsonencode([{ for key, value in {
    name            = each.key
    image           = each.value.image
    essential       = true
    command         = each.value.command
    environment     = each.value.environment
    secrets         = each.value.secrets
    linuxParameters = { initProcessEnabled = true, capabilities = { drop = ["ALL"] } }
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.task[each.key].name
        awslogs-region        = local.region
        awslogs-stream-prefix = each.key
      }
    }
  } : key => value if value != null }])
}

# The template revisions infra/deploy.sh copies (and nothing else): name => task definition ARN. Only an apply
# writes it; the deploy roles can only read their own environment's.
resource "aws_ssm_parameter" "task_definitions" {
  name = "/${local.name}/task-definitions"
  type = "String"
  value = jsonencode(merge(
    { for name, definition in aws_ecs_task_definition.service : name => definition.arn },
    { for name, definition in aws_ecs_task_definition.task : name => definition.arn },
  ))
}

resource "aws_ecs_service" "service" {
  for_each               = local.services
  name                   = each.key
  cluster                = aws_ecs_cluster.main.id
  task_definition        = aws_ecs_task_definition.service[each.key].arn
  desired_count          = each.value.count
  launch_type            = "FARGATE"
  propagate_tags         = "SERVICE"
  enable_execute_command = false
  network_configuration {
    subnets          = each.value.subnets
    security_groups  = [each.value.security_group]
    assign_public_ip = false
  }
  deployment_circuit_breaker {
    enable   = true
    rollback = true
  }
  dynamic "load_balancer" {
    for_each = each.key == "api" ? [1] : []
    content {
      target_group_arn = aws_lb_target_group.api.arn
      container_name   = "api"
      container_port   = 8000
    }
  }
  dynamic "service_registries" {
    for_each = each.key == "encoder" ? [1] : []
    content {
      registry_arn = aws_service_discovery_service.encoder.arn
    }
  }
  lifecycle {
    ignore_changes = [task_definition] # set by each deploy
  }
}

# --- the weekly backup: Saturdays 03:30 IST ---

data "aws_iam_policy_document" "scheduler_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["scheduler.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "scheduler" {
  name               = "${local.name}-scheduler"
  assume_role_policy = data.aws_iam_policy_document.scheduler_trust.json
}

resource "aws_iam_role_policy" "scheduler" {
  name = "run-backup"
  role = aws_iam_role.scheduler.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect    = "Allow"
        Action    = "ecs:RunTask"
        Resource  = "arn:aws:ecs:${local.region}:${local.account}:task-definition/${local.name}-backup:*"
        Condition = { ArnEquals = { "ecs:cluster" = aws_ecs_cluster.main.arn } }
      },
      {
        Effect   = "Allow"
        Action   = "iam:PassRole"
        Resource = [aws_iam_role.execution["secrets"].arn, aws_iam_role.task["backup"].arn]
      },
    ]
  })
}

resource "aws_scheduler_schedule" "backup" {
  name                         = "${local.name}-weekly-backup"
  schedule_expression          = "cron(0 22 ? * FRI *)" # UTC: Saturday 03:30 in India
  schedule_expression_timezone = "UTC"
  flexible_time_window {
    mode = "OFF"
  }
  target {
    # A pinned revision: the template until the first deploy, then the one each deploy registered (deploy.sh
    # updates it; ignored below), never "the latest revision".
    arn      = aws_ecs_cluster.main.arn
    role_arn = aws_iam_role.scheduler.arn
    ecs_parameters {
      task_definition_arn = aws_ecs_task_definition.task["backup"].arn
      launch_type         = "FARGATE"
      network_configuration {
        subnets          = aws_subnet.private[*].id
        security_groups  = [aws_security_group.worker.id]
        assign_public_ip = false
      }
    }
  }
  lifecycle {
    ignore_changes = [target[0].ecs_parameters[0].task_definition_arn] # set by each deploy
  }
}

# A backup task that stops with a non-zero exit (pg_dump, the upload or the read-back failed) or never starts
# emails the alarm list, like the other alarms.
resource "aws_cloudwatch_event_rule" "backup_failed" {
  name        = "${local.name}-backup-failed"
  description = "The weekly backup task failed"
  event_pattern = jsonencode({
    source      = ["aws.ecs"]
    detail-type = ["ECS Task State Change"]
    detail = {
      clusterArn = [aws_ecs_cluster.main.arn]
      group      = ["family:${local.name}-backup"]
      lastStatus = ["STOPPED"]
      "$or" = [
        { containers = { exitCode = [{ anything-but = 0 }] } },
        { stopCode = ["TaskFailedToStart"] },
      ]
    }
  })
}

resource "aws_cloudwatch_event_target" "backup_failed" {
  rule      = aws_cloudwatch_event_rule.backup_failed.name
  target_id = "alarms"
  arn       = aws_sns_topic.alarms.arn
}
