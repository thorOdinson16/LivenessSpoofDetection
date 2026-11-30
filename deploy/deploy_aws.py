"""Deploy the kiosk to EC2 behind CloudFront (free HTTPS). Idempotent-ish; state in deploy/state.json.

Usage (from the project root):  python deploy/deploy_aws.py up | update | down
Reads AWS credentials from the project .env via backend/app/config.py (never printed).
Optional: only needed to run the kiosk in the cloud (pip install -r backend/requirements-aws.txt).
"""
import io
import json
import os
import sys
import tarfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
import app.config  # noqa: E402,F401  (loads .env)
import boto3  # noqa: E402
from botocore.exceptions import ClientError  # noqa: E402

R = os.environ["AWS_DEFAULT_REGION"]
STATE = ROOT / "deploy" / "state.json"
TAG = "liveness-kiosk"
ROLE = "liveness-kiosk-ec2"
SSM_PREFIX = "/liveness-kiosk/"
SENDER = os.environ.get("LIVENESS_SES_SENDER", "")  # verified SES sender, set in .env

ec2 = boto3.client("ec2", region_name=R)
iam = boto3.client("iam", region_name=R)
s3 = boto3.client("s3", region_name=R)
cf = boto3.client("cloudfront", region_name=R)
ssm = boto3.client("ssm", region_name=R)


def check_secrets() -> dict:
    """The public URL must never run with an open admin or an unencrypted/unshared gallery: refuse to deploy."""
    from cryptography.fernet import Fernet
    code = os.environ.get("LIVENESS_ADMIN_CODE", "").strip()
    key = os.environ.get("LIVENESS_DATA_KEY", "").strip()
    problems = []
    if len(code) < 12:
        problems.append("LIVENESS_ADMIN_CODE must be set to at least 12 characters "
                        "(e.g. python -c \"import secrets; print(secrets.token_urlsafe(18))\")")
    try:
        Fernet(key.encode())
    except Exception:  # noqa: BLE001
        problems.append("LIVENESS_DATA_KEY must be a Fernet key (see .env.example)")
    if problems:
        sys.exit("Refusing to deploy:\n  - " + "\n  - ".join(problems))
    return {"admin-code": code, "data-key": key, **({"ses-sender": SENDER} if SENDER else {})}


def put_secrets(values: dict):
    """SecureString parameters (encrypted with the account's aws/ssm key); only the instance role can read them."""
    for name, value in values.items():
        ssm.put_parameter(Name=SSM_PREFIX + name, Value=value, Type="SecureString", Overwrite=True)


def role_policy(bucket: str) -> dict:
    account = boto3.client("sts", region_name=R).get_caller_identity()["Account"]
    return {"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": ["rekognition:CreateCollection", "rekognition:DescribeCollection", "rekognition:IndexFaces", "rekognition:SearchFacesByImage",
                                       "rekognition:ListFaces", "rekognition:DeleteFaces", "rekognition:CreateFaceLivenessSession", "rekognition:GetFaceLivenessSessionResults"], "Resource": "*"},
        # only what app/providers/aws_store.py calls (no DeleteTable, no UpdateTable, ...)
        {"Effect": "Allow", "Action": ["dynamodb:PutItem", "dynamodb:DeleteItem", "dynamodb:Scan", "dynamodb:DescribeTable", "dynamodb:CreateTable"],
         "Resource": f"arn:aws:dynamodb:{R}:{account}:table/liveness-*"},
        {"Effect": "Allow", "Action": ["dynamodb:ListTables"], "Resource": "*"},
        {"Effect": "Allow", "Action": ["ses:SendEmail", "ses:GetIdentityVerificationAttributes"], "Resource": "*"},
        {"Effect": "Allow", "Action": ["ssm:GetParameters"], "Resource": f"arn:aws:ssm:{R}:{account}:parameter{SSM_PREFIX}*"},
        {"Effect": "Allow", "Action": ["s3:GetObject"], "Resource": f"arn:aws:s3:::{bucket}/*"}]}


