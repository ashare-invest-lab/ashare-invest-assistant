def test_forbid_http(client):
    client.get.assert_not_called()
