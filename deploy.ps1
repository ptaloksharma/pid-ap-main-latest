# ============================================================
# AP Studio — One-command deploy to AWS (Windows PowerShell)
# Requirements: Docker Desktop running, AWS credentials set below
#
# Usage:
#   .\deploy.ps1
# ============================================================

param(
    [string]$AwsAccessKeyId     = $env:AWS_ACCESS_KEY_ID,
    [string]$AwsSecretAccessKey = $env:AWS_SECRET_ACCESS_KEY,
    [string]$AwsRegion          = $env:AWS_DEFAULT_REGION
)

if (-not $AwsAccessKeyId -or -not $AwsSecretAccessKey) {
    Write-Host ""
    Write-Host "ERROR: AWS credentials not set." -ForegroundColor Red
    Write-Host "  Set them before running this script:"
    Write-Host '  $env:AWS_ACCESS_KEY_ID     = "AKIA..."'
    Write-Host '  $env:AWS_SECRET_ACCESS_KEY = "..."'
    Write-Host ""
    exit 1
}

$TerraformDir = Join-Path $PSScriptRoot "terraform"

if (-not (Test-Path "$TerraformDir\terraform.tfvars")) {
    Write-Host ""
    Write-Host "ERROR: terraform\terraform.tfvars not found." -ForegroundColor Red
    Write-Host "  Copy the example and fill in your values:"
    Write-Host "  copy terraform\terraform.tfvars.example terraform\terraform.tfvars"
    Write-Host ""
    exit 1
}

Write-Host "=========================================" -ForegroundColor Cyan
Write-Host "  AP Studio — Deploying to AWS" -ForegroundColor Cyan
Write-Host "=========================================" -ForegroundColor Cyan

$DockerArgs = @(
    "run", "--rm",
    "-v", "${TerraformDir}:/workspace",
    "-w", "/workspace",
    "-e", "AWS_ACCESS_KEY_ID=$AwsAccessKeyId",
    "-e", "AWS_SECRET_ACCESS_KEY=$AwsSecretAccessKey",
    "-e", "AWS_DEFAULT_REGION=$AwsRegion",
    "hashicorp/terraform:1.9"
)

Write-Host "`nInitializing Terraform..." -ForegroundColor Yellow
& docker @DockerArgs init -input=false
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "`nDeploying infrastructure..." -ForegroundColor Yellow
& docker @DockerArgs apply -auto-approve -input=false
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host ""
Write-Host "Done! Check the output above for your server IP and next steps." -ForegroundColor Green
