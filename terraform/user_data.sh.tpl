#!/bin/bash
set -e
exec > /var/log/pid-ap-init.log 2>&1

# ── System packages ──────────────────────────────────────────────────────────
apt-get update -y
apt-get install -y ca-certificates curl gnupg lsb-release git

# ── Docker ───────────────────────────────────────────────────────────────────
install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
chmod a+r /etc/apt/keyrings/docker.gpg

echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] \
  https://download.docker.com/linux/ubuntu $(lsb_release -cs) stable" \
  > /etc/apt/sources.list.d/docker.list

apt-get update -y
apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin

systemctl enable docker
systemctl start docker

# ── Clone repo ───────────────────────────────────────────────────────────────
git clone ${github_repo} /opt/pid-ap
cd /opt/pid-ap

# ── Write .env ───────────────────────────────────────────────────────────────
cat > /opt/pid-ap/.env <<'ENVEOF'
DB_PASSWORD=${db_password}
DATABASE_URL=postgresql://apstudio:${db_password}@postgres:5432/ap_studio
JWT_SECRET_KEY=${jwt_secret}
JWT_EXPIRE_HOURS=24

AWS_REGION=${aws_region}
AWS_ACCESS_KEY_ID=${aws_access_key}
AWS_SECRET_ACCESS_KEY=${aws_secret_key}
AWS_S3_BUCKET=${s3_bucket}
AWS_SQS_QUEUE_URL=${sqs_queue_url}

ANTHROPIC_API_KEY=${anthropic_key}
AZURE_DOC_INTELLIGENCE_ENDPOINT=${azure_endpoint}
AZURE_DOC_INTELLIGENCE_KEY=${azure_key}

SMTP_HOST=email-smtp.${aws_region}.amazonaws.com
SMTP_PORT=587
SMTP_USER=
SMTP_PASSWORD=
SMTP_FROM=${smtp_from}
ENVEOF

# ── Start the stack ──────────────────────────────────────────────────────────
cd /opt/pid-ap
docker compose -f docker-compose.prod.yml up -d

# ── Auto-renew SSL weekly ─────────────────────────────────────────────────────
(crontab -l 2>/dev/null; echo "0 3 * * 1 docker compose -f /opt/pid-ap/docker-compose.prod.yml run --rm certbot renew && docker compose -f /opt/pid-ap/docker-compose.prod.yml restart nginx") | crontab -

echo "PiD-AP bootstrap complete at $(date)"
