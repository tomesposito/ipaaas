# Errand on AWS for one owner

Our AWS deployment uses only the serverless backend in `us-east-1`. It runs the existing Chat → plan → first use → test → pin workflow against the synthetic CRM and warehouse. The owner operates one private workspace. The VM installation and its signed release process remain available separately.

## Open the deployed workspace

Open the workspace link in the **Set up your Errand owner account** email on a computer or phone. Bookmark the workspace URL from the invitation. The redirected Cognito sign-in address is temporary. No local launcher or AWS profile is needed for browser access.

Sign in with the invited email address and the temporary password within seven days. Choose a new password, scan the QR code with an authenticator app and enter the six-digit code. Public registration is disabled. For a forgotten password, use the recovery link on the Cognito page. If you lose your authenticator, contact the AWS operator for a verified MFA reset.

Use **Sign out** in the sidebar to end the browser session. Scheduled jobs keep running. Sessions last at most an hour. An expired form is refused, so reopen the workspace and review it before submitting again.

### Optional IAM console

On the configured Mac, open [Errand.command](Errand.command) or run the following from the repository root with the owner's AWS profile active.

```sh
serverless/.venv/bin/python serverless/console.py
```

Keep the terminal open while using the console. Ctrl-C closes it, and it exits after 30 minutes of inactivity. The Lambda Function URL requires an AWS signature. Use the stack's `BrowserUrl` output for ordinary browser access.

### Try the workspace

1. In **Chat**, submit the prefilled CRM sync and review the plan. The default interval is five minutes. Prefix the request with “Every morning” for 07:00 UTC. Append “, approve each write” to require a decision for each batch.
2. In **Keys**, confirm both test destinations and create the two synthetic keys. No vendor account is needed.
3. Return to **Chat**, approve first use and inspect the sample. Four inputs should yield two accepted records, one rejection and one duplicate. The preview rolls back its destination writes. Review the test and approve the exact pin.
4. **Jobs** shows the pinned digest, next occurrence and completed counts. **Run job** creates a separate occurrence that requires approval in Chat. To stop a job permanently, use its deletion control in Jobs. Deletion removes that job's schedule, approvals and history. The two test connections are shared across jobs.

## How it runs

The API Gateway HTTP API routes browser requests to the web Lambda. The public entry page redirects to a dedicated Cognito Lite pool with required authenticator MFA. Errand uses the authorization code flow with PKCE, validates state, nonce, token signature, issuer, client, type and expiry, then checks the immutable user ID against the operator's owner record. A valid login to a different account grants no workspace access.

The browser receives an opaque Secure, HttpOnly cookie. A separate on-demand table holds hashed session IDs, expiry times and the owner binding. The web role can only write session rows. Every authenticated request checks expiry and the binding, even before DynamoDB removes expired rows. Browser forms require a matching origin and session-specific CSRF token. Sign-out deletes the session and ends Cognito's browser session. The Lambda discards Cognito tokens after login.

The IAM console signs requests for the separate IAM-protected Lambda Function URL. The web function accepts the configured owner's ARN. Both paths use the same forms, broker and approval state machine as the VM. The local console session and AWS credentials stay on the operator's machine. Restrict direct Lambda invocation and administrative access to trusted principals in this account. An identity with direct invocation rights is inside the trust boundary.

EventBridge Scheduler sends a tick to SQS every minute. Decisions and manual triggers also request an immediate wake. The worker checks durable state for due work, so a lost wake can be recovered by the next tick. Delivery is best effort at minute granularity. Missed intervals coalesce. The dead-letter queue holds failed wake messages for 14 days. A missing scheduler heartbeat for three minutes is visible in the console. The worker has a 60-second timeout. Logs expire after seven days.

The build machine compiles the repository's standard and schema-patch Go sources to WASI. A fresh Wasmtime instance sees only the run directory and opaque connection references. The source, dependencies, artifact, runtime, grants, schedule and preview evidence are checked at approval and execution. No arbitrary source uploads, live connector credentials or paid model calls are enabled.

The registry, fixture destination and synthetic vault are short-lived SQLite files during an invocation. They are compressed, encrypted together with AES-GCM and saved as one conditional DynamoDB write. A stale writer cannot publish over a newer revision. A crash before commit discards the local fixture effects with the run. This guarantee depends on every destination being in the snapshot. A live remote connector would need a durable intent and receipt protocol before use.

The snapshot has a 360 KiB compressed limit. Each job keeps its latest 50 settled runs and outstanding approvals. Remove obsolete jobs if the workspace fills. A write conflict returns HTTP 409. Refresh before retrying. The key is a separate standard Parameter Store SecureString at `/errand-serverless/workspace-key`. Both functions can decrypt it. Operators with sufficient account privileges can access this data. This mode does not implement VM-only key custody, a fleet controller, VM fencing, or the VM backup and recovery guarantees.

