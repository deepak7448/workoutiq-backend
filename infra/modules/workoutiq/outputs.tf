output "certificate_validation" {
  description = "Add these CNAMEs at your DNS provider so both certificates are issued (docs/DEPLOY.md step 4)"
  value = [
    for option in concat(
      tolist(aws_acm_certificate.api.domain_validation_options),
      tolist(aws_acm_certificate.media.domain_validation_options),
      ) : {
      name  = option.resource_record_name
      type  = option.resource_record_type
      value = option.resource_record_value
    }
  ]
}

output "load_balancer_dns_name" {
  description = "Point var.api_domain at this (CNAME, or an alias record on Route 53)"
  value       = aws_lb.api.dns_name
}

output "media_cdn_domain" {
  description = "Point var.media_domain at this (CNAME)"
  value       = aws_cloudfront_distribution.media.domain_name
}

output "cluster" {
  value = aws_ecs_cluster.main.name
}

output "buckets" {
  value = { for name, bucket in aws_s3_bucket.bucket : name => bucket.id }
}

output "provided_secret_name" {
  description = "Fill it with docs/DEPLOY.md step 6 (SMTP login, Sentry DSN, later AI and store keys)"
  value       = aws_secretsmanager_secret.provided.name
}
