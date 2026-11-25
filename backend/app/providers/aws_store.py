"""DynamoDB persistence: gallery templates + audit trail. Best-effort mirror of the local files.

The local files stay the source of truth for speed; DynamoDB makes state survive a redeploy and is what
a reviewer can query. A DynamoDB outage never blocks a decision.
"""
import json
import logging
import os
import time

import boto3
from botocore.config import Config

from .. import vault

log = logging.getLogger("liveness.aws")
GALLERY_TABLE = os.environ.get("LIVENESS_GALLERY_TABLE", "liveness-gallery")
AUDIT_TABLE = os.environ.get("LIVENESS_AUDIT_TABLE", "liveness-audit")
ALLOW_PLAINTEXT = os.environ.get("LIVENESS_ALLOW_PLAINTEXT_MIGRATION") == "1"


class AwsStore:
    def __init__(self, region: str | None = None):
        region = region or os.environ.get("AWS_DEFAULT_REGION", "us-east-1")
        cfg = Config(connect_timeout=1.5, read_timeout=2.0, retries={"max_attempts": 1})
        self.ddb = boto3.client("dynamodb", region_name=region, config=cfg)
        self.available = False
        # "configured" = this node is meant to have a central copy (credentials exist). Such a node that cannot reach
        # DynamoDB right now is OFFLINE (fail-safe), not standalone; ping() keeps retrying the connection.
        try:
            self.configured = boto3.Session().get_credentials() is not None
        except Exception:  # noqa: BLE001
            self.configured = False
        self._connect()

    def _connect(self) -> bool:
        try:
            existing = set(self.ddb.list_tables()["TableNames"])
            self._ensure(GALLERY_TABLE, "person_id", None, existing)
            self._ensure(AUDIT_TABLE, "subject", "ts_id", existing)
            self.available = True
        except Exception as e:  # noqa: BLE001
            log.warning("dynamodb unavailable: %s", (getattr(e, "response", None) or {}).get("Error", {}).get("Code", type(e).__name__))
        return self.available

    def _ensure(self, name, pk, sk, existing):
        if name in existing:
            return
        keys = [{"AttributeName": pk, "KeyType": "HASH"}]
        attrs = [{"AttributeName": pk, "AttributeType": "S"}]
        if sk:
            keys.append({"AttributeName": sk, "KeyType": "RANGE"})
            attrs.append({"AttributeName": sk, "AttributeType": "S"})
        self.ddb.create_table(TableName=name, KeySchema=keys, AttributeDefinitions=attrs, BillingMode="PAY_PER_REQUEST")
        self.ddb.get_waiter("table_exists").wait(TableName=name, WaiterConfig={"Delay": 1, "MaxAttempts": 30})

    # ---- gallery ----
    def save_person(self, pid: str, name: str, templates: list, email: str | None = None,
                    role: str | None = None, policy: dict | None = None, totp: str | None = None) -> bool:
        """Synchronous: True only once DynamoDB has the item (the gallery retries anything that returned False)."""
        return self._call(lambda: self.ddb.put_item(TableName=GALLERY_TABLE, Item={
            "person_id": {"S": pid}, "name": {"S": name},
            "templates": {"S": vault.enc_str(json.dumps([t.tolist() for t in templates]))},
            "updated": {"N": str(int(time.time()))}, **({"email": {"S": email}} if email else {}),
            **({"role": {"S": role}} if role else {}),
            **({"policy": {"S": json.dumps(policy)}} if policy else {}),
            **({"totp": {"S": vault.enc_str(totp)}} if totp else {})}))

    def delete_person(self, pid: str) -> bool:
        return self._call(lambda: self.ddb.delete_item(TableName=GALLERY_TABLE, Key={"person_id": {"S": pid}}))

    def load_people(self) -> dict | None:
        """Central gallery, or None if it could not be read completely (never a partial or empty guess)."""
        if not self.available:
            return None
        out, kw = {}, {}
        self.plain_remote = []
        try:
            while True:
                r = self.ddb.scan(TableName=GALLERY_TABLE, **kw)
                for it in r["Items"]:
                    if not vault.is_token(it["templates"]["S"]):
                        # Encryption also gives integrity: only a holder of the data key can write a valid template.
                        # A plaintext one may have been planted by anyone with table write access, so it is refused
                        # unless a one-off migration of pre-encryption data is explicitly enabled.
                        if not ALLOW_PLAINTEXT:
                            log.error("refusing unencrypted central template for %s (set LIVENESS_ALLOW_PLAINTEXT_MIGRATION=1 "
                                      "once to migrate data written before encryption)", it["person_id"]["S"])
                            continue
                        self.plain_remote.append(it["person_id"]["S"])
                    try:
                        out[it["person_id"]["S"]] = {"name": it["name"]["S"], "email": it.get("email", {}).get("S"), "role": it.get("role", {}).get("S"),
                                                      "policy": json.loads(it["policy"]["S"]) if "policy" in it else None,
                                                      "totp": (vault.dec_str(it["totp"]["S"]) if vault.is_token(it["totp"]["S"]) or ALLOW_PLAINTEXT else None) if "totp" in it else None, "templates": json.loads(vault.dec_str(it["templates"]["S"]))}
                    except ValueError as e:      # wrong data key for this item: skip it (that person is not recognised)
                        log.error("cannot decrypt central templates for %s: %s", it["person_id"]["S"], e)
                if "LastEvaluatedKey" not in r:
                    break
                kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]
        except Exception as e:  # noqa: BLE001
            log.warning("load_people failed: %s", type(e).__name__)
            return None
        return out

    # ---- audit ----
    def put_audit(self, rec: dict) -> bool:
        """Synchronous, idempotent (keyed by the record id). Returns False if central is unreachable."""
        if not self.available:
            return False
        item = {"subject": {"S": str(rec.get("subject", "-"))},
                "ts_id": {"S": f"{rec['ts']:.3f}#{rec['id']}"},
                "kind": {"S": rec["kind"]},
                "outcome": {"S": str(rec.get("outcome"))},
                "offline": {"BOOL": bool(rec.get("offline"))},
                "record": {"S": json.dumps(rec, default=float)}}
        try:
            self.ddb.put_item(TableName=AUDIT_TABLE, Item=item)
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("audit write failed: %s", (getattr(e, "response", None) or {}).get("Error", {}).get("Code", type(e).__name__))
            return False

    def ping(self) -> bool:
        """Cheap reachability probe for the connectivity monitor. Retries the first connection if boot was offline."""
        if not self.available:
            return self._connect()
        try:
            self.ddb.describe_table(TableName=GALLERY_TABLE)
            return True
        except Exception:  # noqa: BLE001
            return False

    def _call(self, fn) -> bool:
        if not self.available:
            return False
        try:
            fn()
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("dynamodb write failed: %s", type(e).__name__)
            return False