def load():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save(s):
    STATE.write_text(json.dumps(s, indent=1))


def make_bundle() -> bytes:
    buf = io.BytesIO()
    skip = ("__pycache__", ".pyc", "/data/", "/tests/", ".env", "gallery.json", "audit.jsonl")
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        def add(path: Path, arc: str):
            for p in sorted(path.rglob("*")) if path.is_dir() else [path]:
                a = arc + "/" + str(p.relative_to(path)).replace(os.sep, "/") if path.is_dir() else arc
                if p.is_dir() or any(x in a for x in skip):
                    continue
                t.add(str(p), arcname=a)
        add(ROOT / "backend" / "app", "backend/app")
        add(ROOT / "backend" / "config", "backend/config")
        add(ROOT / "backend" / "models", "backend/models")
        add(ROOT / "backend" / "run.py", "backend/run.py")
        add(ROOT / "backend" / "requirements-prod.txt", "backend/requirements-prod.txt")
        add(ROOT / "backend" / "requirements-aws.txt", "backend/requirements-aws.txt")
        add(ROOT / "frontend" / "dist", "backend/static")
        for name in ("iso_report.json", "identity_report.json"):      # aggregate numbers only
            if (ROOT / "eval" / "artifacts" / name).exists():
                add(ROOT / "eval" / "artifacts" / name, "backend/results/" + name)
    return buf.getvalue()


