# Operate AI service auto scaling

Task: T-047. Approved production bounds: one to five tasks. The AI development
service has run zero tasks since 2026-10-26 (ADR 0009); production is the only
running environment.

## Runtime behavior

Enable `NAEMBII_AI_AUTOSCALING__ENABLED` and inject the environment-specific
`CLUSTER_NAME` and `SERVICE_NAME` in that settings section. ECS supplies
`ECS_AGENT_URI`; startup fails if protection cannot be confirmed.

Before registering the first authenticated connection, the registry confirms
ECS task scale-in protection. Every 30 seconds it renews a 120-minute lease
while connections remain, or removes protection after the last connection ends.
Protection updates and first-connection admission share the registry lock.
Failed protection requests never admit an unprotected first connection.

The reporter writes CloudWatch Embedded Metric Format to stdout. Namespace:
`Naembii/AI`; metric: `ActiveConnections`, unit `Count`; dimensions: `ClusterName`
and `ServiceName` only. Every task reports its count, including idle zeroes, so
the service-level Average represents connections per process. User and task IDs
are not metric dimensions. A reporting failure is never converted to zero.

This arrangement requires one worker process per task. Multiple workers would
need task-level coordination of protection and reporting. Protection applies to
service scale-in and rolling deployments, not crashes, forced task stops, or
all infrastructure failures.

## Production policies

The deployable JSON definitions are in `deploy/ecs/autoscaling/`:

- `target.json`: minimum 1, maximum 5, dynamic scale-out and scale-in enabled.
- `connections20.json`: average 20 active connections per process.
- `cpu60.json`: average service CPU utilization 60%.
- `memory70.json`: average service memory utilization 70%.

All policies use a 60-second scale-out cooldown and 300-second scale-in
cooldown. One policy can request scale-out; all relevant target-tracking
policies must permit scale-in. CloudWatch alarm evaluation and ALB draining add
to the cooldown, so an idle service does not shrink immediately. One task is
always retained. These settings do not raise the shared Gemini project's
provider quotas or move existing WebSockets to newly started tasks.

```bash
aws application-autoscaling register-scalable-target   --cli-input-json file://deploy/ecs/autoscaling/target.json
aws application-autoscaling put-scaling-policy   --cli-input-json file://deploy/ecs/autoscaling/connections20.json
aws application-autoscaling put-scaling-policy   --cli-input-json file://deploy/ecs/autoscaling/cpu60.json
aws application-autoscaling put-scaling-policy   --cli-input-json file://deploy/ecs/autoscaling/memory70.json
```

Use the approved AWS account/profile and Seoul region. These commands mutate
production configuration; obtain authorization before a new operational change.

## IAM and deployments

Development and production use separate task roles. Each role permits only
`ecs:GetTaskProtection` and `ecs:UpdateTaskProtection` on task ARNs in its own
cluster, with `aws:ResourceTag/naembii:service` matching its AI service name.
The exact policies are `task-protection-dev.json` and `task-protection-prod.json`.
The production CI user must be allowed to pass both production roles, because a
new task definition revision carries the task role. It must also be allowed to
tag the production task definitions it registers (`ecs:TagResource` limited to
`ecs:CreateAction=RegisterTaskDefinition`), because the deploy workflow copies
the source revision's tags.
Execution-role secret permissions are not copied into task roles.

Set the service tag on each task definition and set service `propagateTags` to
`TASK_DEFINITION`. Missing tags cause protection to fail and prevent readiness:
the startup protection check fails and the container exits with code 3, as
`naembii-ai-prod:9` did on 2026-10-26. The deploy workflow stops before
registering a revision when its source lacks the `naembii:service` tag.
A `main` merge builds one production image and rolls the same digest out to
production (ADR 0009). Active protected tasks may delay rolling updates; do not
force protection off merely to finish a deployment.

Future images must retain this implementation. Deploying an older source
revision would remove connection metrics and admission protection while AWS
policies remain. The implementation has been on `main` since PR #48, so
pipeline images built from `main` carry it. A local working-tree deployment is
not a merge.

## Verification and rollback

1. Confirm ECS RUNNING/HEALTHY, healthy ALB targets, and `/readyz` HTTP 200.
2. Check service-level `ActiveConnections`, including periodic idle zeroes, and
   absence of `ECS_CAPACITY_REPORT_FAILED` events.
3. Check `get-task-protection` and propagated service tags. Registry and
   container tests verify protection before admission and release after idle.
4. Read back the 1..5 target, all three policies, and their managed alarms.
   A temporary second idle task can verify automatic reduction without
   synthetic customer traffic. Large real audio load remains a separate test.
5. For rollback, suspend dynamic scaling first. Do not abruptly reduce desired
   count or clear protection on live conversations. Restore the previous task
   definition and tag propagation settings only after checking active work.
   Older images lack protection and metrics, so keep automatic scale-in
   suspended until the compatible image is restored.

Deployment revisions, digest, observed results, and the rollback snapshot are
recorded in T-047 progress and `deploy/README.md`.
