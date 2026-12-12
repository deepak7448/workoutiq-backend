# workoutIQ staging (DECISIONS D-1: AWS Mumbai). docs/DEPLOY.md has the steps; never apply with real data
# before reading them.

terraform {
  required_version = ">= 1.10"
  required_providers {
    aws    = { source = "hashicorp/aws", version = "~> 6.0" }
    random = { source = "hashicorp/random", version = "~> 3.6" }
  }
  backend "s3" {
    key = "workoutiq/staging.tfstate"
  }
}

provider "aws" {
  region = "ap-south-1"
  default_tags {
    tags = { app = "workoutiq", env = "staging", managed_by = "opentofu" }
  }
}

# CloudFront's certificate lives in us-east-1 (the module's storage.tf).
provider "aws" {
  alias  = "us_east_1"
  region = "us-east-1"
  default_tags {
    tags = { app = "workoutiq", env = "staging", managed_by = "opentofu" }
  }
}

module "workoutiq" {
  source = "../../modules/workoutiq"
  providers = {
    aws           = aws
    aws.us_east_1 = aws.us_east_1
  }
  env    = "staging"

  api_domain           = var.api_domain
  media_domain         = var.media_domain
  admin_origin         = var.admin_origin
  app_public_url       = var.app_public_url
  smtp_host            = var.smtp_host
  smtp_from            = var.smtp_from
  alarm_email          = var.alarm_email
  provided_secret_keys = var.provided_secret_keys
  extra_environment    = var.extra_environment

  # Small: staging never holds real people.
  vpc_cidr            = "10.20.0.0/16"
  db_instance_class   = "db.t4g.micro"
  db_allocated_gb     = 20
  db_multi_az         = false
  redis_node_type     = "cache.t4g.micro"
  redis_replicas      = 0
  api_count           = 1
  api_cpu             = 512
  api_memory          = 1024
  deletion_protection = false
}
