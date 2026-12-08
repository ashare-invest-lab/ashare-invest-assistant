"""TB81 直连探针已退役。历史工件的离线分析见 tb81_evidence。"""
import json


def main() -> int:
    print(json.dumps({"outcome": "retired_use_formal_ingest"}))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
