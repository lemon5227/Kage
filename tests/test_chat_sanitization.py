"""What is spoken and shown never contains system blocks or the model's thinking."""
from core.response_sanitizer import sanitize_for_speech_text, strip_reasoning_artifacts


def test_system_blocks_are_removed():
    assert sanitize_for_speech_text("你好<system-reminder>SECRET\nLINE</system-reminder>世界") == "你好世界"


def test_the_final_answer_wins_over_the_thinking():
    raw = "Thinking Process:\n1. analyze\nFinal Answer: smoke ok"
    assert sanitize_for_speech_text(raw) == "smoke ok"
    assert "analyze" not in strip_reasoning_artifacts(raw)
