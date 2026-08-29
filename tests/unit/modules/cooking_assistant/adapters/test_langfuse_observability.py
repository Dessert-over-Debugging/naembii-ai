"""Langfuse 관측 어댑터가 실제로 내보내는 span 내용을 확인합니다.

호출 횟수가 아니라 SDK가 실어 보내는 속성을 봅니다. 이 어댑터의 계약은
"무엇이 Langfuse 화면에 남는가"이므로, mock 호출만 세면 값이 어긋나는
회귀를 잡지 못합니다.
"""

import asyncio
import json
from collections.abc import Sequence
from typing import Any
from uuid import uuid4

import pytest
from langfuse import Langfuse
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import SecretStr

from naembii_ai.config import LangfuseSettings
from naembii_ai.modules.cooking_assistant.adapters.langfuse_observability import (
    LangfuseCookingAssistantTelemetry,
)
from naembii_ai.modules.cooking_assistant.application.ports import (
    AgentTokenUsage,
    AgentTranscript,
    InteractionOutcome,
)

_INPUT = "langfuse.observation.input"
_OUTPUT = "langfuse.observation.output"
_USAGE = "langfuse.observation.usage_details"
_TYPE = "langfuse.observation.type"


def create_telemetry(
    key: str,
    *,
    transcript_export_enabled: bool = True,
    max_transcript_chars: int = 4000,
    max_usage_snapshots: int = 32,
) -> tuple[LangfuseCookingAssistantTelemetry, Langfuse, InMemorySpanExporter]:
    """테스트마다 격리된 exporter를 가진 관측 인스턴스를 만듭니다.

    SDK가 public_key마다 자원을 공유하므로 테스트별로 다른 키를 씁니다.
    """
    exporter = InMemorySpanExporter()
    client = Langfuse(
        public_key=key,
        secret_key="secret",
        host="http://127.0.0.1:1",
        span_exporter=exporter,
    )
    settings = LangfuseSettings(
        enabled=True,
        public_key=key,
        secret_key=SecretStr("secret"),
        base_url="http://127.0.0.1:1",
        transcript_export_enabled=transcript_export_enabled,
        session_pseudonym_key=SecretStr("k" * 32),
        max_transcript_chars_per_interaction=max_transcript_chars,
        max_usage_snapshots_per_interaction=max_usage_snapshots,
    )
    telemetry = LangfuseCookingAssistantTelemetry(
        client=client,
        settings=settings,
        pseudonymize=lambda value: f"pseudo::{value}",
        model="gemini-live-test",
    )
    return telemetry, client, exporter


def open_connection(telemetry: LangfuseCookingAssistantTelemetry) -> None:
    """검증된 요리 세션 문맥으로 연결 추적을 엽니다."""
    telemetry.begin_connection(
        cooking_session_id="session-1",
        user_id="user-1",
        recipe_title="김치찌개",
        total_steps=5,
    )


def generations(exporter: InMemorySpanExporter) -> Sequence[ReadableSpan]:
    """내보낸 span 중 응답 턴만 도착 순서대로 반환합니다."""
    return [
        span
        for span in exporter.get_finished_spans()
        if (span.attributes or {}).get(_TYPE) == "generation"
    ]


def attribute(span: ReadableSpan, key: str) -> Any:
    """span 속성 하나를 읽습니다."""
    return (span.attributes or {}).get(key)


def user_delta(text: str) -> AgentTranscript:
    return AgentTranscript(source="user", text=text, finished=False)


def user_final(text: str) -> AgentTranscript:
    return AgentTranscript(source="user", text=text, finished=True)


def assistant_delta(text: str) -> AgentTranscript:
    return AgentTranscript(source="assistant", text=text, finished=False)


def assistant_final(text: str) -> AgentTranscript:
    return AgentTranscript(source="assistant", text=text, finished=True)


def assistant_sanitized() -> AgentTranscript:
    """어댑터의 전사 가드가 차단 전환 시점에 내보내는 빈 완료 신호입니다."""
    return AgentTranscript(source="assistant", text="", finished=True, sanitized=True)


def usage(
    prompt: int | None = None,
    response: int | None = None,
    *,
    prompt_by_modality: dict[str, int] | None = None,
    response_by_modality: dict[str, int] | None = None,
    cached: int | None = None,
    thoughts: int | None = None,
    tool_use_prompt: int | None = None,
    total: int | None = None,
) -> AgentTokenUsage:
    """비교에 필요한 값만 채운 사용량 스냅샷을 만듭니다.

    총량은 Provider의 정의(prompt + candidates + tool_use_prompt + thoughts)를
    따릅니다. 원본 스냅샷은 실제 청구와 대조하는 증거라, 여기서 의미가
    어긋나면 그 대조가 성립하지 않습니다. 아무 항목도 없으면 총량도 없습니다.
    """
    reported_total = total
    if reported_total is None:
        counted = sum(part for part in (prompt, response, tool_use_prompt, thoughts) if part)
        reported_total = counted or None
    return AgentTokenUsage(
        prompt_tokens=prompt,
        response_tokens=response,
        total_tokens=reported_total,
        cached_tokens=cached,
        thoughts_tokens=thoughts,
        tool_use_prompt_tokens=tool_use_prompt,
        prompt_tokens_by_modality=prompt_by_modality or {},
        response_tokens_by_modality=response_by_modality or {},
    )


def test_deltas_are_joined_when_the_final_transcript_is_empty() -> None:
    """델타를 보낸 뒤 오는 빈 완료 신호는 모아 둔 전문으로 마감합니다."""
    telemetry, client, exporter = create_telemetry("delta-join")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=2, turn_number=1)
    telemetry.record_transcript(user_delta("소금"))
    telemetry.record_transcript(user_delta(" 얼마나"))
    # 어댑터는 델타를 이미 보냈으면 완료 신호의 텍스트를 비웁니다.
    telemetry.record_transcript(user_final(""))
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_transcript(assistant_delta("한 "))
    telemetry.record_transcript(assistant_final(""))
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    assert attribute(generation, _INPUT) == "소금 얼마나"
    assert attribute(generation, _OUTPUT) == "한 "


def test_final_transcript_without_deltas_is_recorded_in_full() -> None:
    """델타 없이 완료만 오는 발화도 전문을 남깁니다.

    어댑터는 델타를 보냈을 때만 완료 텍스트를 비우므로, 완료 텍스트를
    무시하도록 짜면 이런 발화가 통째로 사라집니다.
    """
    telemetry, client, exporter = create_telemetry("final-only")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    telemetry.record_transcript(user_final("다음 단계"))
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_transcript(assistant_final("네, 다음 단계입니다."))
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    assert attribute(generation, _INPUT) == "다음 단계"
    assert attribute(generation, _OUTPUT) == "네, 다음 단계입니다."


