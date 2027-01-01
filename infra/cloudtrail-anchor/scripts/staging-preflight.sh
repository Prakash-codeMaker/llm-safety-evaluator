#!/usr/bin/env bash
# Read-only AWS/Terraform preflight. This script NEVER runs terraform apply.
set -Eeuo pipefail
umask 077

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
MODULE_DIR="$(cd -- "${SCRIPT_DIR}/.." && pwd)"
TFVARS_FILE="${GHOSTCAP_TFVARS_FILE:-${MODULE_DIR}/terraform.tfvars}"
PLAN_DIR="${GHOSTCAP_PLAN_DIR:-${MODULE_DIR}/artifacts}"
PLAN_FILE="${GHOSTCAP_PLAN_FILE:-${PLAN_DIR}/ghostcap-aws-staging.tfplan}"
case "$PLAN_DIR" in /*) ;; *) PLAN_DIR="${MODULE_DIR}/$PLAN_DIR" ;; esac
case "$PLAN_FILE" in /*) ;; *) PLAN_FILE="${MODULE_DIR}/$PLAN_FILE" ;; esac
PLAN_LOG="${PLAN_FILE}.log"

fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
need() { command -v "$1" >/dev/null 2>&1 || fail "Required command not found: $1"; }

: "${GHOSTCAP_EXPECTED_AWS_ACCOUNT_ID:?Set the 12-digit non-production AWS account ID}"
: "${GHOSTCAP_EXPECTED_AWS_REGION:?Set the exact AWS Region for this staging deployment}"
: "${GHOSTCAP_TF_STATE_BUCKET:?Set the pre-created, dedicated Terraform state bucket}"
: "${GHOSTCAP_TF_STATE_KEY:?Set a unique state object key, e.g. ghostcap/staging/cloudtrail-anchor.tfstate}"
: "${GHOSTCAP_TF_STATE_REGION:?Set the Region containing the Terraform state bucket}"

[[ "$GHOSTCAP_EXPECTED_AWS_ACCOUNT_ID" =~ ^[0-9]{12}$ ]] || fail "Expected AWS account ID must be exactly 12 digits"
[[ "$GHOSTCAP_EXPECTED_AWS_REGION" =~ ^[a-z0-9-]+-[0-9]+$ ]] || fail "Expected AWS Region is malformed"
[[ "$GHOSTCAP_TF_STATE_REGION" =~ ^[a-z0-9-]+-[0-9]+$ ]] || fail "Terraform state bucket Region is malformed"
[[ "$GHOSTCAP_TF_STATE_BUCKET" =~ ^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$ ]] || fail "Terraform state bucket name is malformed"
[[ "$GHOSTCAP_TF_STATE_KEY" =~ ^[A-Za-z0-9._/-]+$ ]] || fail "Terraform state key may contain only letters, digits, dot, underscore, slash and hyphen"
[[ "$GHOSTCAP_TF_STATE_KEY" != *..* ]] || fail "Terraform state key must not contain '..'"

need aws
need terraform
need python3
[[ -f "$TFVARS_FILE" ]] || fail "Missing terraform variables file: $TFVARS_FILE (copy terraform.tfvars.example and edit it)"
TFVARS_FILE="$(cd -- "$(dirname -- "$TFVARS_FILE")" && pwd)/$(basename -- "$TFVARS_FILE")"
mkdir -p "$PLAN_DIR" "$(dirname -- "$PLAN_FILE")"
chmod 700 "$PLAN_DIR" "$(dirname -- "$PLAN_FILE")"

# Require a short-lived assumed role in the expected account; reject root and IAM-user sessions.
IDENTITY_JSON="$(aws --region "$GHOSTCAP_EXPECTED_AWS_REGION" sts get-caller-identity --output json)" \
  || fail "AWS STS identity check failed; configure the intended staging deployer role first"
printf '%s' "$IDENTITY_JSON" | python3 -c '
import json, sys
x=json.load(sys.stdin)
expected=sys.argv[1]
account=x.get("Account", "")
arn=x.get("Arn", "")
if account != expected:
    raise SystemExit("AWS account mismatch: expected " + expected + ", received " + (account or "<missing>"))
if ":root" in arn or f":sts::{expected}:assumed-role/" not in arn:
    raise SystemExit("Use a short-lived assumed IAM role in the expected account; root and IAM-user sessions are rejected")
print(f"AWS identity OK: account {account}; assumed role session confirmed")
' "$GHOSTCAP_EXPECTED_AWS_ACCOUNT_ID" || fail "AWS identity is not suitable for isolated staging"

# Validate the separately managed state bucket before Terraform initializes the S3 backend.
LOCATION_JSON="$(aws --region "$GHOSTCAP_TF_STATE_REGION" s3api get-bucket-location --bucket "$GHOSTCAP_TF_STATE_BUCKET" --output json)" \
  || fail "Cannot read Terraform state bucket location"
VERSIONING_JSON="$(aws --region "$GHOSTCAP_TF_STATE_REGION" s3api get-bucket-versioning --bucket "$GHOSTCAP_TF_STATE_BUCKET" --output json)" \
  || fail "Cannot read Terraform state bucket versioning"
PUBLIC_BLOCK_JSON="$(aws --region "$GHOSTCAP_TF_STATE_REGION" s3api get-public-access-block --bucket "$GHOSTCAP_TF_STATE_BUCKET" --output json)" \
  || fail "Cannot read Terraform state bucket public-access block"
ENCRYPTION_JSON="$(aws --region "$GHOSTCAP_TF_STATE_REGION" s3api get-bucket-encryption --bucket "$GHOSTCAP_TF_STATE_BUCKET" --output json)" \
  || fail "Terraform state bucket must have server-side encryption configured"
python3 -c '
import json,sys
location,versioning,public_block,encryption=map(json.loads,sys.argv[1:5])
region=location.get("LocationConstraint") or "us-east-1"
if region != sys.argv[5]: raise SystemExit(f"Terraform state bucket is in {region}, expected {sys.argv[5]}")
if versioning.get("Status") != "Enabled": raise SystemExit("Terraform state bucket versioning must be Enabled")
p=public_block.get("PublicAccessBlockConfiguration", {})
if not all(p.get(k) is True for k in ("BlockPublicAcls","IgnorePublicAcls","BlockPublicPolicy","RestrictPublicBuckets")):
    raise SystemExit("All four Terraform state bucket public-access-block settings must be true")
rules=encryption.get("ServerSideEncryptionConfiguration", {}).get("Rules", [])
algorithms={r.get("ApplyServerSideEncryptionByDefault", {}).get("SSEAlgorithm") for r in rules}
if not algorithms.intersection({"AES256","aws:kms"}): raise SystemExit("Terraform state bucket must use AES256 or aws:kms encryption")
print("Terraform state bucket OK: correct Region, versioning, public-access block and encryption")
' "$LOCATION_JSON" "$VERSIONING_JSON" "$PUBLIC_BLOCK_JSON" "$ENCRYPTION_JSON" "$GHOSTCAP_TF_STATE_REGION" \
  || fail "Terraform state bucket did not pass the safety checks"

# A temporary backend config avoids writing backend settings or credentials to the repository.
BACKEND_CONFIG="$(mktemp)"
trap 'rm -f "$BACKEND_CONFIG"' EXIT
cat > "$BACKEND_CONFIG" <<EOF_BACKEND
bucket = "$GHOSTCAP_TF_STATE_BUCKET"
key = "$GHOSTCAP_TF_STATE_KEY"
region = "$GHOSTCAP_TF_STATE_REGION"
encrypt = true
use_lockfile = true
EOF_BACKEND

terraform -chdir="$MODULE_DIR" fmt -check -recursive || fail "Terraform formatting check failed"
terraform -chdir="$MODULE_DIR" init -input=false -backend-config="$BACKEND_CONFIG" \
  || fail "Terraform backend initialization failed"
terraform -chdir="$MODULE_DIR" validate || fail "Terraform validation failed"

# Read configured values from Terraform itself rather than parsing HCL with ad-hoc shell logic.
tf_string() {
  local expression="$1" raw
  raw="$(printf '%s\n' "$expression" | terraform -chdir="$MODULE_DIR" console -var-file="$TFVARS_FILE" 2>/dev/null)" \
    || fail "Could not evaluate $expression from $TFVARS_FILE"
  printf '%s' "$raw" | python3 -c 'import json,sys; print(json.load(sys.stdin))' \
    || fail "Terraform value $expression is not a valid string"
}

TARGET_REGION="$(tf_string 'var.aws_region')"
OBSERVER_ROLE_ARN="$(tf_string 'var.observer_role_arn')"
ANCHOR_BUCKET="$(tf_string 'var.bucket_name')"
CONTROL_TABLE="$(tf_string 'var.control_plane_table_name')"
RETENTION_DAYS="$(printf '%s\n' 'var.object_lock_retention_days' | terraform -chdir="$MODULE_DIR" console -var-file="$TFVARS_FILE" 2>/dev/null)" \
  || fail "Could not evaluate Object Lock retention"

python3 -c '
import os,re,sys
configured_region,expected_account,arn,retention=sys.argv[1:]
if configured_region != os.environ.get("GHOSTCAP_EXPECTED_AWS_REGION"): raise SystemExit("Terraform aws_region does not match the expected staging Region")
m=re.fullmatch(r"arn:[^:]+:iam::([0-9]{12}):role/.+", arn)
if not m: raise SystemExit("observer_role_arn must be a full IAM role ARN")
if m.group(1) != expected_account: raise SystemExit("Observer role ARN account does not match expected staging account")
try: days=int(float(retention))
except Exception: raise SystemExit("Object Lock retention must be a whole number")
if str(days) != str(retention).strip() and float(retention) != days: raise SystemExit("Object Lock retention must be a whole number")
if not 1 <= days <= 30: raise SystemExit("Staging requires 1-30 days of COMPLIANCE retention; do not use the 10-year production default")
print(f"Terraform target OK: Region {configured_region}; observer role account matches; COMPLIANCE retention {days} days")
' "$TARGET_REGION" "$GHOSTCAP_EXPECTED_AWS_ACCOUNT_ID" "$OBSERVER_ROLE_ARN" "$RETENTION_DAYS" \
  || fail "Terraform staging inputs did not pass the account/Region/retention checks"

[[ "$ANCHOR_BUCKET" != "$GHOSTCAP_TF_STATE_BUCKET" ]] || fail "Anchor bucket and Terraform state bucket must be different"

# The observer role is a runtime identity, not the deployer identity.
ROLE_NAME="${OBSERVER_ROLE_ARN##*/}"
ROLE_JSON="$(aws iam get-role --role-name "$ROLE_NAME" --output json)" \
  || fail "Observer IAM role does not exist or deployer lacks iam:GetRole"
