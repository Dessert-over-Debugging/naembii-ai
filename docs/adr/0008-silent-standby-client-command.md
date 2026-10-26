# 0008. Return the assistant to wake-word standby through a silent client command

- Status: accepted
- Date: 2026-10-26
- Task: T-048

## Context

Users end a voice exchange with phrases such as "알았어 종료". The client keeps
listening for a short follow-up window after each completed response, so the
assistant only returns to wake-word standby (DORMANT) after that window closes.
The model usually answers the phrase with a farewell first. A real-model probe on
2026-10-26 (`gemini-3.1-flash-live-preview`, Sulafat) measured that farewell at a
median of 5.6 seconds of speech. The estimated return to standby was a median of
10.6 seconds after the user stopped speaking (first audio, plus speech, plus the
3-second window). The user asked for an immediate return to standby, with
no spoken reply, decided by the model from the user's intent rather than from a
fixed phrase list.

Alternatives considered and rejected:

- Closing the conversation (`assistant.close` or a server-initiated close). This
  ends wake-word standby itself, and shipped apps do not reconnect after a normal
  server close.
- Client-side keyword matching. It cannot separate "종료" from "타이머 종료해줘"
  and does not follow the model's understanding of the conversation.
- Non-blocking function calling with silent scheduling. The deployed Live model
  only supports synchronous function calling.
- Ending the provider turn early (client content, activity injection, closing the
  request queue). Each starts a new turn, pollutes history, or reconnects.
- Prompt-only silence. In the probe the model still spoke after a failed result on
  every run on the deployed model, so silence cannot depend on model compliance.
- A feature flag or capability negotiation for old apps. Shipped apps cannot
  announce support, negotiation would need a new `session.attach` field, and a tool
  hidden from the declaration but referenced by the prompt ends the session when
  the model calls it.

## Decision

Add the argument-free client command `assistant.standby` to the v1 tool-call
union as a backwards-compatible addition (API 1.2.0).

- The tool description and a `[대기 전환]` prompt section tell the model to call
  it, without speaking, when the user clearly means to end the conversation. The
  model judges by meaning, with examples only as guidance. Commands with a target
  ("타이머 종료해줘", "영상 꺼줘"), non-ending phrases, open questions to the user,
  and visibly unsafe situations do not trigger it. The mandatory failure-guidance
  rules exempt this command in all three places they appear.
- When the server enqueues the standby `tool.call`, it silences output in the same
  synchronous step, whatever the client's result (success, failure, or timeout).
  It drops queued assistant audio and stops sending assistant binary audio,
  `response.audio.started`, and `response.transcript`. This lasts until the issuing
  response ends, and for every response until the next `input_audio.started`. A
  response still open when that utterance starts stays silent until it ends. Response
  boundaries (`response.started`, `response.audio.ended` for audio already started,
  `response.completed`) are still sent.
- A standby call observed while a user utterance is open is not issued. With
  client-side activity detection the provider does not generate a new response
  inside an open utterance, so such a call belongs to the previous turn.
- Clients that implement 1.2.0 reply `SUCCEEDED` immediately, flush playback,
  stop listening and show the standby screen. They ignore that response's output
  and do not reopen the follow-up window until their next utterance.

## Consequences

- Shipped apps keep working: they answer the unknown command with
  `UNSUPPORTED_COMMAND`, hear nothing, and reach standby after their existing
  follow-up window. No flag or negotiation is needed, and the prompt can always
  reference the tool.
- Silence is deterministic for old and new apps and no longer depends on the
  model. It also saves downlink audio.
- The provider still generates any hidden farewell. That costs output tokens and
  delays `response.completed`, and the model history keeps speech the user never
  heard. Langfuse records the hidden transcript under a normal `completed` outcome.
- The guarantee has gaps:
  - A call rejected before it is issued (for example with extra arguments) is not
    silenced.
  - Audio already written to the socket cannot be recalled.
  - A stale standby that is observed only after the user's next utterance ended
    can still silence the answer to that utterance, because `tool.call` carries no
    causal marker.
  - In a compound request ("타이머 끄고 종료해"), the confirmation of the other
    command is muted together with the farewell.
- After standby, new apps drop words spoken without the wake word. The follow-up
  window no longer catches them.
- Evidence: in the 2026-10-26 probe, end phrases called the tool 21 of 21 times and
  non-ending phrases never did (84 of 84 correct), on both the deployed model and
  `gemini-3.8-live`. The final repository text passed all 10 targeted cases on the
  deployed model, including two paraphrases outside the examples and one unsafe
  case.
- Revisit when the service moves to `gemini-3.8-live` (non-blocking scheduling may
  let the server end hidden generation, and model behavior must be re-evaluated).
  Also revisit if `tool.call` gains an utterance marker, or if production use shows
  false standby triggers.