def test_several_finished_segments_in_one_utterance_are_kept() -> None:
    """한 발화 안에서 여러 번 마감되어도 앞 조각을 덮어쓰지 않습니다."""
    telemetry, client, exporter = create_telemetry("multi-segment")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=1, turn_number=1)
    telemetry.record_transcript(user_final("소금 넣었어."))
    telemetry.record_transcript(user_final(" 다음은?"))
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    assert attribute(generations(exporter)[0], _INPUT) == "소금 넣었어. 다음은?"


def test_speech_during_barge_in_does_not_land_in_the_interrupted_response() -> None:
    """끼어들기로 시작한 새 발화는 아직 열려 있는 옛 응답에 섞이지 않습니다.

    발화 시작은 소켓 수신 루프가, 중단 확인은 출력 펌프가 처리하므로 그사이
    구간에는 이전 응답이 열린 채로 새 사용자 전사가 도착합니다.
    """
    telemetry, client, exporter = create_telemetry("barge-in")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=1, turn_number=1)
    telemetry.record_transcript(user_final("이거 언제까지 끓여?"))
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_transcript(assistant_delta("십 분 정도"))
    # 사용자가 끼어듭니다. Provider의 중단 확인은 아직 오지 않았습니다.
    telemetry.begin_utterance(step_index=2, turn_number=2)
    telemetry.record_transcript(user_final("아니 그거 말고"))
    telemetry.end_interaction(outcome="interrupted")
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_transcript(assistant_final("네, 말씀하세요."))
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    interrupted, completed = generations(exporter)
    # 중단된 응답의 입력은 그 응답이 답하던 첫 발화여야 합니다.
    assert attribute(interrupted, _INPUT) == "이거 언제까지 끓여?"
    assert attribute(completed, _INPUT) == "아니 그거 말고"
    # 출력도 같은 경계를 지켜야 합니다. 중단된 응답의 전사도 이제 반출되므로,
    # 귀속이 어긋나면 남의 응답 내용이 그대로 나갑니다.
    assert attribute(interrupted, _OUTPUT) == "십 분 정도"
    assert attribute(completed, _OUTPUT) == "네, 말씀하세요."


def test_interrupted_response_keeps_its_transcript_usage_and_outcome() -> None:
    """중단된 응답도 그때까지 받은 전사와 사용량을 중단 결말과 함께 남깁니다.

    어떤 응답 도중 끼어들었는지는 이 텍스트가 있어야 읽힙니다. 전달되지 않은
    응답이라는 사실은 `outcome`·`status_message`가 말하므로 별도 표식은 두지
    않습니다.
    """
    telemetry, client, exporter = create_telemetry("interrupted")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=3, turn_number=1)
    telemetry.record_transcript(user_final("계속 말해줘"))
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_transcript(assistant_delta("먼저 양파를"))
    telemetry.record_token_usage(usage(prompt=3, response=2))
    telemetry.end_interaction(outcome="interrupted")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    assert attribute(generation, _OUTPUT) == "먼저 양파를"
    assert attribute(generation, "langfuse.observation.metadata.outcome") == "interrupted"
    assert attribute(generation, "langfuse.observation.status_message") == "interrupted"
    assert attribute(generation, _USAGE) == '{"input_other": 3, "output_other": 2}'
    # 입력은 남깁니다. 사용자가 무엇을 물었는지가 중단을 읽는 근거입니다.
    assert attribute(generation, _INPUT) == "계속 말해줘"


def test_interrupted_response_without_a_transcript_sends_no_output() -> None:
    """받은 전사가 없으면 중단돼도 output을 만들지 않고 결말만 남깁니다."""
    telemetry, client, exporter = create_telemetry("interrupted-empty")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=3, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.end_interaction(outcome="interrupted")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    assert attribute(generation, _OUTPUT) is None
    assert attribute(generation, "langfuse.observation.metadata.outcome") == "interrupted"


def test_interrupted_outcome_can_carry_a_complete_transcript() -> None:
    """`interrupted`는 텍스트가 생성 도중 잘렸다는 뜻이 아닙니다.

    런타임은 Provider가 끝낸 턴이라도 클라이언트 발화 시작이 그 응답을 이미
    무효화했다면 중단으로 마감합니다(`connection_lifecycle`의 늦은 완료 경로).
    그때 버퍼에는 전문이 들어 있고, 그대로 남깁니다. 그래서 결말만 보고
    "여기서 잘렸다"고 읽으면 안 됩니다(모듈 AGENTS.md).
    """
    telemetry, client, exporter = create_telemetry("interrupted-complete")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=2, turn_number=1)
    telemetry.record_transcript(user_final("다음 단계 알려줘"))
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_transcript(assistant_delta("양파를 볶은 뒤 "))
    telemetry.record_transcript(assistant_delta("마늘을 넣으세요."))
    # Provider가 턴을 끝내 전문을 다시 실어 보냈습니다(델타가 있었으므로 빈 완료).
    telemetry.record_transcript(assistant_final(""))
    telemetry.end_interaction(outcome="interrupted")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    assert attribute(generation, _OUTPUT) == "양파를 볶은 뒤 마늘을 넣으세요."
    assert attribute(generation, "langfuse.observation.metadata.outcome") == "interrupted"


def test_only_the_increase_since_the_last_reading_is_charged() -> None:
    """Provider 값은 이번 턴이 쓴 양이 아니라 세션 문맥의 크기입니다.

    수도 계량기와 같아서, 새로 쓴 양은 숫자가 아니라 직전 검침과의 차이입니다.
    그대로 더하면 같은 대화 이력을 턴마다 다시 세게 됩니다(실측 2.76배).
    """
    telemetry, client, exporter = create_telemetry("usage-meter")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_token_usage(usage(prompt=10, response=4))
    telemetry.record_token_usage(usage(prompt=30, response=6))
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    # 입력은 계량기라 10 + (30-10) = 30.
    # 출력은 턴별 값이라 그대로 4 + 6 = 10 (여기에 계량기를 대면 값이 깎입니다).
    assert json.loads(attribute(generation, _USAGE)) == {"input_other": 30, "output_other": 10}
    # 원본 계량기 값은 대조 근거라 해석하지 않고 그대로 남깁니다.
    snapshots = attribute(generation, "langfuse.observation.metadata.usage_snapshots")
    assert '"prompt": 10' in snapshots
    assert '"prompt": 30' in snapshots


