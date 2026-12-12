output "ecr_repositories" {
  value = { for name, repo in aws_ecr_repository.image : name => repo.repository_url }
}

output "deploy_role_arns" {
  description = "Put each in its GitHub environment as the variable AWS_DEPLOY_ROLE_ARN (docs/DEPLOY.md)"
  value       = { for env, role in aws_iam_role.deploy : env => role.arn }
}
