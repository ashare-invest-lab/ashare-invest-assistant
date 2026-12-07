from app.ingest.egress import EGRESS_DENIED_CODES, EgressDenied
from app.workers.ingest import _denied_tick_reason


def test_denied_tick_reason_only_uses_fixed_egress_codes() -> None:
    assert _denied_tick_reason(EgressDenied("halt_present")) == " reason=halt_present"
    assert _denied_tick_reason(RuntimeError("secret body")) == ""
    assert "halt_present" in EGRESS_DENIED_CODES