def test_a_shrinking_meter_charges_nothing_and_lowers_the_baseline() -> None:
    """컨텍스트 압축이 걸리면 계량기가 뒤로 갑니다.

    음수를 기록하면 총량이 어긋나므로 0으로 두되, 기준선은 새 값으로 낮춰야
    다음 차이가 그 지점부터 계산됩니다.
    """
    telemetry, client, exporter = create_telemetry("usage-compression")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_token_usage(usage(prompt=100, prompt_by_modality={"TEXT": 100}))
    # 총량이 줄면서 분해도 사라집니다. 항목별로 재면 미분류가 0에서 새로 40
    # 오른 것처럼 보여 이중으로 잡힙니다 — 원본 수치로 재야 0이 됩니다.
    telemetry.record_token_usage(usage(prompt=40))
    telemetry.record_token_usage(usage(prompt=60))
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    # 100 + 0(압축) + (60-40) = 120. 기준선을 낮추지 않으면 마지막이 0이 되고,
    # 항목별로 쟀다면 압축 뒤 미분류가 40 더 붙어 160이 됐을 것입니다.
    assert json.loads(attribute(generation, _USAGE)) == {"input_text": 100, "input_other": 20}


def test_negative_usage_values_are_ignored() -> None:
    """모델이 보고한 값은 신뢰하지 않으므로 음수는 더하지 않습니다.

    두 번째 스냅샷은 prompt와 그에 딸린 total이 음수라 둘 다 버려지고,
    정상인 response만 더해집니다. 항목마다 따로 판정합니다.
    """
    telemetry, client, exporter = create_telemetry("usage-negative")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_token_usage(usage(prompt=5, response=1))
    telemetry.record_token_usage(usage(prompt=-100, response=3))
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    # prompt는 음수라 항목 자체가 없고, 출력은 계량하지 않으므로 1 + 3 = 4입니다.
    assert attribute(generations(exporter)[0], _USAGE) == '{"input_other": 5, "output_other": 4}'


def test_usage_snapshot_count_is_capped_without_losing_the_total() -> None:
    """스냅샷 상한을 넘겨도 합계는 계속 누적됩니다."""
    telemetry, client, exporter = create_telemetry("usage-cap", max_usage_snapshots=2)
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())
    for reading in range(1, 6):
        telemetry.record_token_usage(usage(prompt=reading, response=reading))
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    # 입력 계량기는 1→5로 올라 5, 출력은 턴별이라 1+2+3+4+5 = 15입니다.
    # (스냅샷 보관은 2개까지지만 합계는 잘리지 않습니다.)
    assert attribute(generation, _USAGE) == '{"input_other": 5, "output_other": 15}'
    assert attribute(generation, "langfuse.observation.metadata.usage_snapshots_truncated") is True


def test_usage_without_an_open_response_is_kept_on_the_connection() -> None:
    """턴 경계 밖에서 온 사용량도 버리지 않고 연결에 남깁니다."""
    telemetry, client, exporter = create_telemetry("usage-orphan")
    open_connection(telemetry)
    telemetry.record_token_usage(usage(prompt=7, response=3))
    telemetry.end_connection(outcome="completed")
    client.flush()

    connection = next(
        span
        for span in exporter.get_finished_spans()
        if (span.attributes or {}).get(_TYPE) == "span"
    )
    unattributed = attribute(connection, "langfuse.observation.metadata.unattributed_usage")
    assert '"input_other": 7' in unattributed


@pytest.mark.parametrize("outcome", ["completed", "interrupted"])
def test_transcript_export_disabled_sends_no_text_but_keeps_usage(
    outcome: InteractionOutcome,
) -> None:
    """kill switch를 내리면 텍스트만 빠지고 운영 지표는 남습니다."""
    telemetry, client, exporter = create_telemetry(
        f"no-export-{outcome}", transcript_export_enabled=False
    )
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=1, turn_number=1)
    telemetry.record_transcript(user_final("비밀 이야기"))
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_transcript(assistant_final("비밀 답변"))
    telemetry.record_token_usage(usage(prompt=3, response=2))
    telemetry.end_interaction(outcome=outcome)
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    assert attribute(generation, _INPUT) is None
    assert attribute(generation, _OUTPUT) is None
    assert attribute(generation, _USAGE) == '{"input_other": 3, "output_other": 2}'
    assert attribute(generation, "langfuse.observation.metadata.step_index") == 1


@pytest.mark.parametrize("outcome", ["completed", "interrupted"])
def test_transcript_over_the_limit_is_truncated_and_marked(outcome: InteractionOutcome) -> None:
    """연결별 메모리를 지키되, 잘렸다는 사실을 숨기지 않습니다.

    길이 상한은 중단과 무관한 원인이므로 두 결말에서 같게 남아야 합니다.
    """
    telemetry, client, exporter = create_telemetry(f"truncate-{outcome}", max_transcript_chars=5)
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    telemetry.record_transcript(user_final("가나다라마바사"))
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_transcript(assistant_delta("아자차카타파하"))
    telemetry.end_interaction(outcome=outcome)
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    assert attribute(generation, _INPUT) == "가나다라마"
    assert attribute(generation, _OUTPUT) == "아자차카타"
    assert attribute(generation, "langfuse.observation.metadata.input_truncated") is True
    assert attribute(generation, "langfuse.observation.metadata.output_truncated") is True


@pytest.mark.parametrize("outcome", ["completed", "interrupted"])
def test_sanitized_response_keeps_delivered_text_and_marks_the_fact(
    outcome: InteractionOutcome,
) -> None:
    """가드 발동 응답은 차단 직전까지 전달된 텍스트와 발동 표식을 함께 남깁니다.

    사용자 결정: Langfuse는 개발자 전용 관측이고 버퍼에는 가드를 통과해
    이미 클라이언트로 나간 조각만 있으므로, 소급 삭제 없이 진단 근거로
    보존합니다. 빈 완료 신호는 기존 commit("") 경로로 델타를 확정합니다.
    가드 발동은 중단과 무관한 원인이므로 두 결말에서 같게 남아야 합니다.
    """
    telemetry, client, exporter = create_telemetry(f"sanitized-keep-{outcome}")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=1, turn_number=1)
    telemetry.record_transcript(user_final("일시정지 해줘"))
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_transcript(assistant_delta("네, 영상을"))
    telemetry.record_transcript(assistant_sanitized())
    telemetry.end_interaction(outcome=outcome)
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    assert attribute(generation, _INPUT) == "일시정지 해줘"
    # 차단 직전까지 사용자가 실제로 들은 부분이 그대로 남습니다.
    assert attribute(generation, _OUTPUT) == "네, 영상을"
    sanitized = attribute(generation, "langfuse.observation.metadata.output_transcript_sanitized")
    assert sanitized is True


