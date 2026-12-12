# Logs: JSON lines (ARCHITECTURE §13) in CloudWatch for 30 days, plus a copy streamed to the logs bucket,
# kept 1 year in Glacier (user decision 2026-12-12). Metrics come from the log lines themselves (metric
# filters), so the app needs no metrics client. Alarms email var.alarm_email.

locals {
  namespace = "workoutiq/${var.env}"
  # Metric name => log group, pattern and the value it counts.
  metrics = {
    Requests       = { group = "api", pattern = "{ $.event = \"request\" && $.route != \"/readyz\" }", value = "1", unit = "Count" }
    LatencyMs      = { group = "api", pattern = "{ $.event = \"request\" && $.route != \"/readyz\" }", value = "$.duration_ms", unit = "Milliseconds" }
    Errors5xx      = { group = "api", pattern = "{ $.event = \"request\" && $.status >= 500 }", value = "1", unit = "Count" }
    CoachTokensIn  = { group = "api", pattern = "{ $.event = \"coach_answer\" }", value = "$.tokens_in", unit = "Count" }
    CoachTokensOut = { group = "api", pattern = "{ $.event = \"coach_answer\" }", value = "$.tokens_out", unit = "Count" }
    # Every minute from the worker's `report_queue_depth`.
    QueueDepthDefault = { group = "worker", pattern = "{ $.event = \"queue_depth\" }", value = "$.default", unit = "Count" }
    QueueDepthEmail   = { group = "worker", pattern = "{ $.event = \"queue_depth\" }", value = "$.email", unit = "Count" }
    QueueDepthVideo   = { group = "worker", pattern = "{ $.event = \"queue_depth\" }", value = "$.video", unit = "Count" }
    # From /readyz (app/main.py): the running code and the database schema are at different migrations.
    MigrationsNotAtHead = { group = "api", pattern = "{ $.event = \"migrations_not_at_head\" }", value = "1", unit = "Count" }
    # scripts/backup.sh prints it (plain text) once a dump read back in full is in weekly/.
    BackupsSaved = { group = "backup", pattern = "\"backup: saved\"", value = "1", unit = "Count" }
  }
  # Queue => jobs waiting for 15 minutes that mean it is stuck.
  stuck_queues = { Default = 100, Email = 50, Video = 10 }
  lb_dimensions = {
    LoadBalancer = aws_lb.api.arn_suffix
    TargetGroup  = aws_lb_target_group.api.arn_suffix
  }
}

resource "aws_sns_topic" "alarms" {
  name = "${local.name}-alarms"
}

# CloudWatch alarms publish as themselves; EventBridge (the failed-backup rule, ecs.tf) needs this.
resource "aws_sns_topic_policy" "alarms" {
  arn = aws_sns_topic.alarms.arn
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "AccountAlarms"
        Effect    = "Allow"
        Principal = { AWS = "*" }
        Action    = "sns:Publish"
        Resource  = aws_sns_topic.alarms.arn
        Condition = { StringEquals = { "AWS:SourceOwner" = local.account } }
      },
      {
        Sid       = "FailedBackups"
        Effect    = "Allow"
        Principal = { Service = "events.amazonaws.com" }
        Action    = "sns:Publish"
        Resource  = aws_sns_topic.alarms.arn
        Condition = { ArnEquals = { "aws:SourceArn" = aws_cloudwatch_event_rule.backup_failed.arn } }
      },
    ]
  })
}

resource "aws_sns_topic_subscription" "alarms" {
  topic_arn = aws_sns_topic.alarms.arn
  protocol  = "email"
  endpoint  = var.alarm_email
}

resource "aws_cloudwatch_log_metric_filter" "metric" {
  for_each       = local.metrics
  name           = each.key
  log_group_name = aws_cloudwatch_log_group.task[each.value.group].name
  pattern        = each.value.pattern
  metric_transformation {
    name      = each.key
    namespace = local.namespace
    value     = each.value.value
    unit      = each.value.unit
  }
}

# --- alarms ---

