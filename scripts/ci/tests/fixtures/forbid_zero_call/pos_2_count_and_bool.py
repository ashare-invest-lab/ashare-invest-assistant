class Test禁止行为:
    def test_禁止重复请求(self, mock):
        assert mock.call_count == 0
        assert not mock.called