def test_sanitized_turn_preserves_already_committed_segments() -> None:
    """문장 단위로 이미 마감된 구간과 미마감 델타 모두 발동 후에도 남습니다."""
    telemetry, client, exporter = create_telemetry("sanitized-committed")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=1, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_transcript(assistant_final("첫 문장은 이미 마감됐습니다."))
    telemetry.record_transcript(assistant_delta("둘째 문장"))
    telemetry.record_transcript(assistant_sanitized())
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    assert attribute(generation, _OUTPUT) == "첫 문장은 이미 마감됐습니다.둘째 문장"
    sanitized = attribute(generation, "langfuse.observation.metadata.output_transcript_sanitized")
    assert sanitized is True


def test_sanitized_fact_is_marked_even_when_transcript_export_is_disabled() -> None:
    """전사를 내보내지 않는 배포에서도 차단 사실은 운영 지표로 남습니다."""
    telemetry, client, exporter = create_telemetry(
        "sanitized-no-export", transcript_export_enabled=False
    )
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=1, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_transcript(assistant_sanitized())
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    assert attribute(generation, _OUTPUT) is None
    sanitized = attribute(generation, "langfuse.observation.metadata.output_transcript_sanitized")
    assert sanitized is True


def test_utterance_without_a_response_is_recorded_separately() -> None:
    """응답으로 이어지지 않은 발화도 사라지지 않습니다."""
    telemetry, client, exporter = create_telemetry("orphan-utterance")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=4, turn_number=1)
    telemetry.record_transcript(user_final("혼잣말"))
    telemetry.end_connection(outcome="client_disconnected")
    client.flush()

    events = [
        span
        for span in exporter.get_finished_spans()
        if span.name == "user-utterance-without-response"
    ]
    assert attribute(events[0], _INPUT) == "혼잣말"


def test_identifiers_leave_only_as_pseudonyms() -> None:
    """원본 요리 세션·사용자 식별자는 span에 실리지 않습니다."""
    telemetry, client, exporter = create_telemetry("pseudonym")
    open_connection(telemetry)
    telemetry.end_connection(outcome="completed")
    client.flush()

    attributes = dict(exporter.get_finished_spans()[0].attributes or {})
    # 원본이 아니라 가명화 함수를 통과한 값이 실려야 합니다. 실제 배포에서는
    # 이 함수가 HMAC이라 원본을 되짚을 수 없습니다.
    assert attributes["session.id"] == "pseudo::session-1"
    assert attributes["user.id"] == "pseudo::user-1"


@pytest.mark.parametrize(
    "trigger",
    [
        lambda telemetry: telemetry.begin_utterance(step_index=0, turn_number=1),
        lambda telemetry: telemetry.begin_interaction(interaction_id=uuid4()),
        lambda telemetry: telemetry.record_transcript(user_final("x")),
        lambda telemetry: telemetry.record_token_usage(usage(prompt=1)),
        lambda telemetry: telemetry.end_interaction(outcome="completed"),
        lambda telemetry: telemetry.end_connection(outcome="completed"),
    ],
)
def test_recording_never_raises_when_the_sdk_fails(trigger: Any) -> None:
    """SDK가 무너져도 음성 루프를 막지 않습니다."""
    telemetry, _client, _exporter = create_telemetry("sdk-failure")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())

    def explode(*args: object, **kwargs: object) -> None:
        raise RuntimeError("SDK is down")

    # 열린 generation과 연결 span 양쪽의 기록 경로를 모두 막습니다.
    telemetry._interaction.generation.update = explode  # type: ignore[union-attr]
    telemetry._connection.update = explode  # type: ignore[union-attr]
    telemetry._connection.start_observation = explode  # type: ignore[union-attr]
    telemetry._connection.create_event = explode  # type: ignore[union-attr]

    trigger(telemetry)
    # 한 번 깨지면 이후 호출도 조용히 지나갑니다.
    telemetry.record_transcript(user_final("이후 입력"))
    telemetry.end_connection(outcome="internal_error")


def test_generation_is_closed_even_when_writing_its_result_fails() -> None:
    """값을 적지 못해도 span은 닫아야 그 발화가 화면에서 사라지지 않습니다."""
    telemetry, client, exporter = create_telemetry("close-on-update-failure")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())

    def explode(*args: object, **kwargs: object) -> None:
        raise RuntimeError("update rejected")

    telemetry._interaction.generation.update = explode  # type: ignore[union-attr]
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="internal_error")
    client.flush()

    # 끝내지 않은 span은 exporter가 내보내지 않으므로, 존재 자체가 증거입니다.
    assert len(generations(exporter)) == 1


async def test_failure_in_a_child_task_leaves_propagation_for_the_owner_to_close() -> None:
    """전파 문맥은 이것을 연 태스크에서만 나옵니다.

    기록 실패는 출력 펌프 태스크에서도 일어나는데, 거기서 문맥을 닫으면
    detach가 엉뚱한 문맥에 걸리고 소유 태스크는 닫을 기회를 잃습니다.
    필드가 아니라, 소유 태스크에서 만든 span에 속성이 붙는지로 확인합니다.
    """
    telemetry, client, exporter = create_telemetry("child-task-failure")
    # 여기가 소유 태스크입니다(실제로는 연결 수명주기 태스크).
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)

    def explode(*args: object, **kwargs: object) -> None:
        raise RuntimeError("SDK is down")

    telemetry._connection.start_observation = explode  # type: ignore[union-attr]

    async def output_pump() -> None:
        # 출력 펌프에 해당하는 자식 태스크에서 기록이 깨집니다.
        telemetry.begin_interaction(interaction_id=uuid4())

    await asyncio.create_task(output_pump())
    assert telemetry._broken is True

    # 자식이 문맥을 닫지 않았으므로 소유 태스크에는 아직 살아 있어야 합니다.
    before = client.start_observation(name="probe-before", as_type="span")
    before.end()

    # 깨진 뒤에도 소유 태스크의 마지막 정리는 반드시 실행됩니다.
    telemetry.end_connection(outcome="internal_error")

    after = client.start_observation(name="probe-after", as_type="span")
    after.end()
    client.flush()

    probes = {
        span.name: dict(span.attributes or {})
        for span in exporter.get_finished_spans()
        if span.name.startswith("probe-")
    }
    assert probes["probe-before"]["session.id"] == "pseudo::session-1"
    assert "session.id" not in probes["probe-after"]