## Build, test and deploy

From the repository root use Python 3.11+ with a current pip, Go 1.23+, AWS CLI v2 and an authorized AWS profile. The deployment command uses the current stable IAM user as owner. Use the same profile for boto3 and the AWS CLI. The console only requires boto3 and the owner's permissions to get the function URL configuration and invoke the web function and its URL.

```sh
python3 -m venv serverless/.venv
serverless/.venv/bin/python -m pip install -r serverless/requirements-dev.txt
serverless/.venv/bin/python serverless/build.py --jobs-only
serverless/.venv/bin/python -m unittest discover -s serverless -v
serverless/.venv/bin/python serverless/deploy.py --account YOUR_AWS_ACCOUNT_ID
```

The deploy command verifies the Cognito client, pool and Lambda settings, applies Errand's logo and colors, and prints the browser URL. Check that it reaches the sign-in page. For a new pool, run this command once and enter the owner's email at the hidden prompt.

```sh
serverless/.venv/bin/python serverless/deploy.py --account YOUR_AWS_ACCOUNT_ID --invite-owner
```

This separate command creates the owner, conditionally binds the pool and subject, then asks Cognito to send the temporary password. It refuses an existing owner or nonempty pool. Redeployments leave the binding intact. If delivery fails after binding or the invitation expires, verify the bound account in the pool and resend its invitation through Cognito. Avoid deleting or recreating the identity. A replacement has a different subject even with the same email. To revoke browser access immediately, remove that subject's session rows and disable the user in Cognito.

To find the permanent link again, read the service stack output.

```sh
aws cloudformation describe-stacks --region us-east-1 --stack-name errand-serverless --query "Stacks[0].Outputs[?OutputKey=='BrowserUrl'].OutputValue" --output text
```

Deployment checks the account and the existing owner. The `errand-serverless-storage` stack holds the on-demand table and private package bucket. The script creates the encryption key on initial provisioning, checks existing pins, uploads a content-addressed ZIP and updates the `errand-serverless` stack. It checks the deployed code hashes and URL authentication. Keep old packages for rollback. If a release changes the execution closure, the deploy check refuses incompatible pins. Keep the previous deployment or retire the affected fixture jobs and reapprove on the new release.

For existing VM installations, the shared engine and runtime files are part of the execution digest. Follow the [signed upgrade process](../docs/OPERATOR-GUIDE.md) and retain the original runtime for old pins.

To suspend scheduled work without deleting state, disable the schedule named by the **Clock** resource in the service stack and let the work queue drain. Manual wakes still operate. Removing only the service stack stops all compute. The storage stack, encryption key, and old ZIPs persist. Preserve the table and its matching key together. Losing the key makes the snapshot unrecoverable.

## Cost envelope

For one light five-minute fixture job, target less than $1/month of incremental AWS usage before taxes. This is an estimate, not a spending cap. The free allowances are shared across the account. One tick per minute gives 43,200 ticks and up to 8,640 scheduled runs in 30 days. Check [Lambda](https://aws.amazon.com/lambda/pricing/), [Scheduler](https://aws.amazon.com/eventbridge/scheduler/), [SQS](https://aws.amazon.com/sqs/pricing/) and [DynamoDB](https://aws.amazon.com/dynamodb/pricing/) usage after deployment.

Browser sign-in uses [Cognito Lite](https://aws.amazon.com/cognito/pricing/) with authenticator codes and no SMS. Allow for [HTTP API requests](https://aws.amazon.com/api-gateway/pricing/), including anonymous requests, and session reads and writes. The gateway throttles requests. It does not cap spending.

Even at idle the queue pollers, heartbeat writes, snapshot reads, logs and private S3 package consume resources. DynamoDB uses on-demand capacity because this account already has its free provisioned capacity allocated. Workspace writes grow with compressed size. The $0 shown on a job is its model cost. It excludes infrastructure. No EC2, Lightsail, NAT gateway, load balancer or always-on database instance is provisioned.

## Deployment evidence, December 15, 2026

The first AWS rollout ran one manual occurrence with explicit write approval and two unattended scheduled occurrences on the same fixture pin. Each fetched four rows, accepted two, rejected one, dropped one duplicate and committed two. The two scheduled starts exposed drift from rescheduling relative to the worker's start time. The updated worker advances from the prior due time. The local delivery test covers a late tick, missed intervals, failed persistence and duplicate delivery.

After removing the test job and revoking the fixture keys, the updated deployment passed the code hash, scheduler heartbeat and empty failure queue checks. Signed requests to Chat, Jobs and Keys returned HTTP 200. The VM acceptance, reference workload and connector conformance suites passed separately on Linux. No external vendor was contacted by any job.
