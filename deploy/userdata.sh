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

pip install torch torchvision --index-url https://download.pytorch.org/whl/cpu
pip install -r backend/requirements-prod.txt

cat > /etc/systemd/system/liveness.service <<'UNIT'
[Unit]
Description=Liveness kiosk
After=network-online.target

[Service]
WorkingDirectory=/opt/liveness/backend
Environment=AWS_DEFAULT_REGION=__REGION__
Environment=LIVENESS_SES_SENDER=__SENDER__
Environment=LIVENESS_ADMIN_CODE=__ADMIN_CODE__
Environment=LIVENESS_DATA_KEY=__DATA_KEY__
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