def test_usage_before_any_response_keeps_its_raw_snapshot() -> None:
    """귀속에 실패한 사용량도 원본 스냅샷을 남깁니다.

    총량 대조의 근거라 귀속 여부와 무관하게 남아야 합니다.
    """
    telemetry, client, exporter = create_telemetry("orphan-usage-snapshot")
    open_connection(telemetry)
    telemetry.record_token_usage(usage(prompt=9, response=1))
    telemetry.end_connection(outcome="completed")
    client.flush()

    connection = next(
        span
        for span in exporter.get_finished_spans()
        if (span.attributes or {}).get(_TYPE) == "span"
    )
    snapshots = attribute(connection, "langfuse.observation.metadata.unattributed_usage_snapshots")
    assert '"prompt": 9' in snapshots


def test_connection_span_is_closed_even_when_writing_its_outcome_fails() -> None:
    """연결 결말을 적지 못해도 추적 전체가 사라지면 안 됩니다."""
    telemetry, client, exporter = create_telemetry("connection-close-failure")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.end_interaction(outcome="completed")

    def explode(*args: object, **kwargs: object) -> None:
        raise RuntimeError("update rejected")

    telemetry._connection.update = explode  # type: ignore[union-attr]
    telemetry.end_connection(outcome="completed")
    client.flush()

    names = [span.name for span in exporter.get_finished_spans()]
    assert "cooking-assistant-connection" in names
    assert "assistant-response" in names


def test_snapshot_without_countable_fields_is_still_exported() -> None:
    """합계에 못 들어가는 스냅샷도 대조 증거라 남겨야 합니다."""
    telemetry, client, exporter = create_telemetry("cached-only-usage")
    open_connection(telemetry)
    telemetry.record_token_usage(
        AgentTokenUsage(
            prompt_tokens=None,
            response_tokens=None,
            total_tokens=None,
            cached_tokens=64,
            thoughts_tokens=None,
            tool_use_prompt_tokens=None,
            prompt_tokens_by_modality={},
            response_tokens_by_modality={},
        )
    )
    telemetry.end_connection(outcome="completed")
    client.flush()

    connection = next(
        span
        for span in exporter.get_finished_spans()
        if (span.attributes or {}).get(_TYPE) == "span"
    )
    snapshots = attribute(connection, "langfuse.observation.metadata.unattributed_usage_snapshots")
    assert '"cached": 64' in snapshots


def test_unattributed_snapshot_cap_is_marked() -> None:
    """연결 단위 스냅샷도 잘렸다는 사실을 숨기지 않습니다."""
    telemetry, client, exporter = create_telemetry("orphan-cap", max_usage_snapshots=1)
    open_connection(telemetry)
    for _ in range(3):
        telemetry.record_token_usage(usage(prompt=1, response=1))
    telemetry.end_connection(outcome="completed")
    client.flush()

    connection = next(
        span
        for span in exporter.get_finished_spans()
        if (span.attributes or {}).get(_TYPE) == "span"
    )
    assert (
        attribute(
            connection,
            "langfuse.observation.metadata.unattributed_usage_snapshots_truncated",
        )
        is True
    )


def tool_observations(exporter: InMemorySpanExporter) -> Sequence[ReadableSpan]:
    """내보낸 span 중 도구 호출만 도착 순서대로 반환합니다."""
    return [span for span in exporter.get_finished_spans() if span.name.startswith("tool:")]


def succeeded(step_index: int = 2) -> dict[str, Any]:
    """클라이언트가 성공을 회신했을 때 모델이 받는 결과입니다."""
    return {
        "status": "SUCCEEDED",
        "error_code": None,
        "client_state": {"current_step_index": step_index, "playback_state": "PLAYING"},
    }


def failed(error_code: str) -> dict[str, Any]:
    """브리지가 거절했을 때 모델이 받는 결과입니다."""
    return {"status": "FAILED", "error_code": error_code, "client_state": None}


def test_tool_call_is_recorded_under_the_response_that_issued_it() -> None:
    """무엇을 묻고 무엇을 받았는지가 그 응답 아래에 한 쌍으로 남아야 합니다."""
    telemetry, client, exporter = create_telemetry("tool-success")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=2, turn_number=1)
    interaction_id = uuid4()
    telemetry.begin_interaction(interaction_id=interaction_id)
    telemetry.record_tool_call(
        name="player.seek",
        arguments={"position_ms": 42000},
        result=succeeded(step_index=3),
        interaction_id=interaction_id,
        duration_seconds=0.081,
    )
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    (tool,) = tool_observations(exporter)
    assert attribute(tool, _TYPE) == "tool"
    assert attribute(tool, _INPUT) == '{"position_ms": 42000}'
    assert '"status": "SUCCEEDED"' in attribute(tool, _OUTPUT)
    assert attribute(tool, "langfuse.observation.metadata.command_name") == "player.seek"
    # SDK가 metadata 값을 문자열로 옮기므로 숫자로 되읽어 비교합니다.
    assert float(attribute(tool, "langfuse.observation.metadata.duration_seconds")) == 0.081
    # 응답 generation의 자식이어야 한 화면에서 읽힙니다.
    generation = generations(exporter)[0]
    assert tool.parent is not None
    assert tool.parent.span_id == generation.context.span_id


@pytest.mark.parametrize(
    "error_code",
    ["INVALID_ARGUMENTS", "STEP_NOT_IN_RECIPE", "CLIENT_TIMEOUT", "INTERRUPTED_BY_USER"],
)
def test_rejected_tool_call_keeps_its_reason(error_code: str) -> None:
    """거절 사유가 대화와 끊기지 않고 그 응답 아래에 남아야 합니다."""
    telemetry, client, exporter = create_telemetry(f"tool-reject-{error_code}")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    interaction_id = uuid4()
    telemetry.begin_interaction(interaction_id=interaction_id)
    telemetry.record_tool_call(
        name="cooking.step.go_to",
        arguments={"step_index": 99},
        result=failed(error_code),
        interaction_id=interaction_id,
        duration_seconds=0.002,
    )
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    (tool,) = tool_observations(exporter)
    assert attribute(tool, "langfuse.observation.metadata.error_code") == error_code
    assert attribute(tool, "langfuse.observation.status_message") == error_code
    # 실패한 명령은 화면에서 눈에 띄어야 합니다.
    assert attribute(tool, "langfuse.observation.level") == "WARNING"