resource "aws_cloudwatch_metric_alarm" "error_rate" {
  alarm_name          = "${local.name}-5xx-rate"
  alarm_description   = "More than 5 % of API answers were 5xx for 10 minutes"
  comparison_operator = "GreaterThanThreshold"
  threshold           = 5
  evaluation_periods  = 2
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
  metric_query {
    id          = "rate"
    expression  = "IF(requests > 0, 100 * errors / requests, 0)"
    label       = "5xx %"
    return_data = true
  }
  metric_query {
    id = "errors"
    metric {
      namespace   = "AWS/ApplicationELB"
      metric_name = "HTTPCode_Target_5XX_Count"
      dimensions  = local.lb_dimensions
      period      = 300
      stat        = "Sum"
    }
  }
  metric_query {
    id = "requests"
    metric {
      namespace   = "AWS/ApplicationELB"
      metric_name = "RequestCount"
      dimensions  = local.lb_dimensions
      period      = 300
      stat        = "Sum"
    }
  }
}

resource "aws_cloudwatch_metric_alarm" "readiness" {
  for_each = {
    unhealthy = { metric = "UnHealthyHostCount", operator = "GreaterThanThreshold", threshold = 0 }
    none_up   = { metric = "HealthyHostCount", operator = "LessThanThreshold", threshold = 1 }
  }
  alarm_name          = "${local.name}-readiness-${each.key}"
  alarm_description   = "/readyz failing (database or Redis out of reach) for 5 minutes"
  namespace           = "AWS/ApplicationELB"
  metric_name         = each.value.metric
  dimensions          = local.lb_dimensions
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 5
  comparison_operator = each.value.operator
  threshold           = each.value.threshold
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
}

# Not a health check (old tasks serve a newer schema during every deploy and after a rollback, by design), but
# a deploy that never finished or a rollback nobody followed up on shows here after 15 minutes.
resource "aws_cloudwatch_metric_alarm" "migrations_differ" {
  alarm_name          = "${local.name}-migrations-differ"
  alarm_description   = "The API's code and the database schema have been at different migrations for 15 minutes: finish the deploy, or roll forward"
  namespace           = local.namespace
  metric_name         = "MigrationsNotAtHead"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 3
  comparison_operator = "GreaterThanThreshold"
  threshold           = 0
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
}

resource "aws_cloudwatch_metric_alarm" "queue_stuck" {
  for_each            = local.stuck_queues
  alarm_name          = "${local.name}-queue-stuck-${lower(each.key)}"
  alarm_description   = "Jobs waiting on the ${lower(each.key)} queue for 15 minutes (or, for the default queue, no report from the worker)"
  namespace           = local.namespace
  metric_name         = "QueueDepth${each.key}"
  statistic           = "Minimum"
  period              = 60
  evaluation_periods  = 15
  comparison_operator = "GreaterThanThreshold"
  threshold           = each.value
  # The default worker writes the report: no report means that worker is down.
  treat_missing_data = each.key == "Default" ? "breaching" : "notBreaching"
  alarm_actions      = [aws_sns_topic.alarms.arn]
  ok_actions         = [aws_sns_topic.alarms.arn]
}

# Catches what the failed-backup rule (ecs.tf) can't: a schedule disabled, deleted or never firing. CloudWatch
# looks back 7 days at most, so: 7 whole UTC days without a saved dump, i.e. about a day after a missed
# Saturday, at most 8 days after the last dump.
resource "aws_cloudwatch_metric_alarm" "no_backup" {
  alarm_name          = "${local.name}-no-backup-for-a-week"
  alarm_description   = "No weekly database dump was saved for 7 whole days: check the backup schedule and task"
  namespace           = local.namespace
  metric_name         = "BackupsSaved"
  statistic           = "Sum"
  period              = 86400
  evaluation_periods  = 7
  comparison_operator = "LessThanThreshold"
  threshold           = 1
  treat_missing_data  = "breaching"
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
}

resource "aws_cloudwatch_metric_alarm" "db_storage" {
  alarm_name          = "${local.name}-db-storage-80"
  alarm_description   = "The database has used 80 % of its first storage size (it grows up to 4x on its own)"
  namespace           = "AWS/RDS"
  metric_name         = "FreeStorageSpace"
  dimensions          = { DBInstanceIdentifier = aws_db_instance.main.identifier }
  statistic           = "Minimum"
  period              = 300
  evaluation_periods  = 2
  comparison_operator = "LessThanThreshold"
  threshold           = var.db_allocated_gb * 0.2 * 1024 * 1024 * 1024
  alarm_actions       = [aws_sns_topic.alarms.arn]
  ok_actions          = [aws_sns_topic.alarms.arn]
}

