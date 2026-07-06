output "server_ip" {
  description = "EC2 public IP — point your DNS A record here"
  value       = aws_instance.pid_ap.public_ip
}

output "ssh_command" {
  description = "SSH into the server"
  value       = "ssh -i terraform/pid-ap-key.pem ubuntu@${aws_instance.pid_ap.public_ip}"
}

output "app_url" {
  description = "Application URL (after DNS + SSL)"
  value       = "https://${var.domain}"
}

output "s3_bucket" {
  description = "S3 bucket name"
  value       = aws_s3_bucket.invoices.bucket
}

output "sqs_queue_url" {
  description = "SQS queue URL"
  value       = aws_sqs_queue.invoices.url
}

output "iam_access_key_id" {
  description = "IAM access key ID (written to .env on EC2 automatically)"
  value       = aws_iam_access_key.app.id
}

output "iam_secret_access_key" {
  description = "IAM secret access key"
  value       = aws_iam_access_key.app.secret
  sensitive   = true
}

output "next_steps" {
  description = "What to do after terraform apply"
  value       = <<-EOT
    ====================================================
    DEPLOYMENT COMPLETE
    ====================================================
    Server IP : ${aws_instance.pid_ap.public_ip}

    STEP 1: Point your domain DNS
      Add an A record: ${var.domain} → ${aws_instance.pid_ap.public_ip}
      (takes ~5-15 minutes to propagate)

    STEP 2: Wait ~3 minutes for EC2 to boot and pull Docker images, then:
      SSH in: ssh -i terraform/pid-ap-key.pem ubuntu@${aws_instance.pid_ap.public_ip}
      Check:  sudo docker compose -f /opt/pid-ap/docker-compose.prod.yml ps

    STEP 3: Get SSL certificate (after DNS propagates)
      Run this command on the server:
      sudo docker compose -f /opt/pid-ap/docker-compose.prod.yml run --rm certbot certonly \
        --webroot -w /var/www/certbot -d ${var.domain} \
        --email admin@pidap.com --agree-tos --non-interactive
      sudo docker compose -f /opt/pid-ap/docker-compose.prod.yml restart nginx

    STEP 4: App is live at https://${var.domain}
    ====================================================
  EOT
}
