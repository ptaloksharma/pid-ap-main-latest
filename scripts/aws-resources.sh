#!/bin/bash
# =============================================================================
# AP Studio — Create AWS Resources
# Run ONCE from your local machine (with AWS CLI configured):
#   bash scripts/aws-resources.sh
#
# Creates:
#   - S3 bucket for invoices
#   - SQS queue for the processing pipeline
#   - IAM policy for EC2 instance role
# =============================================================================
set -e

REGION="eu-central-1"
S3_BUCKET="pid-ap-invoices"
SQS_QUEUE="pid-ap-invoices-queue"
ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)

echo "AWS Account: $ACCOUNT_ID"
echo "Region:      $REGION"
echo ""

# ---------------------------------------------------------------------------
# S3 bucket
# ---------------------------------------------------------------------------
echo "=== Creating S3 bucket: $S3_BUCKET ==="
aws s3api create-bucket \
  --bucket "$S3_BUCKET" \
  --region "$REGION" \
  --create-bucket-configuration LocationConstraint="$REGION"

# Block all public access
aws s3api put-public-access-block \
  --bucket "$S3_BUCKET" \
  --public-access-block-configuration \
    "BlockPublicAcls=true,IgnorePublicAcls=true,BlockPublicPolicy=true,RestrictPublicBuckets=true"

# Enable versioning (protects against accidental deletes)
aws s3api put-bucket-versioning \
  --bucket "$S3_BUCKET" \
  --versioning-configuration Status=Enabled

echo "S3 bucket created: s3://$S3_BUCKET"

# ---------------------------------------------------------------------------
# SQS queue
# ---------------------------------------------------------------------------
echo ""
echo "=== Creating SQS queue: $SQS_QUEUE ==="
QUEUE_URL=$(aws sqs create-queue \
  --queue-name "$SQS_QUEUE" \
  --attributes \
    VisibilityTimeout=300 \
    MessageRetentionPeriod=86400 \
  --region "$REGION" \
  --query QueueUrl \
  --output text)

echo "SQS queue created: $QUEUE_URL"

# ---------------------------------------------------------------------------
# IAM policy for EC2 instance role
# ---------------------------------------------------------------------------
echo ""
echo "=== Creating IAM policy ==="
POLICY_ARN=$(aws iam create-policy \
  --policy-name pid-ap-ec2-policy \
  --policy-document "{
    \"Version\": \"2012-10-17\",
    \"Statement\": [
      {
        \"Effect\": \"Allow\",
        \"Action\": [\"s3:GetObject\",\"s3:PutObject\",\"s3:DeleteObject\",\"s3:CopyObject\"],
        \"Resource\": \"arn:aws:s3:::${S3_BUCKET}/*\"
      },
      {
        \"Effect\": \"Allow\",
        \"Action\": [\"s3:ListBucket\"],
        \"Resource\": \"arn:aws:s3:::${S3_BUCKET}\"
      },
      {
        \"Effect\": \"Allow\",
        \"Action\": [
          \"sqs:SendMessage\",\"sqs:ReceiveMessage\",
          \"sqs:DeleteMessage\",\"sqs:GetQueueAttributes\"
        ],
        \"Resource\": \"arn:aws:sqs:${REGION}:${ACCOUNT_ID}:${SQS_QUEUE}\"
      }
    ]
  }" \
  --query Policy.Arn \
  --output text)

echo "IAM policy created: $POLICY_ARN"

# ---------------------------------------------------------------------------
# Print .env values
# ---------------------------------------------------------------------------
echo ""
echo "======================================================"
echo " Copy these values into your .env file on EC2:"
echo ""
echo " AWS_REGION=$REGION"
echo " AWS_S3_BUCKET=$S3_BUCKET"
echo " AWS_SQS_QUEUE_URL=$QUEUE_URL"
echo ""
echo " Attach IAM policy to your EC2 instance role:"
echo " $POLICY_ARN"
echo "======================================================"
