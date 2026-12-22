"""Build and update only the personal serverless stack in the requested AWS account."""
import argparse
import base64
from getpass import getpass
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
LOGIN_CSS = """
.background-customizable { background-color: #EEF0F5; }
.banner-customizable { background-color: #FFFFFF; padding: 28px 20px 18px 20px; }
.logo-customizable { max-width: 70%; max-height: 80px; }
.submitButton-customizable { background-color: #344BD4; color: #FFFFFF; font-size: 16px; }
.submitButton-customizable:hover { background-color: #18223B; color: #FFFFFF; }
.inputField-customizable:focus { border-color: #344BD4; }
"""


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


def check_browser(session, outputs):
    cognito = session.client("cognito-idp")
    pool = outputs["UserPool"]
    client = outputs["ClientId"]
    url = outputs["BrowserUrl"]
    settings = cognito.describe_user_pool(UserPoolId=pool)["UserPool"]
    mfa = cognito.get_user_pool_mfa_config(UserPoolId=pool)
    app = cognito.describe_user_pool_client(UserPoolId=pool, ClientId=client)["UserPoolClient"]
    domain = settings["Domain"] + f".auth.{REGION}.amazoncognito.com"
    config = session.client("lambda").get_function_configuration(FunctionName=NAME + "-web")
    env = config["Environment"]["Variables"]
    expected = {"LOGIN_POOL": pool, "LOGIN_CLIENT": client, "LOGIN_HOST": domain,
                "BROWSER_ORIGIN": url.rstrip("/"), "SESSION_TABLE": outputs["SessionTable"]}
    if (not settings["AdminCreateUserConfig"]["AllowAdminCreateUserOnly"]
            or mfa["MfaConfiguration"] != "ON" or not mfa["SoftwareTokenMfaConfiguration"]["Enabled"]
            or app["AllowedOAuthFlows"] != ["code"] or app["SupportedIdentityProviders"] != ["COGNITO"]
            or app["CallbackURLs"] != [url + "callback"] or app["LogoutURLs"] != [url + "signed-out"]
            or url != f'https://{env["BROWSER_API"]}.execute-api.{REGION}.amazonaws.com/'
            or any(env.get(k) != v for k, v in expected.items())):
        raise SystemExit("Unexpected browser sign-in configuration.")
    return cognito


def invite(session, outputs, email):
    """Bind one administrator-created account. Never trust the first visitor or rebind by email."""
    cognito = check_browser(session, outputs)
    table, pool = outputs["SessionTable"], outputs["UserPool"]
    db = session.client("dynamodb")
    if db.get_item(TableName=table, Key={"id": {"S": "owner"}}, ConsistentRead=True).get("Item"):
        raise SystemExit("An owner is already bound. No invitation was sent.")
    if not email or email.count("@") != 1 or any(c.isspace() for c in email):
        raise SystemExit("Enter the owner's email address.")
    if cognito.list_users(UserPoolId=pool, Limit=1).get("Users"):
        raise SystemExit("The pool is not empty. Check the existing identity before binding an owner.")
    # The only credential delivery is Cognito's invitation to the specified mailbox.
    cognito.admin_create_user(
        UserPoolId=pool, Username=email, MessageAction="SUPPRESS", DesiredDeliveryMediums=["EMAIL"],
        UserAttributes=[{"Name": "email", "Value": email}, {"Name": "email_verified", "Value": "true"}])
    created = cognito.admin_get_user(UserPoolId=pool, Username=email)
    subject = next(a["Value"] for a in created["UserAttributes"] if a["Name"] == "sub")
    db.put_item(TableName=table, ConditionExpression="attribute_not_exists(id)",
                Item={"id": {"S": "owner"}, "pool": {"S": pool}, "subject": {"S": subject}})
    cognito.admin_create_user(UserPoolId=pool, Username=email, MessageAction="RESEND",
                              DesiredDeliveryMediums=["EMAIL"])
    print("Bound the owner. Cognito accepted the email invitation request.")


def deploy(account, invite_owner=False):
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
    if invite_owner:
        if new:
            raise SystemExit("Deploy the service before inviting the owner.")
        outputs = {o["OutputKey"]: o["OutputValue"] for o in old["Outputs"]}
        invite(session, outputs, getpass("Owner email for the Cognito invitation: ").strip())
        return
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
    cognito = check_browser(session, outputs)
    logo = build.HERE.parent / "docs" / "brand" / "logos" / "errand-primary-1200.png"
    cognito.set_ui_customization(UserPoolId=outputs["UserPool"], ClientId=outputs["ClientId"],
                                 CSS=LOGIN_CSS, ImageFile=logo.read_bytes())
    print(f"Verified both functions and IAM URL in {REGION}. Package {checksum.hex()}")
    print("Verified Cognito browser configuration.", outputs["BrowserUrl"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--account", required=True)
    parser.add_argument("--invite-owner", action="store_true",
                        help="Bind the first owner and send an invitation without redeploying")
    args = parser.parse_args()
    deploy(args.account, args.invite_owner)
