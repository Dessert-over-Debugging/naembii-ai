"""transcript_guard 도메인 정책의 허용·차단 판정을 검증합니다.

차단 사례의 문자열은 전부 합성 예시입니다. 실제 사고에서 노출된 원문은
의도적으로 어디에도 저장하지 않습니다.
"""

import pytest

from naembii_ai.modules.cooking_assistant.domain import contains_disallowed_characters


@pytest.mark.parametrize(
    "text",
    [
        # 일반 요리 안내 발화
        "다음은 두부입니다.",
        "네, 알겠습니다!",
        "타이머를 시작할까요?",
        # 단위 표기는 영문·숫자로 실제 전사에 나옵니다.
        "물 300ml를 넣어 주세요.",
        "소금 5g과 설탕 10g이 필요해요.",
        # 한국어 음성 전사는 시간·범위를 말로 풀어 냅니다("3:30"이 아니라).
        "3분 30초 동안 끓여 주세요.",
        "3에서 4 사이로 맞춰 주세요.",
        # 허용 공백 4종
        "첫 줄\n둘째 줄\t탭\r포함",
        # 빈 조각(finished 전용 신호)은 판정할 문자가 없습니다.
        "",
    ],
)
def test_normal_cooking_utterances_are_allowed(text: str) -> None:
    assert not contains_disallowed_characters(text)


@pytest.mark.parametrize(
    "text",
    [
        # 내부 도구 응답이 전사로 흘러나온 형태(합성 예시)
        "response:player.pause{video position ms 12345",
        # FunctionResponse 구조에 반드시 나타나는 기호들
        "{",
        "}",
        "_",
        ":",
        # 사용자 확인: 실발화 전사에서는 나오지 않는 형태
        "3:30",
        "3-4",
        # 그 밖의 비허용 기호·문자
        "50%",
        "좋아요~",
        "It's",
        "괄호(테스트)",
        '"인용"',
        "세미콜론;",
        # 완성형 음절 밖의 한글 자모
        "ㅋㅋ",
        # 전각 숫자(U+FF11~FF13)·라틴 확장 문자 — 반각과 헷갈리지 않게 이스케이프로 적습니다.
        "\uff11\uff12\uff13",
        "café",
    ],
)
def test_texts_with_disallowed_characters_trigger(text: str) -> None:
    assert contains_disallowed_characters(text)
