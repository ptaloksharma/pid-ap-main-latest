#!/bin/bash
# ============================================================
# AP Studio — One-command deploy to AWS
# Requirements: Docker running, AWS credentials in environment
#
# Usage:
#   export AWS_ACCESS_KEY_ID=your_key
#   export AWS_SECRET_ACCESS_KEY=your_secret
#   ./deploy.sh
#
# On Windows (PowerShell):
#   $env:AWS_ACCESS_KEY_ID="your_key"
#   $env:AWS_SECRET_ACCESS_KEY="your_secret"
#   bash deploy.sh     # (Git Bash or WSL)
#   -- OR use deploy.ps1 on PowerShell directly --
# ============================================================
set -e

TERRAFORM_DIR="$(cd "$(dirname "$0")/terraform" && pwd)"

# Make sure tfvars exist
if [ ! -f "$TERRAFORM_DIR/terraform.tfvars" ]; then
  echo ""
  echo "ERROR: terraform/terraform.tfvars not found."
  echo "  cp terraform/terraform.tfvars.example terraform/terraform.tfvars"
  echo "  Then fill in your domain, API keys, etc."
  echo ""
  exit 1
fi

echo "========================================="
echo "  AP Studio — Deploying to AWS"
echo "========================================="

# Run Terraform via Docker — no local install needed
docker run --rm \
  -v "$TERRAFORM_DIR:/workspace" \
  -w /workspace \
  -e AWS_ACCESS_KEY_ID \
  -e AWS_SECRET_ACCESS_KEY \
  -e AWS_DEFAULT_REGION \
  hashicorp/terraform:1.9 \
  init -input=false

docker run --rm \
  -v "$TERRAFORM_DIR:/workspace" \
  -w /workspace \
  -e AWS_ACCESS_KEY_ID \
  -e AWS_SECRET_ACCESS_KEY \
  -e AWS_DEFAULT_REGION \
  hashicorp/terraform:1.9 \
  apply -auto-approve -input=false

echo ""
echo "Done! Check the output above for your server IP and next steps."
