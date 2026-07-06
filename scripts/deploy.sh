#!/bin/bash
# =============================================================================
# AP Studio — Deploy / Update Script
# Run on the EC2 server to deploy a new version:
#   cd /opt/pid-ap && bash scripts/deploy.sh
# =============================================================================
set -e

APP_DIR="/opt/pid-ap"
COMPOSE="docker-compose -f docker-compose.prod.yml"

echo "=== [1/4] Pull latest code ==="
cd "$APP_DIR"
git pull origin main

echo "=== [2/4] Build images ==="
$COMPOSE build --no-cache api worker

echo "=== [3/4] Run migrations ==="
$COMPOSE run --rm migration

echo "=== [4/4] Restart services ==="
$COMPOSE up -d api worker

echo ""
echo "Waiting for API health check..."
sleep 5
curl -sf http://localhost:8000/health && echo " API is up." || echo " API health check failed — check logs with: docker-compose -f docker-compose.prod.yml logs api"

echo ""
echo "======================================================"
echo " Deploy complete."
echo " Logs: docker-compose -f docker-compose.prod.yml logs -f"
echo "======================================================"
