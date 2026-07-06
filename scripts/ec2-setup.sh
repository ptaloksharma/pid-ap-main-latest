#!/bin/bash
# =============================================================================
# AP Studio — EC2 Bootstrap Script
# Run ONCE on a fresh Ubuntu 22.04 EC2 instance:
#   sudo bash scripts/ec2-setup.sh
# =============================================================================
set -e

echo "=== [1/6] System update ==="
apt-get update -y && apt-get upgrade -y

echo "=== [2/6] Install Docker ==="
curl -fsSL https://get.docker.com | bash
systemctl enable docker
systemctl start docker
usermod -aG docker ubuntu

echo "=== [3/6] Install Docker Compose ==="
COMPOSE_VERSION=$(curl -s https://api.github.com/repos/docker/compose/releases/latest | grep '"tag_name"' | cut -d'"' -f4)
curl -SL "https://github.com/docker/compose/releases/download/${COMPOSE_VERSION}/docker-compose-linux-x86_64" \
  -o /usr/local/bin/docker-compose
chmod +x /usr/local/bin/docker-compose

echo "=== [4/6] Install Nginx + Certbot ==="
apt-get install -y nginx certbot python3-certbot-nginx git

echo "=== [5/6] Configure Nginx ==="
mkdir -p /var/www/certbot
cp /opt/pid-ap/nginx.conf /etc/nginx/sites-available/pid-ap
ln -sf /etc/nginx/sites-available/pid-ap /etc/nginx/sites-enabled/pid-ap
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl reload nginx

echo "=== [6/6] Set up app directory ==="
mkdir -p /opt/pid-ap
chown ubuntu:ubuntu /opt/pid-ap

echo ""
echo "======================================================"
echo " EC2 bootstrap complete. Next steps:"
echo ""
echo " 1. Copy your code to /opt/pid-ap (or git clone)"
echo "    git clone https://github.com/YOUR_ORG/pid-ap.git /opt/pid-ap"
echo ""
echo " 2. Copy and fill in environment file:"
echo "    cp /opt/pid-ap/.env.production /opt/pid-ap/.env"
echo "    nano /opt/pid-ap/.env"
echo ""
echo " 3. Issue SSL certificate (after DNS is pointed at this server):"
echo "    sudo certbot --nginx -d app.pidap.com"
echo ""
echo " 4. Run first deploy:"
echo "    cd /opt/pid-ap && bash scripts/deploy.sh"
echo "======================================================"
