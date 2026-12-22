"""Build and update only the personal serverless stack in the requested AWS account."""
import argparse
import base64
import hashlib
import os
import subprocess

import boto3
from botocore.exceptions import ClientError

import build
from state import Store, WORKSPACE

NAME = "errand-serverless"
REGION = "us-east-1"
PARAMETER = f"/{NAME}/workspace-key"


def deploy_stack(cf, stack, template, **params):
    command = ["aws", "cloudformation", "deploy", "--region", REGION, "--stack-name", stack,
               "--template-file", str(build.HERE / template), "--no-fail-on-empty-changeset",
               "--capabilities", "CAPABILITY_IAM", "--tags", "Project=Errand", "Mode=Serverless"]
    if params:
        command.extend(["--parameter-overrides", *(f"{k}={v}" for k, v in params.items())])
    subprocess.run(command, check=True)
    result = cf.describe_stacks(StackName=stack)["Stacks"][0]
    return {o["OutputKey"]: o["OutputValue"] for o in result["Outputs"]}


def provision(session, table, *, new):
    ssm = session.client("ssm")
    db = session.client("dynamodb")
    existing = "Item" in db.get_item(TableName=table, Key=WORKSPACE, ConsistentRead=True)
    if not existing and not new:
        raise SystemExit("Existing stack has no state. Check the table before provisioning.")
    try:
        param = ssm.get_parameter(Name=PARAMETER, WithDecryption=True)["Parameter"]
        key = base64.b64decode(param["Value"], validate=True)
    except ssm.exceptions.ParameterNotFound:
        if existing:
            raise SystemExit("Workspace key missing. Restore it before deploying.")
        key = os.urandom(32)
        ssm.put_parameter(Name=PARAMETER, Type="SecureString", Tier="Standard", Overwrite=False,
                          Value=base64.b64encode(key).decode(), Tags=[{"Key": "Project", "Value": "Errand"}])
    store = Store(db, table, key)
    if not existing:
        store.initialize(300)
    with store.load() as (workspace, _):
        workspace.validate()  # Refuse a rollout which would invalidate existing pins.
        with workspace.tx() as conn:
            for pin, in conn.execute("SELECT DISTINCT json_extract(checkpoint,'$.digest') FROM cards "
                                     "WHERE step IN ('test','patch','pin') AND state='waiting' AND expiry>unixepoch()"):
                workspace.manifest(conn, pin)


def deploy(account):
    session = boto3.Session(region_name=REGION)
    owner = session.client("sts").get_caller_identity()
    if account != owner["Account"]:
        raise SystemExit("AWS account differs from --account.")
    if ":user/" not in owner["Arn"]:
        raise SystemExit("Use the owner's stable IAM user profile for this personal stack.")
    cf = session.client("cloudformation")
    new = False
    try:
        old = cf.describe_stacks(StackName=NAME)["Stacks"][0]
        if not any(p["ParameterKey"] == "OwnerArn" and p["ParameterValue"] == owner["Arn"]
                   for p in old["Parameters"]):
            raise SystemExit("This stack belongs to a different owner.")
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ValidationError" or "does not exist" not in str(exc):
            raise
        new = True
    archive = build.package()
    code = archive.read_bytes()
    checksum = hashlib.sha256(code).digest()
    name = "packages/" + checksum.hex() + ".zip"
    data = deploy_stack(cf, NAME + "-storage", "storage.yaml")
    provision(session, data["StateTable"], new=new)
    session.client("s3").put_object(Bucket=data["Bucket"], Key=name, Body=code, ExpectedBucketOwner=account,
                                    ChecksumSHA256=base64.b64encode(checksum).decode())
    outputs = deploy_stack(cf, NAME, "service.yaml", **data, Package=name, OwnerArn=owner["Arn"])
    client = session.client("lambda")
    for suffix in ("web", "worker"):
        config = client.get_function_configuration(FunctionName=f"{NAME}-{suffix}")
        if config["State"] != "Active" or base64.b64decode(config["CodeSha256"]) != checksum:
            raise SystemExit(f"Unexpected deployment for {suffix}.")
    url = client.get_function_url_config(FunctionName=NAME + "-web")
    if url["AuthType"] != "AWS_IAM" or url["FunctionUrl"] != outputs["Url"]:
        raise SystemExit("Unexpected endpoint configuration.")
    print(f"Verified both functions and IAM URL in {REGION}. Package {checksum.hex()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    deploy(parser.parse_args().account)
