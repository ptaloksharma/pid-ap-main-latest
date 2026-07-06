"""
ingestion/s3_utils.py
Shared boto3 helpers for S3 and SQS operations.

All functions read AWS config from environment variables.
Credentials come from the ECS task IAM role — no keys in code.
"""

import json
import logging
import os
from pathlib import Path

import boto3

log = logging.getLogger("s3_utils")


def _region() -> str:
    return os.getenv("AWS_REGION", "eu-central-1")


def _bucket() -> str:
    bucket = os.getenv("AWS_S3_BUCKET", "")
    if not bucket:
        raise RuntimeError("AWS_S3_BUCKET environment variable is not set")
    return bucket


def _endpoint() -> dict:
    """Return endpoint_url kwarg when AWS_ENDPOINT_URL is set (e.g. LocalStack)."""
    url = os.getenv("AWS_ENDPOINT_URL")
    return {"endpoint_url": url} if url else {}


def get_s3_client():
    return boto3.client("s3", region_name=_region(), **_endpoint())


def get_sqs_client():
    return boto3.client("sqs", region_name=_region(), **_endpoint())


# ---------------------------------------------------------------------------
# S3 helpers
# ---------------------------------------------------------------------------

def upload_to_s3(local_path: Path, s3_key: str) -> None:
    """Upload a local file to S3."""
    s3 = get_s3_client()
    s3.upload_file(str(local_path), _bucket(), s3_key)
    log.info(f"Uploaded {local_path.name} → s3://{_bucket()}/{s3_key}")


def download_from_s3(s3_key: str, local_path: Path) -> None:
    """Download an S3 object to a local path."""
    local_path.parent.mkdir(parents=True, exist_ok=True)
    s3 = get_s3_client()
    s3.download_file(_bucket(), s3_key, str(local_path))
    log.info(f"Downloaded s3://{_bucket()}/{s3_key} → {local_path}")


def move_s3_object(src_key: str, dst_key: str) -> None:
    """Copy an S3 object to a new key then delete the source."""
    s3 = get_s3_client()
    bucket = _bucket()
    s3.copy_object(
        Bucket=bucket,
        CopySource={"Bucket": bucket, "Key": src_key},
        Key=dst_key,
    )
    s3.delete_object(Bucket=bucket, Key=src_key)
    log.info(f"Moved s3://{bucket}/{src_key} → s3://{bucket}/{dst_key}")


def delete_s3_object(s3_key: str) -> None:
    """Delete an object from S3."""
    s3 = get_s3_client()
    s3.delete_object(Bucket=_bucket(), Key=s3_key)
    log.info(f"Deleted s3://{_bucket()}/{s3_key}")


# ---------------------------------------------------------------------------
# SQS helpers
# ---------------------------------------------------------------------------

def send_sqs_message(queue_url: str, body: dict) -> None:
    """Send a JSON message to an SQS queue."""
    sqs = get_sqs_client()
    sqs.send_message(QueueUrl=queue_url, MessageBody=json.dumps(body))
    log.info(f"Sent SQS message to {queue_url}: {body}")


def receive_sqs_messages(queue_url: str, max_messages: int = 1) -> list:
    """Long-poll SQS for up to max_messages messages. Returns list of message dicts."""
    sqs = get_sqs_client()
    response = sqs.receive_message(
        QueueUrl=queue_url,
        MaxNumberOfMessages=max_messages,
        WaitTimeSeconds=20,  # long polling
    )
    return response.get("Messages", [])


def delete_sqs_message(queue_url: str, receipt_handle: str) -> None:
    """Acknowledge and delete a processed SQS message."""
    sqs = get_sqs_client()
    sqs.delete_message(QueueUrl=queue_url, ReceiptHandle=receipt_handle)
    log.debug("Deleted SQS message")
