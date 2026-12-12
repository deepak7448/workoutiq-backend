variable "github_owner" {
  description = "The GitHub user or organisation that owns the workoutiq-backend repo"
  type        = string
}

variable "github_repo" {
  type    = string
  default = "workoutiq-backend"
}

variable "monthly_budget_usd" {
  description = "The whole account's monthly budget; an email goes out at 80 % and on a forecast over 100 %"
  type        = number
}

variable "billing_email" {
  type = string
}