def up():
    secrets_ = check_secrets()
    s = load()
    # 1. bucket + bundle
    s.setdefault("bucket", f"liveness-kiosk-{uuid.uuid4().hex[:10]}")
    try:
        s3.create_bucket(Bucket=s["bucket"])
    except ClientError as e:
        if e.response["Error"]["Code"] not in ("BucketAlreadyOwnedByYou",):
            raise
    s3.put_public_access_block(Bucket=s["bucket"], PublicAccessBlockConfiguration={
        "BlockPublicAcls": True, "IgnorePublicAcls": True, "BlockPublicPolicy": True, "RestrictPublicBuckets": True})
    data = make_bundle()
    s3.put_object(Bucket=s["bucket"], Key="bundle.tar.gz", Body=data)
    print(f"bundle uploaded ({len(data) / 1e6:.1f} MB)")
    save(s)

    # 2. secrets in SSM, instance role (least privilege) + profile
    put_secrets(secrets_)
    role = ROLE
    trust = {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}, "Action": "sts:AssumeRole"}]}
    try:
        iam.create_role(RoleName=role, AssumeRolePolicyDocument=json.dumps(trust))
    except iam.exceptions.EntityAlreadyExistsException:
        pass
    iam.put_role_policy(RoleName=role, PolicyName="liveness-kiosk", PolicyDocument=json.dumps(role_policy(s["bucket"])))
    iam.attach_role_policy(RoleName=role, PolicyArn="arn:aws:iam::aws:policy/AmazonSSMManagedInstanceCore")
    try:
        iam.create_instance_profile(InstanceProfileName=role)
        iam.add_role_to_instance_profile(InstanceProfileName=role, RoleName=role)
    except iam.exceptions.EntityAlreadyExistsException:
        pass
    time.sleep(10)  # IAM propagation

    # 3. security group: 8077 only from CloudFront
    vpc = ec2.describe_vpcs(Filters=[{"Name": "isDefault", "Values": ["true"]}])["Vpcs"][0]["VpcId"]
    sgs = ec2.describe_security_groups(Filters=[{"Name": "group-name", "Values": ["liveness-kiosk"]}, {"Name": "vpc-id", "Values": [vpc]}])["SecurityGroups"]
    if sgs:
        sg = sgs[0]["GroupId"]
    else:
        sg = ec2.create_security_group(GroupName="liveness-kiosk", Description="Liveness kiosk: CloudFront only", VpcId=vpc)["GroupId"]
        pl = ec2.describe_managed_prefix_lists(Filters=[{"Name": "prefix-list-name", "Values": ["com.amazonaws.global.cloudfront.origin-facing"]}])["PrefixLists"][0]["PrefixListId"]
        ec2.authorize_security_group_ingress(GroupId=sg, IpPermissions=[{"IpProtocol": "tcp", "FromPort": 8077, "ToPort": 8077, "PrefixListIds": [{"PrefixListId": pl}]}])
    s["sg"] = sg

    # 4. instance
    if "instance_id" not in s:
        ami = sorted(ec2.describe_images(Owners=["099720109477"], Filters=[
            {"Name": "name", "Values": ["ubuntu/images/hvm-ssd/ubuntu-jammy-22.04-amd64-server-*"]}, {"Name": "state", "Values": ["available"]}])["Images"],
            key=lambda i: i["CreationDate"], reverse=True)[0]["ImageId"]
        # user data is readable via the metadata service and DescribeInstanceAttribute: it carries NO secrets
        ud = (ROOT / "deploy" / "userdata.sh").read_text().replace("__REGION__", R).replace("__BUCKET__", s["bucket"]).replace("__SSM_PREFIX__", SSM_PREFIX)
        r = ec2.run_instances(ImageId=ami, InstanceType="c7i.xlarge", MinCount=1, MaxCount=1, SecurityGroupIds=[sg], UserData=ud,
                              IamInstanceProfile={"Name": role},
                              BlockDeviceMappings=[{"DeviceName": "/dev/sda1", "Ebs": {"VolumeSize": 40, "VolumeType": "gp3"}}],
                              TagSpecifications=[{"ResourceType": "instance", "Tags": [{"Key": "Name", "Value": TAG}]}])
        s["instance_id"] = r["Instances"][0]["InstanceId"]
        save(s)
    ec2.get_waiter("instance_running").wait(InstanceIds=[s["instance_id"]])
    s["dns"] = ec2.describe_instances(InstanceIds=[s["instance_id"]])["Reservations"][0]["Instances"][0]["PublicDnsName"]
    save(s)
    print("instance running:", s["instance_id"])

    # 5. CloudFront (HTTPS, WebSockets, no caching)
    if "cf_id" not in s:
        d = cf.create_distribution(DistributionConfig={
            "CallerReference": uuid.uuid4().hex, "Comment": TAG, "Enabled": True, "PriceClass": "PriceClass_100",
            "Origins": {"Quantity": 1, "Items": [{"Id": "ec2", "DomainName": s["dns"], "CustomOriginConfig": {
                "HTTPPort": 8077, "HTTPSPort": 443, "OriginProtocolPolicy": "http-only", "OriginReadTimeout": 60, "OriginKeepaliveTimeout": 30}}]},
            "DefaultCacheBehavior": {
                "TargetOriginId": "ec2", "ViewerProtocolPolicy": "redirect-to-https", "Compress": True,
                "AllowedMethods": {"Quantity": 7, "Items": ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"],
                                   "CachedMethods": {"Quantity": 2, "Items": ["GET", "HEAD"]}},
                "CachePolicyId": "4135ea2d-6df8-44a3-9df3-4b5a84be39ad",           # CachingDisabled
                "OriginRequestPolicyId": "216adef6-5c7f-47e4-b989-5492eafa07d3"},  # AllViewer
        })["Distribution"]
        s["cf_id"], s["url"] = d["Id"], "https://" + d["DomainName"]
        save(s)
    print("CloudFront:", s["url"], "(takes ~5 min to deploy; the server needs ~10 min to install and download models)")


def down():
    s = load()
    if s.get("cf_id"):
        c = cf.get_distribution_config(Id=s["cf_id"])
        cfg, etag = c["DistributionConfig"], c["ETag"]
        if cfg["Enabled"]:
            cfg["Enabled"] = False
            cf.update_distribution(Id=s["cf_id"], IfMatch=etag, DistributionConfig=cfg)
            print("CloudFront disabled. Delete it later in the console once status is Deployed (needs a few minutes).")
    if s.get("instance_id"):
        ec2.terminate_instances(InstanceIds=[s["instance_id"]])
        print("instance terminating")
    print("S3 bucket, IAM role and security group were left in place (free); remove them manually if desired.")


