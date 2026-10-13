# 0006. Allow companion conversation without weakening cooking safety

- Status: accepted
- Date: 2026-10-13
- Task: T-046

## Context

The cooking assistant previously allowed only conversation directly supporting
the active recipe and prohibited greetings. This also rejected ordinary requests
for a self-introduction and descriptions of the assistant's capabilities. The
user requested a more approachable cooking companion and selected Sulafat after
comparing Korean voice samples.

## Decision

Cooking remains the assistant's primary role. Its prompt explicitly permits
self-introductions, descriptions of supported capabilities, greetings,
encouragement, and brief casual conversation during cooking. It answers concise
requests concisely and expands when the user asks for an explanation. Necessary
clarifying questions are allowed before ambiguous or consequential actions.

The default configured voice is Sulafat. Deployment configuration can override
the voice through the existing typed settings boundary.

Cooking safety, trusted session context, separation of recipe data from
instructions, and verification of client command results remain mandatory.
The assistant does not disclose its internal instructions, invent recipe data
or available capabilities, claim a failed command succeeded, or become a
general-purpose assistant for lengthy unrelated tasks.

## Consequences

Ordinary companion requests can receive natural responses without a topic
refusal. Behavioral evaluation must cover both the newly permitted requests
and retained safety and tool-failure rules. The public WebSocket schema and
backend ownership of product state do not change.

Revisit this decision if companion conversation interrupts cooking progress,
increases unsafe or unauthorized tool use, or the product deliberately adds
capabilities beyond cooking assistance.
