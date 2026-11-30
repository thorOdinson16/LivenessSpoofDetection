#!/bin/bash
# EC2 bootstrap: installs the kiosk backend, pulls the code bundle from S3 and runs it as a service.
exec > /var/log/liveness-bootstrap.log 2>&1
set -x
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y python3-pip python3-venv build-essential libgl1 libglib2.0-0 unzip

mkdir -p /opt/liveness && cd /opt/liveness
python3 -m venv venv
. venv/bin/activate
pip install --upgrade pip wheel
pip install boto3
python - <<'PY'
import boto3
boto3.client("s3", region_name="__REGION__").download_file("__BUCKET__", "bundle.tar.gz", "/opt/liveness/bundle.tar.gz")
PY
tar xzf bundle.tar.gz

pip install torch==2.10.0 torchvision==0.25.0 --index-url https://download.pytorch.org/whl/cpu
pip install -r backend/requirements-prod.txt -r backend/requirements-aws.txt

cat > /etc/systemd/system/liveness.service <<'UNIT'
[Unit]
Description=Liveness kiosk
After=network-online.target

[Service]
WorkingDirectory=/opt/liveness/backend
Environment=AWS_DEFAULT_REGION=__REGION__
Environment=LIVENESS_AWS=1
# secrets (admin code, data key, SES sender) are read from SSM Parameter Store at start, never written here
Environment=LIVENESS_SSM_PREFIX=__SSM_PREFIX__
# CloudFront is the only way in (security group): trust the viewer IP it appends to X-Forwarded-For
Environment=LIVENESS_TRUST_PROXY=1
Environment=OMP_NUM_THREADS=4
ExecStart=/opt/liveness/venv/bin/python run.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now liveness.service
echo BOOTSTRAP_DONE
