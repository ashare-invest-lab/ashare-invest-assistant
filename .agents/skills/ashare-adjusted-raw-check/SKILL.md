---
name: ashare-adjusted-raw-check
description: 在本仓库离线复测个人沪深后复权日线与近年分红收件，核对共享出口、同证终值、原始字节和可验分红包。用于 adjusted-raw 入口及其拒收排查。
---

# 离线复测 M2 与 M7

核对 [麦蕊沪深公开定义](https://www.mairuiapi.com/hsdata) 的 api-247、api-38 和仓库
`docs/plan/MAIRUI-GAP-INTEGRATION-PLAN.md` 的 M2、M7。前者用带市场代码和
`d/b`、`st`、`et`，后者只用六位代码。不要把正式日线或其他端点的回执当作双端点授权。

用后端开发依赖及一次性 TimescaleDB 2.31 / PG16，允许测试夹具建删临时库。Linux 或 WSL
下可用 `--network none` 启动测试容器，仅共享专用 Unix 套接字目录。确认该目录确属测试容器，
把它的无密码测试地址放入 `TEST_PG`，从仓库根运行下列命令。用有权限开网络命名空间的环境，
`PATH` 包含已安装依赖的 Python。不要挂运行卷、证书或真实回执。

```sh
unshare -n env -i PATH="$PATH" LANG=C.UTF-8 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src/backend:. \
  AIA_TEST_DATABASE_URL="$TEST_PG" python -m pytest -p no:cacheprovider -v tests/backend/unit/test_adjusted_raw_pg.py
```

若跳过 PG 用例，检查套接字路径和临时库权限。root 测试进程能覆盖真实的只读授权文件检查，
普通用户分支替换了授权读取。测试仍在共享出口下替换凭证与 HTTP，勿直接运行采集命令。

已测虚构单股两次 P2 请求，两次发出前都能从另一连接读到已提交预留。先核对原字节 SHA-256，
再核对 `latest_verified_jnfh_package` 能验证一份分红包，`reconcile_bars` 得到两个交易日。
跨证、撤权、缺页、未决和 103/429 均不得产生额外请求或错误投影。仅证明首采入口和原料，
不代表已有真实授权、真实历史覆盖、完成因子登记或日报验收。