printf '%s' "$ROLE_JSON" | python3 -c '
import json,sys
x=json.load(sys.stdin).get("Role", {})
if x.get("Arn") != sys.argv[1]: raise SystemExit("Observer IAM role ARN differs from terraform.tfvars")
identity=json.loads(sys.argv[2])
caller_arn=identity.get("Arn", "")
current_role=caller_arn.split(":assumed-role/", 1)[1].split("/", 1)[0]
observer_role=sys.argv[1].rsplit("/", 1)[-1]
if current_role == observer_role: raise SystemExit("Use separate IAM roles for Terraform deployment and GHOSTCAP observation")
print("Observer IAM role exists, matches terraform.tfvars, and is separate from the deployer role")
' "$OBSERVER_ROLE_ARN" "$IDENTITY_JSON" || fail "Observer IAM role identity check failed"

# aws_iam_role_policy uses IAM PutRolePolicy, which adds OR updates a named
# inline policy. Refuse to overwrite an identically named policy already on
# the dedicated observer role. The CLI paginates ListRolePolicies by default;
# the checker also rejects any response that still signals truncation.
INLINE_POLICY_NAME="ghostcap-cloudtrail-shared-control-plane"
INLINE_POLICIES_JSON="$(aws iam list-role-policies --role-name "$ROLE_NAME" --output json)" \
  || fail "Cannot list observer-role inline policies; deployer needs iam:ListRolePolicies"
