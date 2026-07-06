terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.0"
    }
    tls = {
      source  = "hashicorp/tls"
      version = "~> 4.0"
    }
    local = {
      source  = "hashicorp/local"
      version = "~> 2.0"
    }
  }
}

provider "aws" {
  region = var.aws_region
}

# ---------------------------------------------------------------------------
# Auto-generate secrets so the user doesn't have to
# ---------------------------------------------------------------------------
resource "random_password" "db_password" {
  length  = 24
  special = false
}

resource "random_password" "jwt_secret" {
  length  = 48
  special = false
}

# ---------------------------------------------------------------------------
# S3 bucket — invoice file storage
# ---------------------------------------------------------------------------
resource "aws_s3_bucket" "invoices" {
  bucket        = var.s3_bucket_name
  force_destroy = false

  tags = { Name = "pid-ap-invoices" }
}

resource "aws_s3_bucket_public_access_block" "invoices" {
  bucket                  = aws_s3_bucket.invoices.id
  block_public_acls       = true
  ignore_public_acls      = true
  block_public_policy     = true
  restrict_public_buckets = true
}

# ---------------------------------------------------------------------------
# SQS queue — invoice processing pipeline
# ---------------------------------------------------------------------------
resource "aws_sqs_queue" "invoices" {
  name                       = "pid-ap-invoices-queue"
  visibility_timeout_seconds = 300
  message_retention_seconds  = 86400

  tags = { Name = "pid-ap-invoices-queue" }
}

# ---------------------------------------------------------------------------
# IAM user — used by the app to access S3 + SQS
# ---------------------------------------------------------------------------
resource "aws_iam_user" "app" {
  name = "pid-ap-app"
  tags = { Name = "pid-ap-app" }
}

resource "aws_iam_user_policy" "app" {
  name = "pid-ap-app-policy"
  user = aws_iam_user.app.name

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect = "Allow"
        Action = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:CopyObject"]
        Resource = "${aws_s3_bucket.invoices.arn}/*"
      },
      {
        Effect   = "Allow"
        Action   = ["s3:ListBucket"]
        Resource = aws_s3_bucket.invoices.arn
      },
      {
        Effect = "Allow"
        Action = ["sqs:SendMessage", "sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes"]
        Resource = aws_sqs_queue.invoices.arn
      }
    ]
  })
}

resource "aws_iam_access_key" "app" {
  user = aws_iam_user.app.name
}

# ---------------------------------------------------------------------------
# Security group — open 22 (SSH), 80 (HTTP), 443 (HTTPS)
# ---------------------------------------------------------------------------
resource "aws_security_group" "pid_ap" {
  name        = "pid-ap-sg"
  description = "AP Studio web server"

  ingress {
    description = "SSH"
    from_port   = 22
    to_port     = 22
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  ingress {
    description = "HTTP"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  ingress {
    description = "HTTPS"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = { Name = "pid-ap-sg" }
}

# ---------------------------------------------------------------------------
# SSH key pair — Terraform generates the private key, saves it locally
# ---------------------------------------------------------------------------
resource "tls_private_key" "pid_ap" {
  algorithm = "RSA"
  rsa_bits  = 4096
}

resource "aws_key_pair" "pid_ap" {
  key_name   = "pid-ap-key"
  public_key = tls_private_key.pid_ap.public_key_openssh
}

resource "local_file" "private_key" {
  content         = tls_private_key.pid_ap.private_key_pem
  filename        = "${path.module}/pid-ap-key.pem"
  file_permission = "0600"
}

# ---------------------------------------------------------------------------
# Find latest Ubuntu 22.04 AMI automatically
# ---------------------------------------------------------------------------
data "aws_ami" "ubuntu" {
  most_recent = true
  owners      = ["099720109477"] # Canonical

  filter {
    name   = "name"
    values = ["ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-*"]
  }

  filter {
    name   = "virtualization-type"
    values = ["hvm"]
  }
}

# ---------------------------------------------------------------------------
# EC2 instance — Docker + app starts automatically on boot
# ---------------------------------------------------------------------------
resource "aws_instance" "pid_ap" {
  ami                    = data.aws_ami.ubuntu.id
  instance_type          = var.instance_type
  key_name               = aws_key_pair.pid_ap.key_name
  vpc_security_group_ids = [aws_security_group.pid_ap.id]

  root_block_device {
    volume_size = 30
    volume_type = "gp3"
    encrypted   = true
  }

  user_data = templatefile("${path.module}/user_data.sh.tpl", {
    db_password     = random_password.db_password.result
    jwt_secret      = random_password.jwt_secret.result
    aws_region      = var.aws_region
    aws_access_key  = aws_iam_access_key.app.id
    aws_secret_key  = aws_iam_access_key.app.secret
    s3_bucket       = aws_s3_bucket.invoices.bucket
    sqs_queue_url   = aws_sqs_queue.invoices.url
    anthropic_key   = var.anthropic_api_key
    azure_endpoint  = var.azure_doc_intelligence_endpoint
    azure_key       = var.azure_doc_intelligence_key
    smtp_from       = var.smtp_from
    github_repo     = var.github_repo
    domain          = var.domain
  })

  tags = { Name = "pid-ap-server" }
}
