variable "aws_region" {
  description = "AWS region to deploy into (e.g. eu-west-1, us-east-1)"
  type        = string
  default     = "eu-west-1"
}

variable "instance_type" {
  description = "EC2 instance size"
  type        = string
  default     = "t3.medium"
}

variable "s3_bucket_name" {
  description = "S3 bucket for invoice files — must be globally unique"
  type        = string
  default     = "pid-ap-invoices"
}

variable "github_repo" {
  description = "GitHub repo URL (HTTPS) to clone on EC2"
  type        = string
  default     = "https://github.com/ptaloksharma/pid-ap.git"
}

variable "domain" {
  description = "Domain name for SSL (e.g. app.pidap.com)"
  type        = string
}

variable "smtp_from" {
  description = "From address for email notifications"
  type        = string
  default     = "noreply@pidap.com"
}

variable "anthropic_api_key" {
  description = "Anthropic API key (for Claude fallback extraction)"
  type        = string
  sensitive   = true
  default     = ""
}

variable "azure_doc_intelligence_endpoint" {
  description = "Azure Document Intelligence endpoint URL"
  type        = string
  default     = ""
}

variable "azure_doc_intelligence_key" {
  description = "Azure Document Intelligence API key"
  type        = string
  sensitive   = true
  default     = ""
}