printf '%s' "$INLINE_POLICIES_JSON" | python3 "$SCRIPT_DIR/check-inline-policy-name.py" \
  --policy-name "$INLINE_POLICY_NAME" \
  || fail "Observer role already has the reserved GHOSTCAP inline policy name or the list was incomplete"

# Refuse to reuse an anchor bucket or DynamoDB table: this is a fresh, isolated staging plan.
BUCKETS_JSON="$(aws --region "$GHOSTCAP_EXPECTED_AWS_REGION" s3api list-buckets --output json)" \
  || fail "Cannot list account-owned S3 buckets to prove the staging bucket name is unused"
printf '%s' "$BUCKETS_JSON" | python3 -c '
import json,sys
x=json.load(sys.stdin)
name=sys.argv[1]
if any(b.get("Name")==name for b in x.get("Buckets", [])):
    raise SystemExit("Anchor bucket already exists in the current account")
print("Anchor bucket name is not present in the current account")
' "$ANCHOR_BUCKET" || fail "Anchor bucket uniqueness check failed"

DDB_ERROR="$(mktemp)"
if aws --region "$GHOSTCAP_EXPECTED_AWS_REGION" dynamodb describe-table --table-name "$CONTROL_TABLE" --output json >/dev/null 2>"$DDB_ERROR"; then
  rm -f "$DDB_ERROR"
  fail "DynamoDB control-plane table already exists; choose a fresh staging table name"
