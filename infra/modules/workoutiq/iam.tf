# Least privilege: each task gets only what it uses. The encoder has no task role and an execution role that
# can't read any secret.

data "aws_iam_policy_document" "ecs_tasks_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
  }
}

# Execution roles: what ECS itself uses to start a task (pull the image, write logs, read its secrets).
resource "aws_iam_role" "execution" {
  for_each           = toset(["secrets", "plain"])
  name               = "${local.name}-exec-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_trust.json
}

resource "aws_iam_role_policy_attachment" "execution" {
  for_each   = aws_iam_role.execution
  role       = each.value.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy"
}

resource "aws_iam_role_policy" "read_secrets" {
  name = "read-secrets"
  role = aws_iam_role.execution["secrets"].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect   = "Allow"
      Action   = "secretsmanager:GetSecretValue"
      Resource = [local.generated, local.provided, local.rds_admin]
    }]
  })
}

# Task roles: what the code may do in AWS.
resource "aws_iam_role" "task" {
  for_each           = toset(["app", "backup"])
  name               = "${local.name}-task-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_trust.json
}

resource "aws_iam_role_policy" "app_storage" {
  name = "storage"
  role = aws_iam_role.task["app"].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"]
        Resource = ["${aws_s3_bucket.bucket["private"].arn}/*", "${aws_s3_bucket.bucket["media"].arn}/*"]
      },
      {
        Effect   = "Allow"
        Action   = "s3:ListBucket" # account purges delete everything under users/<id>/
        Resource = [aws_s3_bucket.bucket["private"].arn, aws_s3_bucket.bucket["media"].arn]
      },
    ]
  })
}

resource "aws_iam_role_policy" "backup_put" {
  name = "write-backups"
  role = aws_iam_role.task["backup"].id
  policy = jsonencode({
    Version = "2012-10-17"
    # scripts/backup.sh uploads to incoming/, reads the dump back in full, then moves it to weekly/.
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:AbortMultipartUpload", "s3:GetObject", "s3:DeleteObject"]
        Resource = "${aws_s3_bucket.bucket["backups"].arn}/incoming/*"
      },
      {
        Effect   = "Allow"
        Action   = ["s3:PutObject", "s3:AbortMultipartUpload"]
        Resource = "${aws_s3_bucket.bucket["backups"].arn}/weekly/*"
      },
    ]
  })
}
