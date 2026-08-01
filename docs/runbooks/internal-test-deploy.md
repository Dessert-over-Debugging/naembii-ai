# Internal test deploy — ECS Fargate

> **Current-state note (2026-08-01):** This runbook preserves the original
> internal-test construction procedure, including its pre-domain/plaintext
> assumptions. Do not use it to choose the current environment boundary,
> domain, or shared resources. Read [`deploy/README.md`](../../deploy/README.md)
> first; it owns the live development/internal-test split, DNS migration, image
> promotion rules, and the latest verified AWS snapshot.

Build the internal-test image and run it on ECS so the iOS client can reach the
cooking assistant. The topology, its constraints, and why each one exists are in
[ADR 0002](../adr/0002-internal-test-deployment-on-ecs.md); this runbook is the
procedure only.

**This is not a production deployment.** The image contains a test harness that
mints access tokens and stands in for the backend, the public path is
unencrypted, and the service is expected to be scaled to zero when nobody is
testing.

## Shape of a deploy

Every deploy, by hand or from CI, is the same five steps. Nothing here is
specific to this service:

1. **Build** an image for the target CPU architecture.
2. **Push** it under an immutable tag — the git commit, never `latest`, so that
   "which code is running" has one answer.
3. **Register** a new task definition revision pointing at that tag. Revisions
   are append-only; the previous one stays registered and is the rollback
   target.
4. **Update** the service to the new revision and wait for it to stabilise.
5. **Verify** against the real path a client uses, not only the health check.

## Prerequisites

