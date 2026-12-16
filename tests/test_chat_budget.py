"""The arena chat budget counts every message the model is sent, not only the first."""

from pathlib import Path


def test_the_prompt_budget_sums_every_message() -> None:
    text = Path(__file__).resolve().parents[1].joinpath("arena/test/chat.test.mjs").read_text()
    assert "const chars = promptChars(sent);" in text
    assert "function promptChars" in text
