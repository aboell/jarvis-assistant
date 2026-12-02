"""Phone numbers are spoken digit by digit ("four zero two", not "four hundred two"); other numbers aren't."""

import pytest

from jarvis.voice.tts import clean_for_speech

D = "four zero two, five five five, one two three four"


@pytest.mark.parametrize("text, spoken", [
    ("Call Sam at (402) 555-1234.", f"Call Sam at {D}."),
    ("It's 402-555-1234, thanks", f"It's {D}, thanks"),
    ("402.555.1234", D),
    ("402 555 1234", D),
    ("Dial +1 402 555 1234", f"Dial one, {D}"),
    ("1-800-555-0199", "one, eight zero zero, five five five, zero one nine nine"),
    ("Text 4025551234 now", f"Text {D} now"),
    ("The desk is 555-1234.", "The desk is five five five, one two three four."),
])
def test_phone_numbers_digit_by_digit(text, spoken):
    assert clean_for_speech(text) == spoken


@pytest.mark.parametrize("text", [
    "The meeting is at 10:30 and costs $402.50.",
    "It sold 1,402,555 copies in 2023-2024.",
    "Turn onto Route 402 and go 555 feet.",
    "The ratio was 402.555 last year; ZIP 68046-1234.",
    "Order 12345678901234 shipped.",
    "Version 3.402.5551234 is out.",
])
def test_other_numbers_are_left_alone(text):
    assert clean_for_speech(text) == text
