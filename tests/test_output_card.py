from unittest.mock import AsyncMock

import pytest

from lib import output_card


@pytest.mark.parametrize("tags,activity,expected", [
    (["tutoring"], "Study", "Output"), (["iTalki"], "Study", "Output"),
    (["pitch"], "Study", "Output"), (["writing"], "Study", "Output"),
    (["trpg"], "Speaking", "Output"), ([], "Speaking", "Output"),
    ([], "Writing", "Output"), (["creative", "video"], "Study", "Creative"),
    (["Drawing", "mosha"], "Study", "Creative"), (["srs"], "Study", "Anki / SRS"),
    (["anki", "pitch"], "Study", "Anki / SRS"), (["kanken", "kuzushiji"], "Study", "Study"),
])
def test_output_categories(tags, activity, expected):
    assert output_card.category({"activity": {"name": activity}, "tags": tags}) == expected


async def test_contest_measurements_are_separate_and_never_double_count_time(monkeypatch):
    log = dict(user_id="a", activity="Writing", amount=10, duration_seconds=600)
    api = AsyncMock(return_value=[
        dict(log, unit_name="Minutes"), dict(log, unit_name="Characters"),
        dict(log, unit_name="Sentence", duration_seconds=None),
        dict(log, unit_name="Page", duration_seconds=None),
        dict(log, deleted=True), dict(log, user_id="b", tags=["anki"]),
    ])
    monkeypatch.setattr(output_card.tadoku, "list_contest_logs", api)
    result = await output_card.totals(None, "output", 10)
    assert result["a"] == {"Output": 20, "character": 10, "sentence": 10, "page": 10}
    assert result["b"] == {"Anki / SRS": 10}
    api.assert_awaited_once_with(None, "output", page=0, page_size=100)