else
  if ! grep -q 'ResourceNotFoundException' "$DDB_ERROR"; then
    cat "$DDB_ERROR" >&2
    rm -f "$DDB_ERROR"
    fail "Could not prove the DynamoDB table is absent; check deployer permissions and Region"
  fi
  rm -f "$DDB_ERROR"
  printf 'DynamoDB table name is unused in the target Region\n'
fi

# Save the plan with restrictive permissions; never apply it automatically.
terraform -chdir="$MODULE_DIR" plan -input=false -lock-timeout=60s \
  -var-file="$TFVARS_FILE" -out="$PLAN_FILE" >"$PLAN_LOG" 2>&1 \
  || { tail -n 40 "$PLAN_LOG" >&2; fail "Terraform plan failed; no infrastructure was applied"; }
chmod 600 "$PLAN_FILE" "$PLAN_LOG"

terraform -chdir="$MODULE_DIR" show -json "$PLAN_FILE" | python3 -c '
import json,sys
p=json.load(sys.stdin)
changes=p.get("resource_changes", [])
for item in changes:
    actions=item.get("change", {}).get("actions", [])
    address=item.get("address", "<unknown>")
    action_text="+".join(actions) if actions else "no-op"
    print(f"  {address}: {action_text}")
    if "delete" in actions:
        raise SystemExit("Plan includes deletion/replacement; refusing to call this a safe staging plan")
print(f"Plan summary: {len(changes)} managed resource change records; no delete action detected")
' || fail "Terraform plan contains a delete/replacement or could not be summarized"

printf '\nPREFLIGHT PASSED. No AWS application resources were created or changed.\n'
printf 'Review the saved plan before any apply:\n  %s\n' "$PLAN_FILE"
printf 'Human review command:\n  terraform -chdir="%s" show -no-color "%s"\n' "$MODULE_DIR" "$PLAN_FILE"
printf 'Apply is intentionally NOT run by this script.\n'
