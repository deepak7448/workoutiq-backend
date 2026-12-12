# Security groups: who may talk to whom. Rules are separate resources so groups can refer to each other.

resource "aws_security_group" "alb" {
  name   = "${local.name}-alb"
  vpc_id = aws_vpc.main.id
}

resource "aws_security_group" "api" {
  name   = "${local.name}-api"
  vpc_id = aws_vpc.main.id
}

resource "aws_security_group" "worker" {
  name   = "${local.name}-worker"
  vpc_id = aws_vpc.main.id
}

# The video worker alone, so only it can reach the encoder.
resource "aws_security_group" "video_worker" {
  name   = "${local.name}-video-worker"
  vpc_id = aws_vpc.main.id
}

resource "aws_security_group" "encoder" {
  name   = "${local.name}-encoder"
  vpc_id = aws_vpc.main.id
}

resource "aws_security_group" "endpoints" {
  name   = "${local.name}-endpoints"
  vpc_id = aws_vpc.main.id
}

resource "aws_security_group" "db" {
  name   = "${local.name}-db"
  vpc_id = aws_vpc.main.id
}

resource "aws_security_group" "redis" {
  name   = "${local.name}-redis"
  vpc_id = aws_vpc.main.id
}

locals {
  # Everything that runs app code and uses the database and Redis.
  app_groups = {
    api          = aws_security_group.api.id
    worker       = aws_security_group.worker.id
    video_worker = aws_security_group.video_worker.id
  }
}

# The load balancer: HTTPS (and HTTP, redirected) from anywhere, to the API only.
resource "aws_vpc_security_group_ingress_rule" "alb_in" {
  for_each          = toset(["80", "443"])
  security_group_id = aws_security_group.alb.id
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "tcp"
  from_port         = tonumber(each.key)
  to_port           = tonumber(each.key)
}

resource "aws_vpc_security_group_egress_rule" "alb_to_api" {
  security_group_id            = aws_security_group.alb.id
  referenced_security_group_id = aws_security_group.api.id
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
}

resource "aws_vpc_security_group_ingress_rule" "api_from_alb" {
  security_group_id            = aws_security_group.api.id
  referenced_security_group_id = aws_security_group.alb.id
  ip_protocol                  = "tcp"
  from_port                    = 8000
  to_port                      = 8000
}

# The API and workers go out through NAT (AI provider, stores, SMTP, Sentry) and to the database and Redis.
resource "aws_vpc_security_group_egress_rule" "app_out" {
  for_each          = local.app_groups
  security_group_id = each.value
  cidr_ipv4         = "0.0.0.0/0"
  ip_protocol       = "-1"
}

# The encoder: the video worker in (no other worker), and out only to the VPC endpoints and S3 (to pull its
# image and write its logs; the S3 endpoint's policy narrows that to our buckets and ECR's layers). It holds no
# secret and no AWS role.
resource "aws_vpc_security_group_ingress_rule" "encoder_from_video_worker" {
  security_group_id            = aws_security_group.encoder.id
  referenced_security_group_id = aws_security_group.video_worker.id
  ip_protocol                  = "tcp"
  from_port                    = 8080
  to_port                      = 8080
}

resource "aws_vpc_security_group_egress_rule" "encoder_to_endpoints" {
  security_group_id            = aws_security_group.encoder.id
  referenced_security_group_id = aws_security_group.endpoints.id
  ip_protocol                  = "tcp"
  from_port                    = 443
  to_port                      = 443
}

resource "aws_vpc_security_group_egress_rule" "encoder_to_s3" {
  security_group_id = aws_security_group.encoder.id
  prefix_list_id    = data.aws_ec2_managed_prefix_list.s3.id
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

resource "aws_vpc_security_group_ingress_rule" "endpoints_from_vpc" {
  security_group_id = aws_security_group.endpoints.id
  cidr_ipv4         = var.vpc_cidr
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
}

# The database and Redis: from the API and workers only.
resource "aws_vpc_security_group_ingress_rule" "db_in" {
  for_each                     = local.app_groups
  security_group_id            = aws_security_group.db.id
  referenced_security_group_id = each.value
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
}

resource "aws_vpc_security_group_ingress_rule" "redis_in" {
  for_each                     = local.app_groups
  security_group_id            = aws_security_group.redis.id
  referenced_security_group_id = each.value
  ip_protocol                  = "tcp"
  from_port                    = 6379
  to_port                      = 6379
}
