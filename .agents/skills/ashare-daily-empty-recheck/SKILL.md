---
name: ashare-daily-empty-recheck
description: 在沪深个人例行正式日线已结算为空、同日稍后又取得同许可盘后成交证据时，验证原生补采入口与正式市场读口。
---

# 复查已结算为空的日线

先在待操作版本的 `python -m app.cli daily-bars-multiday --help` 核对 `--recheck-settled-empty`。股票清单从已确认缺口取得，留在本机。

```sh
python -m app.cli daily-bars-multiday --owner "$OWNER" --codes-file "$CODES_FILE" \
  --start "$DAY" --end "$DAY" --page-days 1 --max-calls "$CAP" --tag "$TAG" \
  --recheck-settled-empty
```

计划器把证券和日期与原生例行 outbox、逐笔完成的 HTTP 200、唯一的 `empty_response` 及稍后的同许可盘后报价回执相交。已有正式未复权行、其他覆盖该格的已发预留和无法核实的范围均受保护。仅有本机通达信参考行时，沿用原生日线写入器的审计与升级规则。后来的报价只说明有成交；历史日线的发布时间要由历史接口自己的返回验证。[麦蕊沪深官方说明](https://www.mairuiapi.com/hsdata)

按既有授权在正常窗口处理符合条件的页。核对 `estimated_pages`、`protected`、`uncertain_days` 后，对同一条命令加 `--apply` 登记意图。驻留消费者再次核验证据并走原单出口。一次补查仍为空会消耗该证券的唯一机会，另一独立证券可继续；未决发送、103、429 和暂停沿用原门闩。

验收使用市场概览的同证同日正式日线读口，保留实际收件时间。隔离库复验见 `tests/backend/unit/test_daily_bars_settled_empty_pg.py`，两个虚构目标在盘后报价与正式值不同时仍读回历史接口值。重复排队只产生两次合成请求。真实日线是否已发布以生产任务回执为准。
