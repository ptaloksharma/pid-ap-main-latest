#!/usr/bin/env bash
# db/setup.sh — run from the project root
# Usage: bash db/setup.sh

set -e

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "=== AP Studio — Database Setup ==="

echo ""
echo "Step 1: Running migrations..."
python db/migrate.py
if [ $? -ne 0 ]; then
    echo "Migration failed. Aborting."
    exit 1
fi

echo ""
echo "Step 2: Seeding users..."
python db/seed_users.py
if [ $? -ne 0 ]; then
    echo "User seeding failed. Aborting."
    exit 1
fi

echo ""
echo "=== Setup complete. AP Studio database is ready. ==="