def update(code_only: bool = False):
    """Ship the current code and frontend build to the running server and restart it. Also refreshes the secrets in
    SSM from .env and moves an older instance's unit file off inline secrets. Run `npm run build` in frontend/ first.

    code_only (used by CI/CD) leaves the secrets and the instance role alone, so the caller needs neither the secrets
    nor any IAM rights. Run a full update from your own machine when either of those changes."""
    s = load()
    if not s.get("instance_id"):
        sys.exit("Nothing deployed yet: run `python deploy/deploy_aws.py up` first.")
    if not code_only:
        put_secrets(check_secrets())
        iam.put_role_policy(RoleName=ROLE, PolicyName="liveness-kiosk", PolicyDocument=json.dumps(role_policy(s["bucket"])))
    s3.put_object(Bucket=s["bucket"], Key="bundle.tar.gz", Body=make_bundle())
    unit = "/etc/systemd/system/liveness.service"
    cmds = [
        "set -eu",                                 # any failing step fails the update (no silent half-deploys)
        "cd /opt/liveness && /opt/liveness/venv/bin/python -c \"import boto3;boto3.client('s3',region_name='%s').download_file('%s','bundle.tar.gz','bundle.tar.gz')\"" % (R, s["bucket"]),
        "rm -rf stage && mkdir stage && tar xzf bundle.tar.gz -C stage",          # unpack fully BEFORE touching the live copy
        "/opt/liveness/venv/bin/pip install -q -r stage/backend/requirements-prod.txt -r stage/backend/requirements-aws.txt > /tmp/pip.log 2>&1 || { tail -5 /tmp/pip.log; exit 1; }",
        "rm -rf backend/static backend/app backend/results",
        "cp -r stage/backend/static stage/backend/app backend/",
        "if [ -d stage/backend/results ]; then cp -r stage/backend/results backend/; fi",
        "cp stage/backend/config/thresholds.yaml backend/config/ && cp stage/backend/requirements-prod.txt stage/backend/requirements-aws.txt backend/",
        # migrate units written by older deploys: drop inline secrets, read them from SSM, trust only CloudFront's XFF
        f"sed -i '/^Environment=LIVENESS_\\(ADMIN_CODE\\|DATA_KEY\\|SES_SENDER\\)=/d' {unit}",
        f"grep -q LIVENESS_SSM_PREFIX {unit} || sed -i '/^ExecStart=/i Environment=LIVENESS_SSM_PREFIX={SSM_PREFIX}' {unit}",
        f"grep -q LIVENESS_TRUST_PROXY {unit} || sed -i '/^ExecStart=/i Environment=LIVENESS_TRUST_PROXY=1' {unit}",
        "systemctl daemon-reload", "systemctl restart liveness.service", "sleep 3", "systemctl is-active liveness.service"]
    cid = ssm.send_command(InstanceIds=[s["instance_id"]], DocumentName="AWS-RunShellScript", Parameters={"commands": cmds}, TimeoutSeconds=600)["Command"]["CommandId"]
    for _ in range(120):
        time.sleep(3)
        r = ssm.get_command_invocation(CommandId=cid, InstanceId=s["instance_id"])
        if r["Status"] not in ("Pending", "InProgress", "Delayed"):
            out = " ".join(r["StandardOutputContent"].split())[-40:]
            print("update:", r["Status"], "|", out, "|", r["StandardErrorContent"].strip()[:200])
            if r["Status"] != "Success":
                sys.exit(1)
            return
    sys.exit("update: still running; check the instance with SSM")


if __name__ == "__main__":
    if sys.argv[1:] == ["update", "--code-only"]:
        update(code_only=True)
    else:
        {"up": up, "down": down, "update": update}[sys.argv[1]]()
