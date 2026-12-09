def test_never_call_with_wrong_assertions(mock):
    mock.assert_called_once()
    assert mock.call_count == 1
