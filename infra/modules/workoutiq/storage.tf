# S3 buckets, all private, encrypted, TLS only:
# - private: photos, avatars, data exports, upload staging (ARCHITECTURE §11). Versioned so a mistaken delete
#   can be undone, and old versions expire after 30 days, so a deletion is complete within 30 days (the
#   privacy notice says so). Staging uploads and export zips go after 1 day whatever the app does.
# - media: published exercise media, served through CloudFront only (the 3D body ships in the apps, D-22).
# - backups: the weekly pg_dump, kept 30 days.
# - logs: the 1-year archive copy of the logs (observability.tf).

locals {
  buckets = {
    private = "${local.name}-private-${local.account}"
    media   = "${local.name}-media-${local.account}"
    backups = "${local.name}-backups-${local.account}"
    logs    = "${local.name}-logs-${local.account}"
  }
}

resource "aws_s3_bucket" "bucket" {
  for_each = local.buckets
  bucket   = each.value
}

resource "aws_s3_bucket_public_access_block" "bucket" {
  for_each                = aws_s3_bucket.bucket
  bucket                  = each.value.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_ownership_controls" "bucket" {
  for_each = aws_s3_bucket.bucket
  bucket   = each.value.id
  rule {
    object_ownership = "BucketOwnerEnforced"
  }
}

# The account's AWS-managed KMS key, except for the media bucket: CloudFront can't decrypt with an AWS-managed
# key (its policy can't be changed to let CloudFront in), so published catalogue media, which is public
# anyway, uses S3's own AES-256.
resource "aws_s3_bucket_server_side_encryption_configuration" "bucket" {
  for_each = aws_s3_bucket.bucket
  bucket   = each.value.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = each.key == "media" ? "AES256" : "aws:kms"
    }
    bucket_key_enabled = each.key != "media"
  }
}

resource "aws_s3_bucket_versioning" "bucket" {
  for_each = { private = "Enabled", backups = "Enabled" }
  bucket   = aws_s3_bucket.bucket[each.key].id
  versioning_configuration {
    status = each.value
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "private" {
  bucket     = aws_s3_bucket.bucket["private"].id
  depends_on = [aws_s3_bucket_versioning.bucket]
  rule {
    id     = "old-versions-30-days"
    status = "Enabled"
    filter {}
    noncurrent_version_expiration {
      noncurrent_days = 30
    }
    expiration {
      expired_object_delete_marker = true
    }
    abort_incomplete_multipart_upload {
      days_after_initiation = 1
    }
  }
  dynamic "rule" {
    for_each = toset(["staging/", "exports/"])
    content {
      id     = "${trimsuffix(rule.value, "/")}-1-day"
      status = "Enabled"
      filter {
        prefix = rule.value
      }
      expiration {
        days = 1
      }
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "backups" {
  bucket     = aws_s3_bucket.bucket["backups"].id
  depends_on = [aws_s3_bucket_versioning.bucket]
  rule {
    id     = "weekly-dumps-30-days"
    status = "Enabled"
    filter {}
    expiration {
      days = 30
    }
    noncurrent_version_expiration {
      noncurrent_days = 1
    }
  }
  # A dump that failed its read-back stays in incoming/ (scripts/backup.sh); S3 applies the shorter expiry.
  rule {
    id     = "unchecked-dumps-1-day"
    status = "Enabled"
    filter {
      prefix = "incoming/"
    }
    expiration {
      days = 1
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "logs" {
  bucket = aws_s3_bucket.bucket["logs"].id
  rule {
    id     = "archive-1-year"
    status = "Enabled"
    filter {}
    transition {
      days          = 1
      storage_class = "GLACIER"
    }
    expiration {
      days = 365
    }
  }
}

# The admin uploads exercise media from the browser with presigned PUTs; phones need no CORS.
resource "aws_s3_bucket_cors_configuration" "private" {
  bucket = aws_s3_bucket.bucket["private"].id
  cors_rule {
    allowed_origins = [var.admin_origin]
    allowed_methods = ["PUT", "GET"]
    allowed_headers = ["*"]
    max_age_seconds = 3000
  }
}

data "aws_iam_policy_document" "bucket" {
  for_each = local.buckets
  statement {
    sid       = "TlsOnly"
    effect    = "Deny"
    actions   = ["s3:*"]
    resources = ["arn:aws:s3:::${each.value}", "arn:aws:s3:::${each.value}/*"]
    principals {
      type        = "*"
      identifiers = ["*"]
    }
    condition {
      test     = "Bool"
      variable = "aws:SecureTransport"
      values   = ["false"]
    }
  }
  dynamic "statement" {
    for_each = each.key == "media" ? [1] : []
    content {
      sid       = "CloudFrontReads"
      actions   = ["s3:GetObject"]
      resources = ["arn:aws:s3:::${each.value}/*"]
      principals {
        type        = "Service"
        identifiers = ["cloudfront.amazonaws.com"]
      }
      condition {
        test     = "StringEquals"
        variable = "AWS:SourceArn"
        values   = [aws_cloudfront_distribution.media.arn]
      }
    }
  }
}

resource "aws_s3_bucket_policy" "bucket" {
  for_each   = aws_s3_bucket.bucket
  bucket     = each.value.id
  policy     = data.aws_iam_policy_document.bucket[each.key].json
  depends_on = [aws_s3_bucket_public_access_block.bucket]
}

# --- CloudFront in front of the media bucket, on var.media_domain ---

# CloudFront takes certificates from us-east-1 only. Its default *.cloudfront.net certificate would allow
# TLS 1.0; our own lets the distribution require TLS 1.2.
resource "aws_acm_certificate" "media" {
  provider          = aws.us_east_1
  domain_name       = var.media_domain
  validation_method = "DNS"
  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_acm_certificate_validation" "media" {
  provider        = aws.us_east_1
  certificate_arn = aws_acm_certificate.media.arn
}

resource "aws_cloudfront_origin_access_control" "media" {
  name                              = "${local.name}-media"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_cloudfront_response_headers_policy" "media" {
  name = "${local.name}-media"
  security_headers_config {
    content_type_options {
      override = true # nosniff: a file is only ever what its stored type says
    }
    strict_transport_security {
      access_control_max_age_sec = 63072000
      include_subdomains         = true
      override                   = true
    }
    frame_options {
      frame_option = "DENY"
      override     = true
    }
    referrer_policy {
      referrer_policy = "no-referrer"
      override        = true
    }
  }
}

data "aws_cloudfront_cache_policy" "optimized" {
  name = "Managed-CachingOptimized"
}

resource "aws_cloudfront_distribution" "media" {
  enabled         = true
  comment         = "${local.name} catalogue media"
  aliases         = [var.media_domain]
  price_class     = "PriceClass_200" # includes India
  is_ipv6_enabled = true
  origin {
    origin_id                = "media"
    domain_name              = aws_s3_bucket.bucket["media"].bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.media.id
  }
  default_cache_behavior {
    target_origin_id           = "media"
    viewer_protocol_policy     = "redirect-to-https"
    allowed_methods            = ["GET", "HEAD"]
    cached_methods             = ["GET", "HEAD"]
    compress                   = true
    cache_policy_id            = data.aws_cloudfront_cache_policy.optimized.id
    response_headers_policy_id = aws_cloudfront_response_headers_policy.media.id
  }
  restrictions {
    geo_restriction {
      restriction_type = "none"
    }
  }
  viewer_certificate {
    acm_certificate_arn      = aws_acm_certificate_validation.media.certificate_arn
    ssl_support_method       = "sni-only"
    minimum_protocol_version = "TLSv1.2_2021"
  }
}
