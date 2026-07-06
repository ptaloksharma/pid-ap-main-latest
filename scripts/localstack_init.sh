#!/bin/bash
# Runs inside the localstack-init container after LocalStack is healthy.
# Creates S3 bucket and SQS queue for AP Studio.

set -e

ENDPOINT=http://localstack:4566
BUCKET=ap-studio-invoices
QUEUE=ap-studio-invoices-queue
REGION=eu-central-1
ACCOUNT=000000000000

echo ">>> Creating SQS queue..."
aws --endpoint-url=$ENDPOINT --region=$REGION \
    sqs create-queue --queue-name $QUEUE || echo "    (queue already exists — skipping)"

echo ">>> Creating S3 bucket..."
aws --endpoint-url=$ENDPOINT --region=$REGION \
    s3api create-bucket --bucket $BUCKET \
    --create-bucket-configuration LocationConstraint=$REGION || echo "    (bucket already exists — skipping)"

echo ">>> Wiring S3 inbox/ prefix → SQS..."
aws --endpoint-url=$ENDPOINT --region=$REGION \
    s3api put-bucket-notification-configuration \
    --bucket $BUCKET \
    --notification-configuration "{
      \"QueueConfigurations\": [{
        \"QueueArn\": \"arn:aws:sqs:$REGION:$ACCOUNT:$QUEUE\",
        \"Events\": [\"s3:ObjectCreated:*\"],
        \"Filter\": {
          \"Key\": {
            \"FilterRules\": [{\"Name\": \"prefix\", \"Value\": \"inbox/\"}]
          }
        }
      }]
    }"

echo ">>> LocalStack init complete."
echo "    S3  : s3://$BUCKET"
echo "    SQS : $ENDPOINT/$ACCOUNT/$QUEUE"
