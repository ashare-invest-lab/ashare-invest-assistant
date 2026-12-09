def test_no_http_with_empty_reason(result):  # gate11: allow 理由=
    assert result is None
