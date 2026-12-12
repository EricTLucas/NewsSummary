import json
from types import SimpleNamespace
from unittest.mock import Mock

from app import llm
from app.processing import tagging


def test_schema_sent_to_claude(monkeypatch):
    create = Mock(return_value=SimpleNamespace(
        stop_reason="end_turn", content=[SimpleNamespace(type="text", text='{"1":{"topics":["science"]}}')]))
    monkeypatch.setattr(llm, "anthropic_client", lambda: SimpleNamespace(messages=SimpleNamespace(create=create)))
    assert tagging._llm_labels([{}])[0]["topics"] == ["science"]
    fmt = create.call_args.kwargs["extra_body"]["output_config"]["format"]
    assert fmt["type"] == "json_schema" and fmt["schema"]["required"] == ["1"]
    assert "newsworthiness" in fmt["schema"]["$defs"]["label"]["required"]


def test_recover_complete_records_and_retry_only_missing(monkeypatch):
    calls = []
    replies = iter([
        'Here are the labels:\n{"1":{"topics":["science"]},"2":{},'
        '"3":{"topics":["world"]},"4":{"topics":[',
        '{"1":{"topics":["crime"]},"2":{"topics":["sports"]}}',
    ])

    def classify(prompt, **kwargs):
        calls.append(list(json.loads(prompt).values()))
        return next(replies)

    monkeypatch.setattr(llm, "claude", classify)
    records = [{"headline": title} for title in "ABCD"]
    labels = tagging._llm_labels(records)
    assert calls == [records, [records[1], records[3]]]
    assert [labels[i]["topics"][0] for i in range(4)] == ["science", "crime", "world", "sports"]


def test_unreadable_batch_retries_once_in_halves_and_preserves_next_batch(monkeypatch, caplog):
    classify = Mock(side_effect=["", "invalid", "[]", '{"1":{"topics":["health"]}}'])
    monkeypatch.setattr(llm, "claude", classify)
    labels = tagging._llm_labels([{}] * 17)
    assert labels == {16: {"topics": ["health"]}}
    assert [len(json.loads(call.args[0])) for call in classify.call_args_list] == [16, 8, 8, 1]
    assert "16 of 17 stories" in caplog.text


def test_unsupported_format_switches_once_and_provider_errors_do_not_retry(monkeypatch):
    unsupported = ValueError("unsupported output_config")
    unsupported.status_code = 400
    classify = Mock(side_effect=[unsupported, '{"1":{"topics":["health"]},"2":{"topics":["crime"]}}', TimeoutError()])
    monkeypatch.setattr(llm, "claude", classify)
    monkeypatch.setattr(tagging, "BATCH", 2)
    assert set(tagging._llm_labels([{}, {}, {}])) == {0, 1}
    assert [bool(call.kwargs["json_schema"]) for call in classify.call_args_list] == [True, False, False]