def test_tool_call_finishing_after_its_response_is_kept_on_the_connection() -> None:
    """시간 초과·끼어들기 취소는 응답이 닫힌 뒤에 끝납니다.

    귀속할 응답이 없다고 버리면, 정작 오래 걸린 명령의 기록이 사라집니다.
    """
    telemetry, client, exporter = create_telemetry("tool-after-response")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=1, turn_number=1)
    interaction_id = uuid4()
    telemetry.begin_interaction(interaction_id=interaction_id)
    telemetry.end_interaction(outcome="interrupted")
    telemetry.record_tool_call(
        name="timer.start",
        arguments={"duration_ms": 300000},
        result=failed("INTERRUPTED_BY_USER"),
        interaction_id=interaction_id,
        duration_seconds=1.5,
    )
    telemetry.end_connection(outcome="completed")
    client.flush()

    (tool,) = tool_observations(exporter)
    connection = next(
        span
        for span in exporter.get_finished_spans()
        if (span.attributes or {}).get(_TYPE) == "span"
    )
    assert tool.parent is not None
    assert tool.parent.span_id == connection.context.span_id


def test_tool_call_content_follows_the_export_switch() -> None:
    """스위치를 내리면 값만 빠지고 진단에 필요한 뼈대는 남습니다."""
    telemetry, client, exporter = create_telemetry(
        "tool-no-export", transcript_export_enabled=False
    )
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=1, turn_number=1)
    interaction_id = uuid4()
    telemetry.begin_interaction(interaction_id=interaction_id)
    telemetry.record_tool_call(
        name="player.seek",
        arguments={"position_ms": 42000},
        result=failed("CLIENT_TIMEOUT"),
        interaction_id=interaction_id,
        duration_seconds=3.0,
    )
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    (tool,) = tool_observations(exporter)
    assert attribute(tool, _INPUT) is None
    assert attribute(tool, _OUTPUT) is None
    # 이름·실패 코드·소요 시간은 콘텐츠가 아니므로 남습니다.
    assert attribute(tool, "langfuse.observation.metadata.command_name") == "player.seek"
    assert attribute(tool, "langfuse.observation.metadata.error_code") == "CLIENT_TIMEOUT"


def test_untrusted_tool_arguments_are_bounded() -> None:
    """인자는 모델이 만든 값이라 계약 검증 전일 수 있습니다."""
    telemetry, client, exporter = create_telemetry("tool-bounded-args")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    interaction_id = uuid4()
    telemetry.begin_interaction(interaction_id=interaction_id)
    telemetry.record_tool_call(
        name="player.seek",
        arguments={"position_ms": "가" * 5000, **{f"junk{i}": i for i in range(40)}},
        result=failed("INVALID_ARGUMENTS"),
        interaction_id=interaction_id,
        duration_seconds=0.001,
    )
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    recorded = attribute(tool_observations(exporter)[0], _INPUT)
    assert len(recorded) < 3000
    assert '"_truncated": true' in recorded


def test_deeply_nested_tool_arguments_do_not_expand_before_being_bounded() -> None:
    """모델이 깊은 구조를 보내도 통째로 문자열이 되지 않아야 합니다."""
    telemetry, client, exporter = create_telemetry("tool-deep-args")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    interaction_id = uuid4()
    telemetry.begin_interaction(interaction_id=interaction_id)

    nested: Any = "가" * 10000
    for _ in range(50):
        nested = {"next": [nested, nested]}

    telemetry.record_tool_call(
        name="player.seek",
        arguments={"position_ms": nested},
        result=failed("INVALID_ARGUMENTS"),
        interaction_id=interaction_id,
        duration_seconds=0.001,
    )
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    recorded = attribute(tool_observations(exporter)[0], _INPUT)
    assert len(recorded) < 1000


def test_tool_finishing_after_barge_in_does_not_attach_to_the_next_response() -> None:
    """왕복 중에 끼어들기가 나면 명령이 끝날 때는 이미 다음 턴입니다.

    "지금 열린 응답"에 붙이면 사용자가 방금 시작한 대화에 옛 명령이 섞입니다.
    """
    telemetry, client, exporter = create_telemetry("tool-after-barge-in")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=1, turn_number=1)
    issuing_interaction = uuid4()
    telemetry.begin_interaction(interaction_id=issuing_interaction)
    # 사용자가 끼어들어 그 응답이 중단되고 새 응답이 열립니다.
    telemetry.end_interaction(outcome="interrupted")
    telemetry.begin_utterance(step_index=2, turn_number=2)
    telemetry.begin_interaction(interaction_id=uuid4())
    # 그제서야 앞 응답이 낸 명령이 끝납니다.
    telemetry.record_tool_call(
        name="player.seek",
        arguments={"position_ms": 1000},
        result=failed("INTERRUPTED_BY_USER"),
        interaction_id=issuing_interaction,
        duration_seconds=0.9,
    )
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    (tool,) = tool_observations(exporter)
    interrupted, current = generations(exporter)
    del interrupted
    assert tool.parent is not None
    # 새 응답의 자식이면 안 됩니다.
    assert tool.parent.span_id != current.context.span_id
    # 대신 어느 응답이 냈는지는 되짚을 수 있어야 합니다.
    assert attribute(tool, "langfuse.observation.metadata.issued_by_interaction_id") == str(
        issuing_interaction
    )


def test_tool_result_keeps_its_structure_while_being_bounded() -> None:
    """결과는 구조를 지켜야 읽힙니다. 통째로 문자열이 되면 분석이 안 됩니다."""
    telemetry, client, exporter = create_telemetry("tool-result-shape")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=1, turn_number=1)
    interaction_id = uuid4()
    telemetry.begin_interaction(interaction_id=interaction_id)
    telemetry.record_tool_call(
        name="player.seek",
        arguments={"position_ms": 42000},
        # 계약이 길이를 제한하지 않는 문자열입니다.
        result={
            "status": "SUCCEEDED",
            "error_code": None,
            "client_state": {"current_step_index": 3, "playback_state": "P" * 5000},
        },
        interaction_id=interaction_id,
        duration_seconds=0.01,
    )
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    output = attribute(tool_observations(exporter)[0], _OUTPUT)
    # 구조가 살아 있어야 합니다(문자열 표현이 아니라 중첩 객체).
    assert '"client_state": {"current_step_index": 3' in output
    assert '"status": "SUCCEEDED"' in output
    assert len(output) < 1000


