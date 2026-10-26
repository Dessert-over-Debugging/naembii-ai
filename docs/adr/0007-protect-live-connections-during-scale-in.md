# 0007. Protect live AI connections before admitting them to an ECS task

- Status: accepted
- Date: 2026-10-17
- Task: T-047

## Context

The production AI service was fixed at one Fargate task. It has long-lived
WebSocket conversations and a process-local connection limit. Existing load
results showed that connection concurrency could grow while CPU stayed low.
CPU-only target tracking would not express that limit. Terminating a task during
scale-in also ends its in-memory live conversations.

The user approved production auto scaling from one to five tasks, then explicitly
approved the scoped IAM permissions and the code deployment required for live
connection protection and connection-count metrics.

## Decision

Publish active connection counts through CloudWatch Embedded Metric Format,
aggregated by cluster and service. The application registry accepts a platform
protection callback without depending on ECS. The first connection is registered
only after protection is confirmed. The same lock serializes admission and
periodic protection changes. A platform adapter uses the local ECS agent API,
not product databases or developer credentials.

Renew protection while the task has live connections and remove it when idle.
Use separate tagged-task IAM roles for development and production. Production
uses connection-count, CPU, and memory target-tracking policies within the
approved one-to-five bounds. Development verifies the same image at one task.

## Consequences

Automatic scale-in can remove idle capacity without deliberately terminating
live sessions. Protected tasks can postpone rolling deployments and reductions
in actual running capacity. Protection failures reject the first connection
rather than accepting work without protection. Metrics contain counts and
service identity only. Existing public WebSocket messages are unchanged.

The implementation assumes one process per task; multiple workers require
shared task-level coordination. Task protection is not crash recovery or a
provider quota increase. Revisit the design when introducing multiple workers,
a different deployment platform, sustained protection-reporting failures, or
traffic patterns that make average connection targets insufficient.