# --- one dashboard: request rate, p95, errors, queues, coach tokens ---

resource "aws_cloudwatch_dashboard" "main" {
  dashboard_name = local.name
  dashboard_body = jsonencode({
    widgets = [for index, widget in [
      { title = "Requests / min", metrics = [[local.namespace, "Requests", { stat = "Sum", period = 60 }]] },
      { title = "Latency p50 / p95 (ms)", metrics = [
        [local.namespace, "LatencyMs", { stat = "p50", period = 60 }],
        [local.namespace, "LatencyMs", { stat = "p95", period = 60 }],
      ] },
      { title = "5xx / min", metrics = [[local.namespace, "Errors5xx", { stat = "Sum", period = 60 }]] },
      { title = "Jobs waiting", metrics = [for queue in keys(local.stuck_queues) : [local.namespace, "QueueDepth${queue}", { stat = "Maximum", period = 60 }]] },
      { title = "Coach tokens / hour", metrics = [
        [local.namespace, "CoachTokensIn", { stat = "Sum", period = 3600 }],
        [local.namespace, "CoachTokensOut", { stat = "Sum", period = 3600 }],
      ] },
      { title = "Database free storage (bytes)", metrics = [["AWS/RDS", "FreeStorageSpace", "DBInstanceIdentifier", aws_db_instance.main.identifier]] },
      ] : {
      type   = "metric"
      x      = (index % 2) * 12
      y      = floor(index / 2) * 6
      width  = 12
      height = 6
      properties = {
        title   = widget.title
        metrics = widget.metrics
        region  = local.region
        view    = "timeSeries"
      }
    }]
  })
}

# --- the 1-year archive copy: every log group streams to S3 through Firehose ---

data "aws_iam_policy_document" "firehose_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["firehose.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "firehose" {
  name               = "${local.name}-firehose"
  assume_role_policy = data.aws_iam_policy_document.firehose_trust.json
}

resource "aws_iam_role_policy" "firehose" {
  name = "write-archive"
  role = aws_iam_role.firehose.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["s3:PutObject", "s3:AbortMultipartUpload", "s3:GetBucketLocation", "s3:ListBucket"]
      Resource = [aws_s3_bucket.bucket["logs"].arn, "${aws_s3_bucket.bucket["logs"].arn}/*"]
    }]
  })
}

resource "aws_kinesis_firehose_delivery_stream" "logs" {
  name        = "${local.name}-logs"
  destination = "extended_s3"
  depends_on  = [aws_iam_role_policy.firehose] # it checks it can write to the bucket when it is created
  extended_s3_configuration {
    role_arn            = aws_iam_role.firehose.arn
    bucket_arn          = aws_s3_bucket.bucket["logs"].arn
    prefix              = "logs/"
    error_output_prefix = "errors/"
    buffering_size      = 5
    buffering_interval  = 300
    compression_format  = "UNCOMPRESSED" # CloudWatch already sends gzip
  }
}

data "aws_iam_policy_document" "logs_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["logs.${local.region}.amazonaws.com"]
    }
    condition {
      test     = "StringLike"
      variable = "aws:SourceArn"
      values   = ["arn:aws:logs:${local.region}:${local.account}:*"]
    }
  }
}

resource "aws_iam_role" "logs_to_firehose" {
  name               = "${local.name}-logs-to-firehose"
  assume_role_policy = data.aws_iam_policy_document.logs_trust.json
}

resource "aws_iam_role_policy" "logs_to_firehose" {
  name = "put-records"
  role = aws_iam_role.logs_to_firehose.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = ["firehose:PutRecord", "firehose:PutRecordBatch"]
      Resource = aws_kinesis_firehose_delivery_stream.logs.arn
    }]
  })
}

resource "aws_cloudwatch_log_subscription_filter" "archive" {
  for_each        = aws_cloudwatch_log_group.task
  name            = "archive"
  log_group_name  = each.value.name
  filter_pattern  = ""
  destination_arn = aws_kinesis_firehose_delivery_stream.logs.arn
  role_arn        = aws_iam_role.logs_to_firehose.arn
  depends_on      = [aws_iam_role_policy.logs_to_firehose]
}