- `docker` (with buildx), `aws` CLI v2, `git`, `python3`, and `uv`
  (`deploy/build-image` runs under `uv run`, so a host without it fails before
  the script's own checks can report anything useful).
- AWS credentials with permission to use ECR, ECS, ELBv2, IAM, SSM Parameter
  Store, CloudWatch Logs, CloudWatch alarms (`cloudwatch:PutMetricAlarm`), and
  SNS (topic creation and subscription).
- An AI Studio API key for the model.
- A VPC with at least two public subnets in different availability zones (the
  load balancer requires two; Fargate tasks get public IPs so that outbound
  calls to the model provider need no NAT gateway).
- The testers' public egress IP address. Everything below restricts inbound
  access to it, and that restriction is what stands in for TLS and real
  authentication.

Set the shell variables the commands below reuse:

```bash
export AWS_REGION=ap-northeast-2
export AWS_ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"
export PROJECT=naembii-ai-internal-test
export AGENT_MODEL=gemini-3.1-flash-live-preview
export TESTER_CIDR=203.0.113.10/32   # replace with the testers' egress IP
```

## One-time setup

### 1. Image registry

```bash
aws ecr create-repository \
  --repository-name "$PROJECT" \
  --image-tag-mutability IMMUTABLE \
  --image-scanning-configuration scanOnPush=true \
  --region "$AWS_REGION"
```

Immutable tags mean a pushed tag can never be repointed at different bits, so a
task definition revision always describes exactly one build.

### 2. Log group

```bash
aws logs create-log-group --log-group-name "/ecs/${PROJECT}" --region "$AWS_REGION"
aws logs put-retention-policy \
  --log-group-name "/ecs/${PROJECT}" --retention-in-days 7 --region "$AWS_REGION"
```

Retention is deliberately short. Logs must never contain raw audio,
transcripts, or tokens; a short window limits the damage if something slips
through.

### 3. Secrets (SSM Parameter Store)

Secret values live in SSM Parameter Store as `SecureString` parameters under
the default `aws/ssm` key. Decision (2026-08-01): Parameter Store replaces
Secrets Manager going forward — standard parameters are free and nothing in
this deployment needs rotation machinery. ECS injects parameters through the
same `secrets`/`valueFrom` mechanism, so the task-definition template is
unchanged and the `*_SECRET_ARN` variable names stay; they now hold parameter
ARNs.

Write each value to a file first rather than passing it as an argument — a
command-line secret lands in shell history and in the process list.

```bash
umask 077
printf '%s' 'AI-STUDIO-KEY-HERE' > /tmp/google_api_key
aws ssm put-parameter \
  --name "/${PROJECT}/google-api-key" \
  --type SecureString --value "file:///tmp/google_api_key" --region "$AWS_REGION"

# The harness ignores this value, but the service requires it to start.
python3 -c 'import secrets; print(secrets.token_urlsafe(32), end="")' > /tmp/backend_cred
aws ssm put-parameter \
  --name "/${PROJECT}/backend-service-credential" \
  --type SecureString --value "file:///tmp/backend_cred" --region "$AWS_REGION"

# The shared key the app sends to obtain a test token. Without it the harness
# keeps the token endpoint closed, so nobody can connect.
python3 -c 'import secrets; print(secrets.token_urlsafe(32), end="")' > /tmp/test_key
aws ssm put-parameter \
  --name "/${PROJECT}/test-access-key" \
  --type SecureString --value "file:///tmp/test_key" --region "$AWS_REGION"

# The user JWT signing secret, injected into BOTH containers: the harness signs
# access tokens with it and the AI server verifies them locally (HS256). One
# shared parameter is what lets tokens survive task replacement and lets more
# than one task verify each other's tokens. In a real backend integration this
# is the backend's user JWT_SECRET — never its ADMIN_SECRET.
python3 -c 'import secrets; print(secrets.token_urlsafe(32), end="")' > /tmp/user_jwt_secret
aws ssm put-parameter \
  --name "/${PROJECT}/user-jwt-secret" \
  --type SecureString --value "file:///tmp/user_jwt_secret" --region "$AWS_REGION"

rm -f /tmp/google_api_key /tmp/backend_cred /tmp/test_key /tmp/user_jwt_secret

export GOOGLE_API_KEY_SECRET_ARN="$(aws ssm get-parameter \
  --name "/${PROJECT}/google-api-key" --region "$AWS_REGION" \
  --query Parameter.ARN --output text)"
export BACKEND_SERVICE_CREDENTIAL_SECRET_ARN="$(aws ssm get-parameter \
  --name "/${PROJECT}/backend-service-credential" --region "$AWS_REGION" \
  --query Parameter.ARN --output text)"
export HARNESS_TEST_ACCESS_KEY_SECRET_ARN="$(aws ssm get-parameter \
  --name "/${PROJECT}/test-access-key" --region "$AWS_REGION" \
  --query Parameter.ARN --output text)"
export USER_JWT_SECRET_ARN="$(aws ssm get-parameter \
  --name "/${PROJECT}/user-jwt-secret" --region "$AWS_REGION" \
  --query Parameter.ARN --output text)"
```

Read the key back only when you actually need to hand it over, and pass it to
the client developers through a private channel — not a ticket, a commit, or a
group chat that outlives the test. Keeping it out of terminal scrollback matters
because it is the one credential that gates model spend:

```bash
aws ssm get-parameter --with-decryption --name "/${PROJECT}/test-access-key" \
  --query Parameter.Value --output text | pbcopy   # clipboard, not stdout
```

### 4. Execution role

The *execution* role is what ECS itself uses to pull the image, write logs, and
read secrets before the container starts. The container's own code needs no AWS
access here, so no task role is created.

```bash
cat > /tmp/trust.json <<'JSON'
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Principal": { "Service": "ecs-tasks.amazonaws.com" },
    "Action": "sts:AssumeRole"
  }]
}
JSON

aws iam create-role \
  --role-name "${PROJECT}-execution" \
  --assume-role-policy-document file:///tmp/trust.json

aws iam attach-role-policy \
  --role-name "${PROJECT}-execution" \
  --policy-arn arn:aws:iam::aws:policy/service-role/AmazonECSTaskExecutionRolePolicy

# ssm:GetParameters is what the ECS agent calls at container start. The
# default aws/ssm key needs no extra KMS grant; a customer-managed key would
# also need kms:Decrypt.
cat > /tmp/secrets-policy.json <<JSON
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": "ssm:GetParameters",
    "Resource": [
      "${GOOGLE_API_KEY_SECRET_ARN}",
      "${BACKEND_SERVICE_CREDENTIAL_SECRET_ARN}",
      "${HARNESS_TEST_ACCESS_KEY_SECRET_ARN}",
      "${USER_JWT_SECRET_ARN}"
    ]
  }]
}
JSON

aws iam put-role-policy \
  --role-name "${PROJECT}-execution" \
  --policy-name read-internal-test-secrets \
  --policy-document file:///tmp/secrets-policy.json

rm -f /tmp/trust.json /tmp/secrets-policy.json
```

### 5. Network

First find out whether the account already has a usable VPC in this region:

```bash
aws ec2 describe-vpcs --region "$AWS_REGION" \
  --query 'Vpcs[].{VPC:VpcId,CIDR:CidrBlock,Default:IsDefault}' --output table
```

If that lists a VPC with public subnets in two availability zones, reuse it and
skip to "Security groups" below. Otherwise — a sandbox or a fresh account often
has no default VPC — create a minimal one. Everything here is public-subnet
only, which is what lets Fargate tasks reach the model provider without a NAT
gateway.

```bash
export VPC_ID="$(aws ec2 create-vpc --cidr-block 10.0.0.0/16 --region "$AWS_REGION" \
  --tag-specifications "ResourceType=vpc,Tags=[{Key=Name,Value=${PROJECT}}]" \
  --query 'Vpc.VpcId' --output text)"

# DNS names are required for ECR pulls and for the load balancer's own hostname.
aws ec2 modify-vpc-attribute --vpc-id "$VPC_ID" --enable-dns-support --region "$AWS_REGION"
aws ec2 modify-vpc-attribute --vpc-id "$VPC_ID" --enable-dns-hostnames --region "$AWS_REGION"

# Two subnets in different AZs — the load balancer requires at least two.
AZ_A="$(aws ec2 describe-availability-zones --region "$AWS_REGION" \
  --query 'AvailabilityZones[0].ZoneName' --output text)"
AZ_B="$(aws ec2 describe-availability-zones --region "$AWS_REGION" \
  --query 'AvailabilityZones[1].ZoneName' --output text)"

SUBNET_A="$(aws ec2 create-subnet --vpc-id "$VPC_ID" --cidr-block 10.0.1.0/24 \
  --availability-zone "$AZ_A" --region "$AWS_REGION" \
  --tag-specifications "ResourceType=subnet,Tags=[{Key=Name,Value=${PROJECT}-a}]" \
  --query 'Subnet.SubnetId' --output text)"
SUBNET_B="$(aws ec2 create-subnet --vpc-id "$VPC_ID" --cidr-block 10.0.2.0/24 \
  --availability-zone "$AZ_B" --region "$AWS_REGION" \
  --tag-specifications "ResourceType=subnet,Tags=[{Key=Name,Value=${PROJECT}-b}]" \
  --query 'Subnet.SubnetId' --output text)"

# An internet gateway plus a default route is what makes these subnets public.
IGW_ID="$(aws ec2 create-internet-gateway --region "$AWS_REGION" \
  --tag-specifications "ResourceType=internet-gateway,Tags=[{Key=Name,Value=${PROJECT}}]" \
  --query 'InternetGateway.InternetGatewayId' --output text)"
aws ec2 attach-internet-gateway --vpc-id "$VPC_ID" --internet-gateway-id "$IGW_ID" \
  --region "$AWS_REGION"

RTB_ID="$(aws ec2 create-route-table --vpc-id "$VPC_ID" --region "$AWS_REGION" \
  --tag-specifications "ResourceType=route-table,Tags=[{Key=Name,Value=${PROJECT}}]" \
  --query 'RouteTable.RouteTableId' --output text)"
aws ec2 create-route --route-table-id "$RTB_ID" --destination-cidr-block 0.0.0.0/0 \
  --gateway-id "$IGW_ID" --region "$AWS_REGION"
for s in "$SUBNET_A" "$SUBNET_B"; do
  aws ec2 associate-route-table --route-table-id "$RTB_ID" --subnet-id "$s" --region "$AWS_REGION"
done

export SUBNET_IDS="${SUBNET_A},${SUBNET_B}"
echo "VPC=$VPC_ID  SUBNETS=$SUBNET_IDS"
```

#### Security groups

```bash
# Reusing an existing VPC? Set these two yourself before continuing:
# export VPC_ID=vpc-xxxxxxxx
# export SUBNET_IDS=subnet-aaaa,subnet-bbbb   # two public subnets, different AZs

export ALB_SG="$(aws ec2 create-security-group --group-name "${PROJECT}-alb" \
  --description "internal test ALB" --vpc-id "$VPC_ID" --query GroupId --output text)"
export TASK_SG="$(aws ec2 create-security-group --group-name "${PROJECT}-task" \
  --description "internal test task" --vpc-id "$VPC_ID" --query GroupId --output text)"

# Only the testers reach the load balancer. With no TLS on the public path,
# this rule is the primary access control — do not widen it to 0.0.0.0/0.
aws ec2 authorize-security-group-ingress --group-id "$ALB_SG" \
  --protocol tcp --port 80 --cidr "$TESTER_CIDR"

# Only the load balancer reaches the containers.
aws ec2 authorize-security-group-ingress --group-id "$TASK_SG" \
  --protocol tcp --port 8000 --source-group "$ALB_SG"
aws ec2 authorize-security-group-ingress --group-id "$TASK_SG" \
  --protocol tcp --port 8800 --source-group "$ALB_SG"
```

### 6. Load balancer, target groups, listener rules

An Application Load Balancer proxies WebSockets over an HTTP listener with no
extra configuration — it forwards the `Upgrade` handshake as-is.

```bash
export ALB_ARN="$(aws elbv2 create-load-balancer --name "${PROJECT}" \
  --type application --scheme internet-facing \
  --subnets ${SUBNET_IDS//,/ } --security-groups "$ALB_SG" \
  --query 'LoadBalancers[0].LoadBalancerArn' --output text)"

# A voice session is silent for long stretches. uvicorn pings every 20s, which
# refreshes the idle timer, but the deploy does not rely on that default alone.
aws elbv2 modify-load-balancer-attributes --load-balancer-arn "$ALB_ARN" \
  --attributes Key=idle_timeout.timeout_seconds,Value=300

export TG_AI="$(aws elbv2 create-target-group --name "${PROJECT}-ai" \
  --protocol HTTP --port 8000 --vpc-id "$VPC_ID" --target-type ip \
  --health-check-path /readyz --health-check-interval-seconds 15 \
  --query 'TargetGroups[0].TargetGroupArn' --output text)"

export TG_HARNESS="$(aws elbv2 create-target-group --name "${PROJECT}-harness" \
  --protocol HTTP --port 8800 --vpc-id "$VPC_ID" --target-type ip \
  --health-check-path /healthz --health-check-interval-seconds 15 \
  --query 'TargetGroups[0].TargetGroupArn' --output text)"

for tg in "$TG_AI" "$TG_HARNESS"; do
  aws elbv2 modify-target-group-attributes --target-group-arn "$tg" \
    --attributes Key=deregistration_delay.timeout_seconds,Value=30
done

# Everything unrouted is refused, so the mock REST endpoints and the browser
# proxy stay reachable only from inside the task.
export LISTENER_ARN="$(aws elbv2 create-listener --load-balancer-arn "$ALB_ARN" \
  --protocol HTTP --port 80 \
  --default-actions 'Type=fixed-response,FixedResponseConfig={StatusCode=404,ContentType=text/plain,MessageBody=not found}' \
  --query 'Listeners[0].ListenerArn' --output text)"

aws elbv2 create-rule --listener-arn "$LISTENER_ARN" --priority 10 \
  --conditions 'Field=path-pattern,Values=/v1/ai/realtime' \
  --actions "Type=forward,TargetGroupArn=${TG_AI}"

# Exactly the token path, not a prefix: the harness also serves the
# bootstrap stub, mock REST, and a browser proxy, and none of those may be
# reachable from outside the task.
aws elbv2 create-rule --listener-arn "$LISTENER_ARN" --priority 20 \
  --conditions 'Field=path-pattern,Values=/internal-test/v1/access-tokens' \
  --actions "Type=forward,TargetGroupArn=${TG_HARNESS}"

export PUBLIC_BASE_URL="http://$(aws elbv2 describe-load-balancers \
  --load-balancer-arns "$ALB_ARN" --query 'LoadBalancers[0].DNSName' --output text)"
echo "$PUBLIC_BASE_URL"
```

`PUBLIC_BASE_URL` is the address the client uses. Tokens carry no issuer
claim — the AI server verifies them with the shared `user-jwt-secret` alone.

### 7. Memory alarm

ADK holds a session's streamed audio in memory for the life of that session
(T-016), so task memory grows with use rather than settling. This alarm is what
carries that risk while T-016 is open.

```bash
aws sns create-topic --name "${PROJECT}-alerts"
export ALERT_TOPIC_ARN="$(aws sns list-topics \
  --query "Topics[?ends_with(TopicArn, ':${PROJECT}-alerts')].TopicArn" --output text)"
aws sns subscribe --topic-arn "$ALERT_TOPIC_ARN" \
  --protocol email --notification-endpoint you@example.com   # confirm from the mail

aws cloudwatch put-metric-alarm \
  --alarm-name "${PROJECT}-memory" \
  --namespace AWS/ECS --metric-name MemoryUtilization \
  --dimensions "Name=ClusterName,Value=${PROJECT}" "Name=ServiceName,Value=${PROJECT}" \
  --statistic Average --period 300 --evaluation-periods 2 --threshold 80 \
  --comparison-operator GreaterThanThreshold --treat-missing-data notBreaching \
  --alarm-actions "$ALERT_TOPIC_ARN"
```

80% of the task's 2048 MiB across two five-minute periods is a "stop and look"
signal, not a hard limit — if it fires during a long session, end that session
and record how long it ran before deciding whether T-016 blocks longer tests.

### 8. Cluster and service

`create-service` needs a task definition that already exists, so the very first
build happens between these two commands.

```bash
aws ecs create-cluster --cluster-name "$PROJECT"
```

Now run **Build and register a revision** below once, then come back and create
the service:

```bash
aws ecs create-service \
  --cluster "$PROJECT" --service-name "$PROJECT" \
  --task-definition "$PROJECT" --desired-count 1 --launch-type FARGATE \
  --deployment-configuration 'minimumHealthyPercent=0,maximumPercent=100' \
  --health-check-grace-period-seconds 60 \
  --network-configuration "awsvpcConfiguration={subnets=[${SUBNET_IDS}],securityGroups=[${TASK_SG}],assignPublicIp=ENABLED}" \
  --load-balancers \
    "targetGroupArn=${TG_AI},containerName=ai-server,containerPort=8000" \
    "targetGroupArn=${TG_HARNESS},containerName=harness,containerPort=8800"

aws ecs wait services-stable --cluster "$PROJECT" --services "$PROJECT"
```

`create-service` already launches the task, so a first-time operator goes
straight from here to **Verify**. **Roll out** is for later revisions only —
running it now would force a second, pointless deployment.

`minimumHealthyPercent=0` with `maximumPercent=100` makes replacement
stop-before-start: the old task is fully gone before the new one starts. The
original reason — an in-memory harness signing key that overlapping tasks could
not share — is gone now that the signing secret is injected from Parameter
Store, so this setting is only a cost choice (never two paid tasks at once),
not a correctness requirement.

`assignPublicIp=ENABLED` is what lets the task reach the model provider without
a NAT gateway. The task is still not directly reachable: its security group
only accepts traffic from the load balancer.

## Build and register a revision

Run this on the first deploy (from step 8 above) and on every later one.

```bash
# Builds the internal-test stage, runs the repository checks, and pushes to ECR
# under the commit SHA. Run it from the repository root.
./deploy/build-image internal-test --push

export IMAGE_TAG="$(git rev-parse --short HEAD)"
```

`deploy/build-image` owns the build because three of its details are easy to get
wrong by hand and fail in ways that do not name their cause:

- **`--target internal-test` is not optional.** `deploy/Dockerfile` builds two
  images, and the one without `--target` is `production` — which has no harness,
  so nobody could obtain a token or reach the bootstrap stub. The script always
  passes the target.
- **The platform comes from `deploy/ecs/task-definition.json`**, not from the
  build host. An architecture mismatch fails at container start with an exec
  format error.
- **The tag is the commit SHA and the worktree must be clean.** ECR tags are
  immutable, so a tag that does not describe the pushed bits cannot be corrected
  later — only abandoned.

Then register a task definition revision against that tag:

```bash
# Render the committed template. Missing variables fail here rather than
# producing a task definition with a literal "${...}" in it.
python3 -c 'import os,string,sys; sys.stdout.write(string.Template(sys.stdin.read()).substitute(os.environ))' \
  < deploy/ecs/task-definition.json > /tmp/task-definition.rendered.json

aws ecs register-task-definition --cli-input-json file:///tmp/task-definition.rendered.json
```

Registering and rolling out stay manual and separate from the build. A rollout
ends every live session and wakes a service that is deliberately scaled to zero
between tests, so its timing follows the testers' schedule rather than a commit.

To check that an image builds without touching AWS at all — no credentials, no
push, no immutable tag consumed:

```bash
./deploy/build-image internal-test          # or: production
./deploy/build-image production --allow-dirty   # uncommitted work, local only
```

On the first deploy, stop here and go back to step 8 to create the service.

## Roll out

```bash
# --desired-count 1 also restarts a service that was scaled to zero after the
# last test; without it "services-stable" succeeds against an empty service.
aws ecs update-service --cluster "$PROJECT" --service "$PROJECT" \
  --task-definition "$PROJECT" --desired-count 1 --force-new-deployment

aws ecs wait services-stable --cluster "$PROJECT" --services "$PROJECT"
```

A rollout ends every live session: uvicorn closes open WebSockets with code 1012
before the application's own drain runs. Tell testers before rolling out.

The container is given 120 seconds to stop (`stopTimeout`) because the shutdown
path composes three bounds that do not overlap: uvicorn waits up to
`server.graceful_shutdown_timeout_seconds` (30, a code default in `config.py`)
for connection tasks, and only *then* runs the application's lifespan shutdown,
which spends up to `realtime.shutdown_grace_seconds` (15, from `config.yaml`)
draining live runtimes and up to another 15 closing adapter resources. Worst
case is about 60 seconds, so 120 leaves real margin instead of racing
`SIGKILL`. The deployment does not restate those two values — repeating a
default only creates a second place to drift — but changing either one means
rechecking this arithmetic.

## Verify

A green health check is not evidence the assistant works. `/readyz` reports that
adapters are wired, not that the model is reachable — a task with a bad API key
still reports ready and fails every session at `assistant.ready`.

```bash
# 1. Both target groups healthy. Health checks go straight to the container and
#    bypass listener rules, which is why /readyz and /healthz work here while
#    staying unreachable from the internet.
aws elbv2 describe-target-health --target-group-arn "$TG_AI" \
  --query 'TargetHealthDescriptions[].TargetHealth.State'
aws elbv2 describe-target-health --target-group-arn "$TG_HARNESS" \
  --query 'TargetHealthDescriptions[].TargetHealth.State'

# 2. Unrouted paths are refused by the listener, not by the app (expect 404).
curl -sS -o /dev/null -w '%{http_code}\n' "${PUBLIC_BASE_URL}/mock/v1/home"

# 3. Token issuing works end to end (expect 200 and a token). The key goes
#    through the environment, not the command line — arguments are visible to
#    every process on the host.
TEST_KEY="$(aws ssm get-parameter --with-decryption --name "/${PROJECT}/test-access-key" \
  --query Parameter.Value --output text)" \
PUBLIC_BASE_URL="$PUBLIC_BASE_URL" python3 - <<'PY'
import json, os, urllib.request
req = urllib.request.Request(
    f"{os.environ['PUBLIC_BASE_URL']}/internal-test/v1/access-tokens",
    data=json.dumps({"installation_id": "operator-smoke-check"}).encode(),
    headers={"X-Naembii-Test-Key": os.environ["TEST_KEY"], "Content-Type": "application/json"},
    method="POST",
)
print("token issued, expires_in =", json.load(urllib.request.urlopen(req, timeout=10))["expires_in"])
PY

# 4. Startup logs, both containers.
aws logs tail "/ecs/${PROJECT}" --since 10m --follow
```

Both containers healthy means the processes started and their configuration
validated — nothing more. The real acceptance check is end to end: request a
token as above, open `ws://${PUBLIC_BASE_URL#http://}/v1/ai/realtime` with it in
an `Authorization: Bearer` header, send `session.attach`, wait for
`session.attached` then `assistant.ready`, speak one utterance, confirm audio
comes back, and send `assistant.close`.

Reaching `assistant.ready` is the moment worth waiting for: it is the only
signal that the model credential actually works, which `/readyz` cannot tell
you. A real device is not required to get there — macOS can synthesize the
utterance, so the whole path including transcription can be checked from a
laptop:

```bash
say -v Yuna "지금 몇 단계야?" -o /tmp/q.aiff
afconvert -f WAVE -d LEI16@16000 -c 1 /tmp/q.aiff /tmp/q.wav   # contract format
```

Strip the WAV header (Python's `wave` module reads the frames), send them as
binary between `input_audio.started` and `input_audio.ended`, and expect
`input_audio.transcript` to echo the sentence back. What remains untested after
that is only microphone capture on the device itself.

## Rollback

Task definition revisions are immutable and never deleted, so rollback is
pointing the service at the previous number.

```bash
aws ecs describe-services --cluster "$PROJECT" --services "$PROJECT" \
  --query 'services[0].taskDefinition'

aws ecs update-service --cluster "$PROJECT" --service "$PROJECT" \
  --task-definition "${PROJECT}:<previous-revision>"
aws ecs wait services-stable --cluster "$PROJECT" --services "$PROJECT"
```

## Start and stop testing

Scale to zero whenever a test session ends. The service holds a live model
connection per user and bills for it; an idle deployment left running is the
main cost risk here.

```bash
# Stop
aws ecs update-service --cluster "$PROJECT" --service "$PROJECT" --desired-count 0

# Start again on the currently registered revision
aws ecs update-service --cluster "$PROJECT" --service "$PROJECT" --desired-count 1
aws ecs wait services-stable --cluster "$PROJECT" --services "$PROJECT"
```

The signing secret comes from Parameter Store, so tokens survive a task
replacement and remain valid until their own `exp` (15 minutes here). In
practice a client that waited out a stop/start needs a fresh token anyway —
the TTL is shorter than any pause worth scaling to zero for.

To remove everything: delete the memory alarm and the SNS topic, then the
service and cluster, the listener and load balancer, both target groups, the two
security groups, the log group, the parameters, the execution role, and the ECR
repository — in that order. If step 5 created a VPC, delete its route table,
internet gateway (detach first), subnets, and the VPC last; a VPC will refuse to
delete while the load balancer's network interfaces still exist, so let the load
balancer finish deleting before trying.

```bash
aws cloudwatch delete-alarms --alarm-names "${PROJECT}-memory"
aws sns delete-topic --topic-arn "$ALERT_TOPIC_ARN"
```

## Traps this procedure has actually hit

Each of these cost real time on the first run. They are ordered by how easy they
are to miss.

- **A deleted log group does not come back on its own.** The task definition
  names `/ecs/<project>` with a leading slash; a group created as `ecs/<project>`
  is a *different*, permanently empty group, which is what you end up staring at
  in the console. The `awslogs` driver binds at container start and this task
  definition does not set `awslogs-create-group`, so traffic will not recreate
  anything — recreate the group, then `--force-new-deployment` to rebind it.
- **The ECS console cannot finish this service.** Its create-service wizard
  attaches exactly one container to a load balancer, and this task needs two.
  Build the service with `aws ecs create-service` and two `--load-balancers`
  entries, as above.
- **The console task-definition form defaults to X86_64.** The image is ARM64;
  a mismatch fails at container start with an exec format error. The same form
  also attaches a log configuration to the first container only — check the
  second one before registering.
- **`simulate-principal-policy` lies about SSO permission sets.** It reported
  `implicitDeny` for every write action on a role that could in fact create
  everything here. Trust an EC2 `--dry-run` (`Request would have succeeded`) or
  a real call instead.
- **Static credentials in `~/.aws/credentials` beat SSO config.** `aws configure
  sso` writes a *named* profile to `~/.aws/config`, but a stale `[default]` in
  the credentials file still wins and surfaces as `InvalidClientTokenId`. Move
  the credentials file aside, or copy the `sso_*` keys into `[default]`.
- **A sandbox account may have no default VPC**, and its permission set may be
  the only one available — check both before planning the region.

## Known limits

- **The public path is unencrypted, and as deployed it is open to the
  internet.** The load balancer's inbound rule was widened to `0.0.0.0/0` on
  2026-07-27 because pinning every tester's address was too much friction. The
  reasoning offered for that — "only we know the address" — did not survive
  contact: automated scanners were probing the load balancer for leaked `.env`
  files within hours of it being created. They all got 404s, because the image
  genuinely contains no `.env` (the allowlist `.dockerignore` is what earns
  that), and no token means no session. But it does mean **the shared test key
  is the only thing standing between the internet and paid model usage.** Keep
  it off any durable channel, cap the model credential's daily quota, and scale
  to zero between test sessions. This reverses to TLS when the planned domain
  is available.
- **Secret values are SSM `SecureString` parameters under the default
  `aws/ssm` key**, injected by ECS at container start — they no longer appear
  in the task definition itself (the 2026-07-27 plain-environment-variable
  shortcut is retired). Anyone with parameter read access in the account can
  still read them; scope IAM accordingly.
- **Remote diagnosis is thin until T-011.** Application logs carry
  `error_code` and `correlation_id` through the logging `extra` field, which the
  current formatter drops, and handshake-time rejections never reach the client
  as a close code. Expect to read logs alongside the tester rather than from
  them alone.
- **The token-signing secret is shared symmetric material.** The harness and
  the AI server hold the same HS256 secret, so anything that can read the
  `user-jwt-secret` value can mint tokens the AI server accepts. That is the
  accepted trade-off of mirroring the backend's user-token contract; scope ECS
  and Parameter Store read access accordingly and rotate the value after the
  test window.
- **Long sessions grow task memory** (T-016). Watch the memory metric on the
  first full-length session rather than assuming the limit holds.
