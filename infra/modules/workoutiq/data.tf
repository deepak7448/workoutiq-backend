# PostgreSQL 16 (RDS) and two Redis (ElastiCache): `main` for sessions, rate limits and the job queues (never
# evicts), `cache` for catalogue responses (evicts least-recently-used; ARCHITECTURE §19).

resource "aws_db_subnet_group" "main" {
  name       = local.name
  subnet_ids = aws_subnet.private[*].id
}

resource "aws_db_parameter_group" "main" {
  name   = local.name
  family = "postgres16"
  parameter {
    name  = "rds.force_ssl"
    value = "1"
  }
  # Logged statements never carry their values (emails, weights, heart rates).
  parameter {
    name  = "log_parameter_max_length"
    value = "0"
  }
  parameter {
    name  = "log_parameter_max_length_on_error"
    value = "0"
  }
}

resource "aws_db_instance" "main" {
  identifier                  = local.name
  engine                      = "postgres"
  engine_version              = "16"
  instance_class              = var.db_instance_class
  allocated_storage           = var.db_allocated_gb
  max_allocated_storage       = var.db_allocated_gb * 4
  storage_type                = "gp3"
  storage_encrypted           = true
  db_name                     = "workoutiq"
  username                    = "wiq_admin"
  manage_master_user_password = true # RDS keeps it in Secrets Manager; only the roles task reads it
  db_subnet_group_name        = aws_db_subnet_group.main.name
  vpc_security_group_ids      = [aws_security_group.db.id]
  parameter_group_name        = aws_db_parameter_group.main.name
  publicly_accessible         = false
  multi_az                    = var.db_multi_az
  # Daily backups and point-in-time recovery for 14 days (DECISIONS D-9), at 01:30 IST.
  backup_retention_period    = 14
  backup_window              = "20:00-20:30"
  maintenance_window         = "sun:21:00-sun:21:30"
  copy_tags_to_snapshot      = true
  auto_minor_version_upgrade = true
  deletion_protection        = var.deletion_protection
  # Deleting the instance leaves one manual snapshot, `<name>-final`. Manual snapshots never expire: it holds
  # everyone's data, so delete it by hand once it is no longer needed (docs/DEPLOY.md "Day to day"); a later
  # delete with the same name fails until it is gone.
  skip_final_snapshot       = false
  final_snapshot_identifier = "${local.name}-final"
  # No database logs to CloudWatch: an error's DETAIL line holds row values.
}

resource "aws_elasticache_subnet_group" "main" {
  name       = local.name
  subnet_ids = aws_subnet.private[*].id
}

locals {
  redis = {
    main  = "noeviction"  # a full Redis refuses writes instead of dropping sessions or jobs
    cache = "allkeys-lru" # the catalogue cache drops its oldest entries
  }
}

resource "aws_elasticache_parameter_group" "redis" {
  for_each = local.redis
  name     = "${local.name}-${each.key}"
  family   = "redis7"
  parameter {
    name  = "maxmemory-policy"
    value = each.value
  }
}

resource "random_password" "redis" {
  for_each = local.redis
  length   = 40
  special  = false
}

resource "aws_elasticache_replication_group" "redis" {
  for_each                   = local.redis
  replication_group_id       = "${local.name}-${each.key}"
  description                = "workoutiq ${var.env} ${each.key}"
  engine                     = "redis"
  engine_version             = "7.1"
  node_type                  = var.redis_node_type
  num_cache_clusters         = 1 + var.redis_replicas
  automatic_failover_enabled = var.redis_replicas > 0
  parameter_group_name       = aws_elasticache_parameter_group.redis[each.key].name
  subnet_group_name          = aws_elasticache_subnet_group.main.name
  security_group_ids         = [aws_security_group.redis.id]
  port                       = 6379
  at_rest_encryption_enabled = true
  transit_encryption_enabled = true
  auth_token                 = random_password.redis[each.key].result
  snapshot_retention_limit   = 0 # nothing in Redis is the only copy of anything
}