def test_oversized_error_code_is_bounded_even_with_content_disabled() -> None:
    """error_code는 스위치를 내려도 나가는 자리라 더 좁게 묶어야 합니다."""
    telemetry, client, exporter = create_telemetry(
        "tool-error-code-bound", transcript_export_enabled=False
    )
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    interaction_id = uuid4()
    telemetry.begin_interaction(interaction_id=interaction_id)
    telemetry.record_tool_call(
        name="player.play",
        arguments={},
        # 계약은 대문자 패턴만 정하고 길이는 정하지 않습니다.
        result=failed("E" * 10000),
        interaction_id=interaction_id,
        duration_seconds=0.01,
    )
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    tool = tool_observations(exporter)[0]
    assert len(attribute(tool, "langfuse.observation.metadata.error_code")) <= 64
    assert len(attribute(tool, "langfuse.observation.status_message")) <= 64


def test_colliding_truncated_argument_keys_do_not_bypass_the_cap() -> None:
    """잘린 뒤 겹치는 키로 상한을 우회할 수 없어야 합니다.

    만들어진 항목 수로 세면 겹치는 키가 한 자리만 덮어써서 상한에 닿지
    않습니다. 읽은 항목 수로 세야 합니다.
    """
    telemetry, client, exporter = create_telemetry("tool-key-collision")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    interaction_id = uuid4()
    telemetry.begin_interaction(interaction_id=interaction_id)
    prefix = "k" * 300
    telemetry.record_tool_call(
        name="player.seek",
        arguments={f"{prefix}{index}": index for index in range(500)},
        result=failed("INVALID_ARGUMENTS"),
        interaction_id=interaction_id,
        duration_seconds=0.001,
    )
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    recorded = attribute(tool_observations(exporter)[0], _INPUT)
    assert '"_truncated": true' in recorded
    assert len(recorded) < 1000


def test_nesting_cannot_multiply_past_the_total_budget() -> None:
    """층별 상한만으로는 부족합니다. 중첩마다 곱해지기 때문입니다."""
    telemetry, client, exporter = create_telemetry("tool-total-budget")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    interaction_id = uuid4()
    telemetry.begin_interaction(interaction_id=interaction_id)

    # ASCII로 채워 문자 수와 직렬화 길이가 그대로 대응되게 합니다.
    leaf = {f"leaf{index}": "v" * 200 for index in range(16)}
    middle = {f"mid{index}": dict(leaf) for index in range(16)}
    telemetry.record_tool_call(
        name="player.seek",
        arguments={f"top{index}": dict(middle) for index in range(16)},
        result=failed("INVALID_ARGUMENTS"),
        interaction_id=interaction_id,
        duration_seconds=0.001,
    )
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    recorded = attribute(tool_observations(exporter)[0], _INPUT)
    # 예산이 없으면 16^3 = 4096개까지 퍼집니다. 48개 예산 안에 묶여야 합니다.
    assert len(recorded) < 48 * 250


def test_enormous_integers_are_summarized_instead_of_rendered() -> None:
    """아주 큰 정수는 자릿수를 만들기 전에 크기로 걸러야 합니다.

    파이썬은 기본 한도를 넘는 정수를 문자열로 바꿀 때 예외를 냅니다. 먼저
    문자열로 만들면 관측이 그 자리에서 깨집니다.
    """
    telemetry, client, exporter = create_telemetry("tool-huge-int")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    interaction_id = uuid4()
    telemetry.begin_interaction(interaction_id=interaction_id)
    telemetry.record_tool_call(
        name="player.seek",
        arguments={"position_ms": 10**100000},
        result=failed("INVALID_ARGUMENTS"),
        interaction_id=interaction_id,
        duration_seconds=0.001,
    )
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    tools = tool_observations(exporter)
    # 기록이 깨지지 않고 남아 있어야 합니다.
    assert len(tools) == 1
    assert "oversized number" in attribute(tools[0], _INPUT)


def test_hostile_mapping_keys_are_bounded_like_values() -> None:
    """키에 `str()`을 먼저 부르면 그 표현을 통째로 만든 뒤에야 자릅니다."""
    telemetry, client, exporter = create_telemetry("tool-hostile-keys")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    interaction_id = uuid4()
    telemetry.begin_interaction(interaction_id=interaction_id)
    telemetry.record_tool_call(
        name="player.seek",
        arguments={("a" * 5000, "b" * 5000): 1},
        result=failed("INVALID_ARGUMENTS"),
        interaction_id=interaction_id,
        duration_seconds=0.001,
    )
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    recorded = attribute(tool_observations(exporter)[0], _INPUT)
    assert len(recorded) < 1000


def test_generation_carries_the_model_so_cost_can_be_computed() -> None:
    """사용량만 남기면 비용이 계산되지 않습니다.

    관측 화면은 모델 이름으로 단가표를 찾으므로, 이름이 없으면 단가표를
    등록해도 비용이 계속 0으로 남습니다.
    """
    telemetry, client, exporter = create_telemetry("generation-model")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_token_usage(usage(prompt=10, response=5))
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    assert attribute(generation, "langfuse.observation.model.name") == "gemini-live-test"
    assert attribute(generation, _USAGE) == '{"input_other": 10, "output_other": 5}'


def test_usage_is_split_into_disjoint_leaves() -> None:
    """전체 분해 — 아는 모달리티, 모르는 모달리티, 나머지, 도구, 사고.

    비용은 항목별로 매겨지므로 상위 항목과 그 내역이 함께 나가면 같은 토큰이
    두 번 계산됩니다. 그래서 `input`/`output`은 아예 없어야 합니다.
    """
    telemetry, client, exporter = create_telemetry("usage-leaves")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_token_usage(
        usage(
            prompt=1300,
            response=350,
            # 1100 + 140 = 1240 이고 총량은 1300이라 60이 미분류로 남습니다.
            prompt_by_modality={"AUDIO": 1100, "TEXT": 140},
            response_by_modality={"AUDIO": 350},
            cached=900,
            thoughts=45,
            tool_use_prompt=80,
        )
    )
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    assert json.loads(attribute(generation, _USAGE)) == {
        "input_audio": 1100,
        "input_text": 140,
        "input_other": 60,
        "input_tool": 80,
        "output_audio": 350,
        "output_thoughts": 45,
        # 캐시는 prompt에 이미 포함된 부분집합이라 항목으로 넣지 않습니다.
        # 총량도 보내지 않습니다. 항목이 서로 겹치지 않으므로 수집 시점에
        # Langfuse가 직접 합을 구합니다(실서비스 API로 확인).
    }
    snapshots = attribute(generation, "langfuse.observation.metadata.usage_snapshots")
    assert '"cached": 900' in snapshots


def test_sparse_and_invalid_usage_counters_are_dropped_not_guessed() -> None:
    """분해가 없으면 미분류로, 총량이 없으면 분해 그대로, 0·음수는 제외.

    두 경우를 각각 다른 연결로 둡니다. 계량기는 연결 단위라, 한 연결에 이어
    붙이면 앞 사례의 검침값이 뒤 사례의 기준선이 되어 서로 간섭합니다.
    """
    # 총량만 있고 분해가 없는 경우
    first, first_client, first_exporter = create_telemetry("usage-sparse-no-details")
    open_connection(first)
    first.begin_utterance(step_index=0, turn_number=1)
    first.begin_interaction(interaction_id=uuid4())
    first.record_token_usage(usage(prompt=100, response=0, thoughts=0))
    first.end_interaction(outcome="completed")
    first.end_connection(outcome="completed")
    first_client.flush()

    # 총량이 없고 분해만 있는 경우
    second, second_client, second_exporter = create_telemetry("usage-sparse-no-parent")
    open_connection(second)
    second.begin_utterance(step_index=1, turn_number=1)
    second.begin_interaction(interaction_id=uuid4())
    second.record_token_usage(
        usage(
            prompt_by_modality={"TEXT": 30, "AUDIO": -5, "HOLOGRAM": 12},
            response_by_modality={"TEXT": 7},
        )
    )
    second.end_interaction(outcome="completed")
    second.end_connection(outcome="completed")
    second_client.flush()

    assert json.loads(attribute(generations(first_exporter)[0], _USAGE)) == {"input_other": 100}
    # 음수 모달리티는 없는 것으로 보고, 0짜리 항목은 만들지 않습니다.
    assert json.loads(attribute(generations(second_exporter)[0], _USAGE)) == {
        "input_text": 30,
        # 총량이 없어도 모르는 모달리티는 미분류로 살아남습니다.
        "input_other": 12,
        "output_text": 7,
    }


def test_modality_parts_over_the_reported_total_fall_back_to_the_total() -> None:
    """분해가 총량을 넘으면 분해를 버리고 총량만 남깁니다.

    비율로 나누면 Provider가 말하지 않은 배분을 우리가 지어내는 것입니다.
    미분류까지 합쳐서 비교해야 합니다 — 아는 것만 더해 비교하면 미분류가
    총량 밖으로 삐져나갑니다.
    """
    telemetry, client, exporter = create_telemetry("usage-overflow")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_token_usage(usage(prompt=100, prompt_by_modality={"TEXT": 90, "HOLOGRAM": 20}))
    # 뒤이어 정상 스냅샷이 와도 한 번 생긴 표식은 지워지면 안 됩니다.
    telemetry.record_token_usage(usage(prompt=110, prompt_by_modality={"TEXT": 100}))
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    assert json.loads(attribute(generation, _USAGE)) == {"input_other": 100, "input_text": 10}
    assert attribute(generation, "langfuse.observation.metadata.usage_modality_discrepancy") is True


def test_snapshots_with_and_without_a_breakdown_never_collide() -> None:
    """스냅샷마다 분해 유무가 달라도 상위·하위 항목이 섞이지 않습니다.

    섞이면 같은 토큰이 두 번 계산됩니다(실측: input과 input_text를 함께
    보내면 Langfuse가 input=200으로 잡습니다).
    """
    telemetry, client, exporter = create_telemetry("usage-mixed-snapshots")
    open_connection(telemetry)
    telemetry.begin_utterance(step_index=0, turn_number=1)
    telemetry.begin_interaction(interaction_id=uuid4())
    telemetry.record_token_usage(usage(prompt=100, prompt_by_modality={"TEXT": 100}))
    # 계량기가 150으로 올랐고 이번엔 분해가 없습니다 → 늘어난 50이 미분류로.
    telemetry.record_token_usage(usage(prompt=150))
    telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    generation = generations(exporter)[0]
    recorded = json.loads(attribute(generation, _USAGE))
    assert recorded == {"input_text": 100, "input_other": 50}
    assert "input" not in recorded
    assert "output" not in recorded
    assert len(attribute(generation, "langfuse.observation.metadata.usage_snapshots")) > 0
    assert attribute(generation, "langfuse.observation.metadata.usage_schema_version") == 2


def test_unattributed_usage_uses_the_same_leaf_shape() -> None:
    """응답 밖에서 온 사용량도 같은 규칙으로 남습니다."""
    telemetry, client, exporter = create_telemetry("usage-unattributed-leaves")
    open_connection(telemetry)
    telemetry.record_token_usage(
        usage(prompt=100, prompt_by_modality={"TEXT": 200}, tool_use_prompt=5)
    )
    telemetry.end_connection(outcome="completed")
    client.flush()

    connection = next(
        span
        for span in exporter.get_finished_spans()
        if (span.attributes or {}).get(_TYPE) == "span"
    )
    unattributed = attribute(connection, "langfuse.observation.metadata.unattributed_usage")
    assert json.loads(unattributed) == {"input_other": 100, "input_tool": 5}
    assert (
        attribute(
            connection,
            "langfuse.observation.metadata.unattributed_usage_modality_discrepancy",
        )
        is True
    )
    assert attribute(connection, "langfuse.observation.metadata.usage_schema_version") == 2


def test_output_is_not_metered_across_turns() -> None:
    """출력은 그 턴이 새로 만든 말이라 누적되지 않습니다.

    실측에서 응답 토큰이 75 → 50으로 내려갑니다. 입력과 같은 계량기를 대면
    내려간 턴이 0으로 잡혀 합계가 376에서 151로 깎입니다.
    """
    telemetry, client, exporter = create_telemetry("output-not-metered")
    open_connection(telemetry)
    for turn, (prompt, response) in enumerate(((1000, 75), (1200, 50), (1400, 62)), start=1):
        telemetry.begin_utterance(step_index=0, turn_number=turn)
        telemetry.begin_interaction(interaction_id=uuid4())
        telemetry.record_token_usage(usage(prompt=prompt, response=response))
        telemetry.end_interaction(outcome="completed")
    telemetry.end_connection(outcome="completed")
    client.flush()

    recorded = [json.loads(attribute(g, _USAGE)) for g in generations(exporter)]
    # 입력은 계량기: 1000, 200, 200. 출력은 턴별 그대로: 75, 50, 62.
    assert [r["input_other"] for r in recorded] == [1000, 200, 200]
    assert [r["output_other"] for r in recorded] == [75, 50, 62]
