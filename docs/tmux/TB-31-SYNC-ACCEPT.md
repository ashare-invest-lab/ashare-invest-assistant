# TB-31 8080 同步后只读验收清单

TB-31-SYNC-ACCEPT｜DONE｜六类 18 项均有只读命令、真实出处和二元判据；写路径、SSE 与无样本行为明确未验证｜docs/tmux/TB-31-SYNC-ACCEPT.md

## 0. 固定范围与执行规则

- 目标：#865 merge `5092b11572161d95bcd4f2eb8014aceb98d88cb9`、#890 merge `dd41f481feef4e9482df7e1a6cb608c39eb32a25`、`INDEX-COVERAGE@7821517f` 同步后验收。#865 文件清单为后端/契约/测试，无前端、迁移或 compose；#890 仅 `docs/api-contract.md`、`docs/plan.md`；INDEX 仅采集器、测试、runbook、授权模板与说明文档。
- 本清单只执行 SELECT、inspect、源码反射和纯业务 GET；唯一 POST 是第 0 节授权的正常 `auth/login`。不得执行业务 POST/DELETE、compose up/restart、迁移、补采或收据写入。`GET /candidate-signals` 与 `GET /non-executable-reasons` 会惰性结算，生产只读验收**不得调用**（`candidate_signals.py:227-242`）。
- 三项 PR 没有前端或 compose 新增文件；页面和合成层条目是**回归保护**，不是新功能承诺。外部覆盖层内容不属于三项 PR，内容语义标「未验证」，本清单只验证同步未丢层。
- P2/I2–I5 只用专用测试账号走正常登录接口。口令从 `AIA_TEST_AUTH_CONFIG` 指向的本机现有配置读取（默认 `/mnt/f/workspace/team/runtime/screenshot-account.txt`），仅在探针进程内使用；拒绝指定禁用账号，不打印/落盘口令或 Cookie，不读浏览器 Cookie。登录失败即 BLOCKED，不换账号、不绕过。空列表记未验证，不判 PASS。
- 输出只允许 HTTP 状态、键名、计数、容器元数据和非敏摘要；不得打印响应正文、Cookie、环境值、真实代码、价格、用户/licence ID 或连接串。

### 测试账号正常登录与五项内存探针（TB33-PROBE）

下面命令一次登录并执行 P2/I2–I5 所需五个纯 GET；原始响应、口令和 Cookie 均不写文件，标准输出只有脱敏摘要。I4 固定使用虚构代码 `999991.SH`。

```bash
python3 - <<'PY'
import http.client
import http.cookies
import hashlib
import json
import os
from collections import Counter
from pathlib import Path

CONFIG = Path(os.environ.get("AIA_TEST_AUTH_CONFIG", "/mnt/f/workspace/team/runtime/screenshot-account.txt"))
BASE = "/api/v1/"
TEST_CODE = "999991.SH"

def credentials():
    values = {}
    for line in CONFIG.read_text(encoding="utf-8").splitlines():
        if "：" not in line:
            continue
        key, value = line.split("：", 1)
        if key.strip() in {"用户名", "密码"}:
            values[key.strip()] = value.strip()
    username, password = values["用户名"], values["密码"]
    if hashlib.sha256(username.lower().encode()).hexdigest() == "aa93c806aaab21c243da2657c8006e187f72f7e030741a578d2cc713ea3f54ad" or not username or not password:
        raise RuntimeError("test account config rejected")
    return username, password

def login():
    username, password = credentials()
    body = json.dumps({"username": username, "password": password}).encode()
    password = ""
    conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=20)
    conn.request("POST", BASE + "auth/login", body=body, headers={"Content-Type": "application/json"})
    body = b""
    response = conn.getresponse(); response.read(); headers = response.getheaders(); status = response.status
    conn.close()
    if status != 200:
        print(json.dumps({"login_http": status, "session_obtained": False, "status": "BLOCKED"}))
        raise SystemExit(2)
    jar = http.cookies.SimpleCookie()
    for key, value in headers:
        if key.lower() == "set-cookie":
            jar.load(value)
    cookie = "; ".join(f"{key}={morsel.value}" for key, morsel in jar.items())
    if not cookie:
        print(json.dumps({"login_http": status, "session_obtained": False, "status": "BLOCKED"}))
        raise SystemExit(2)
    return cookie

def get(path, cookie):
    conn = http.client.HTTPConnection("127.0.0.1", 8080, timeout=30)
    conn.request("GET", BASE + path, headers={"Cookie": cookie})
    response = conn.getresponse(); raw = response.read(); status = response.status; conn.close()
    try:
        body = json.loads(raw)
    except json.JSONDecodeError:
        body = None
    return status, body

def rows(body):
    if isinstance(body, dict) and isinstance(body.get("items"), list):
        return body["items"]
    return body if isinstance(body, list) else []

def list_result(status, body, required, allowed_statuses=None):
    items = rows(body)
    keys = sorted(set().union(*(set(row) for row in items))) if items else []
    missing = sorted(set(required) - set(keys)) if items else []
    result = {"http": status, "items": len(items), "item_keys": keys, "missing_keys": missing}
    result["result"] = "FAIL" if status != 200 or missing else "UNVERIFIED_EMPTY" if not items else "PASS"
    if allowed_statuses is not None:
        counts = Counter(str(row.get("status")) for row in items)
        result["status_counts"] = dict(counts)
        if set(counts) - set(allowed_statuses):
            result["result"] = "FAIL"
    return result

cookie = login()
output = {"login_http": 200, "session_obtained": True, "cookie_persisted": False}
status, body = get("restrictions", cookie)
output["I2"] = list_result(status, body, {"kind", "until", "status", "created_at", "removed_at"}, {"active", "expired"})
status, body = get("plan-drafts", cookie)
output["I3_drafts"] = list_result(status, body, {"status", "signal_ids", "valid_until", "created_at"})
status, body = get("suggestions", cookie)
output["I3_suggestions"] = list_result(status, body, {"id", "status", "created_at"})
status, body = get("signals?security_code=" + TEST_CODE, cookie)
output["I4"] = list_result(status, body, {"instance_ids", "instance_id", "candidate_signal_id"})
status, market = get("market/overview", cookie)
indices = market.get("indices", []) if isinstance(market, dict) else []
index_keys = sorted(set().union(*(set(row) for row in indices))) if indices else []
required_market = {"trade_date", "session", "indices", "data_status", "data_as_of", "gaps"}
required_index = {"security_code", "name", "price", "change_pct", "amount", "t"}
complete = sum(row.get("price") is not None and row.get("t") is not None for row in indices)
market_ok = status == 200 and required_market <= set(market) and len(indices) == 6 and required_index <= set(index_keys)
output["I5"] = {
    "http": status, "top_level_keys": sorted(market) if isinstance(market, dict) else [],
    "indices": len(indices), "index_keys": index_keys, "price_and_time_complete": complete,
    "data_status": market.get("data_status") if isinstance(market, dict) else None,
    "gap_reasons": dict(Counter(str(gap.get("reason")) for gap in market.get("gaps", []))) if isinstance(market, dict) else {},
    "result": "PASS" if market_ok and complete == 6 else "FAIL",
}
output["P2"] = {"result": output["I5"]["result"], "source": "I5"}
print(json.dumps(output, ensure_ascii=False, sort_keys=True))
PY
```

## 1. 页面（2 项）

### P1 匿名 SPA 路由回归

- 出处：`src/frontend/src/app/routes.tsx:31,42-43,54-55,58,64-68`；#865 功能入口出处 `docs/api-contract.md:2350-2354`。路由文件不在三项 PR 内，故仅验回归。
- 命令：

```bash
for route in terminal market candidate-signals plan-drafts reviews restrictions; do
  code=$(curl -sS -o /tmp/tb31-page.html -w '%{http_code}' "http://127.0.0.1:8080/$route")
  ROUTE="$route" CODE="$code" python3 -c 'import os,re
s=open("/tmp/tb31-page.html",encoding="utf-8").read()
assert os.environ["CODE"]=="200"
assert "A股投资研究与决策助手" in s
print(os.environ["ROUTE"],200,len(s))'
done
```

- 通过：六条均 200 且为同一应用 HTML。不通过：任一非 200、5xx、标题不符或网关错误页。
- 限制：这只证明 SPA 回退，不证明登录组件渲染。

### P2 市场页数据字段供数

- 出处：`src/frontend/src/app/routes.tsx:42-43`、`src/frontend/src/api/types.ts:573-612`、`src/backend/app/aggregates/market_overview.py:864-897`；INDEX runbook `deploy/runbooks/benchmark-close.md:22-24`。
- 命令：执行第 0 节 `TB33-PROBE` 一次，读取 `P2`/`I5` 摘要；浏览器登录渲染无合规只读命令，记「未验证」。
- 通过：I5 通过且六张指数卡都有 `price`、`t`。不通过：字段缺失、卡数不足或价格/时标为空；本人视觉渲染仍不得据此签字。

## 2. 接口字段（5 项）

### I1 候选/原因字段与容器内实现（不调用惰性写 GET）

- 出处：`docs/api-contract.md:1361-1371,1386`、`src/backend/app/api/v1/candidate_signals.py:96-137,195-218,227-242`。
- 命令：

```bash
docker exec aia-local-api-1 python -c 'import inspect
from app.api.v1 import candidate_signals as m
s=inspect.getsource(m.signal_out)+inspect.getsource(m.reason_out)
required={"state","valid_until","reason_ids","plan_draft_ids","data_status","data_as_of","gaps","release_condition","released_at","released_by"}
assert all(chr(34)+k+chr(34) in s for k in required)
q=inspect.getsource(m._signal_query)
assert "statement_timestamp" in q and "effective_state" in q
print("candidate/reason fields: PASS; behavior: UNVERIFIED")'
```

- 通过：字段和语句时钟实现均存在。不通过：ImportError、缺字段或缺有效态实现。生产 HTTP 到期/恢复行为因纯 GET 限制记「未验证」。

### I2 限制列表字段

- 出处：`docs/api-contract.md:1325-1340`、`src/backend/app/api/v1/restrictions.py:292-340`。
- 命令：执行第 0 节 `TB33-PROBE`，读取 `I2` 的 HTTP、键名、计数和状态摘要。

- 通过：200 且每条有五个必需键，`status` 只含 active/expired；空 items 为未验证。不通过：非 200、缺键、含 removed 或非法状态。

### I3 草案与建议只读投影

- 出处：`docs/api-contract.md:1414-1418,1489-1501`、`src/backend/app/plans/drafts.py:550-571`、`src/backend/app/api/v1/suggestions.py:45-71`。
- 命令：执行第 0 节 `TB33-PROBE`，读取 `I3_drafts` 与 `I3_suggestions` 摘要。

- 通过：两者均 200 且字段齐全。不通过：非 200、缺键；空 items 为未验证。生成、确认、恢复、丢弃等写行为不在本单执行。

### I4 盘中事件冻结引用字段

- 出处：`docs/api-contract.md:1501,2031-2046,2354`、`src/backend/app/api/v1/signal_events.py:21-54`。
- 命令：执行第 0 节 `TB33-PROBE`，读取 `I4` 摘要；查询代码固定为虚构 `999991.SH`，不再要求外部变量。

- 通过：200 且每项三个引用键存在；空 items 为未验证。不通过：非 200、缺键。SSE 与冻结历史正确性另列未验证。

### I5 `/market/overview` 字段与六指数可见性

- 出处：`src/frontend/src/api/types.ts:573-612`、`src/backend/app/aggregates/market_overview.py:763-800,864-897`；INDEX runbook `deploy/runbooks/benchmark-close.md:22-24`。
- 命令：执行第 0 节 `TB33-PROBE`，读取 `I5` 的 HTTP、顶层/指数键、卡数、完整数和非敏 gap 摘要。

- 通过：六张卡、字段齐全、`price/t` 六项非空；`change_pct/amount` 可空但须有 gap。不通过：非 200、卡数/键不符或任一 `price/t` 空。正常登录失败为 BLOCKED，不冒充 PASS。

## 3. 指数行数与授权（3 项）

执行时点：北京开市日 17:10 后且相关例行任务已结算；此前记未验证，不误判失败。

### X1 当日六指数版本与集合摘要

- 出处：INDEX `src/backend/app/ingest/benchmark_close.py:40-60,83-93`、`deploy/runbooks/benchmark-close.md:22-24`。
- 命令：

```bash
docker exec -i aia-local-postgres-1 sh -c 'psql -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
BEGIN TRANSACTION READ ONLY;
WITH target AS (
  SELECT max(date) d FROM market.trading_calendar
  WHERE is_open AND date <= (now() AT TIME ZONE 'Asia/Shanghai')::date
)
SELECT v.trade_date,count(*) version_rows,count(DISTINCT v.code) index_codes,
       md5(string_agg(DISTINCT v.code,',' ORDER BY v.code)) set_digest
FROM market.index_daily_bar_versions v JOIN target t ON t.d=v.trade_date
WHERE v.seen_at<=now() GROUP BY v.trade_date,v.licence_id ORDER BY v.trade_date;
COMMIT;
SQL
```

- 通过：目标日至少一个许可组 `index_codes=6` 且 `set_digest=1ac8e1bd32d2ed89c883c6f3a1b64dce`；`version_rows>=6`。不通过：无目标日组、数量不是 6 或集合摘要不同。摘要是六个授权代码排序逗号连接的 MD5，不展开代码。

### X2 收据 cap/endpoint 数与代码接受状态

- 出处：INDEX `src/backend/app/ingest/benchmark_close.py:50-60`、`deploy/runbooks/benchmark-close.md:5-22`。
- 命令（只读收据，不打印文件名、ID 或值）：

```bash
docker exec -i aia-local-ingest-1 python -c 'import datetime as dt,json
from pathlib import Path
from app.ingest.benchmark_close import _grant
rows=[]
for p in Path("/run/aia/receipts").glob("index-benchmark-close-*.json"):
 o=json.loads(p.read_text()); g=_grant(p,dt.datetime.now(dt.UTC))
 rows.append((o.get("max_calls_per_licence_day"),len(str(o.get("endpoint","")).split(",")),g is not None))
assert rows and any(cap==7 and endpoints==7 and ok for cap,endpoints,ok in rows)
print({"receipts":len(rows),"valid_cap7_endpoint7":sum(cap==7 and endpoints==7 and ok for cap,endpoints,ok in rows)})'
```

- 通过：至少一份当前有效收据 cap=7、endpoint 数=7 且 `_grant` 接受。不通过：无收据、cap/endpoint 不符或 `_grant` 全拒绝。

### X3 当日请求账不超过 7 且目录至多一次

- 出处：INDEX `src/backend/app/ingest/benchmark_close.py:184-206`、`deploy/runbooks/benchmark-close.md:18-24`。
- 命令：

```bash
docker exec -i aia-local-postgres-1 sh -c 'psql -v ON_ERROR_STOP=1 -At -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
BEGIN TRANSACTION READ ONLY;
SELECT endpoint_key,status,count(*),count(DISTINCT licence_id) licences
FROM ops.ingest_request_log
WHERE requester='index.benchmark.close'
  AND requested_at>=((now() AT TIME ZONE 'Asia/Shanghai')::date::timestamp AT TIME ZONE 'Asia/Shanghai')
  AND requested_at<(((now() AT TIME ZONE 'Asia/Shanghai')::date+1)::timestamp AT TIME ZONE 'Asia/Shanghai')
GROUP BY 1,2 ORDER BY 1,2;
SELECT count(*) FILTER (WHERE status<>'dropped') charged_calls,
       count(*) FILTER (WHERE status<>'dropped' AND endpoint_key='index_bars.list') directory_calls,
       count(*) FILTER (WHERE http_status IN (101,102,103,429)
                        OR mairui_code IN ('101','102','103','429')) error_signals
FROM ops.ingest_request_log
WHERE requester='index.benchmark.close'
  AND requested_at>=((now() AT TIME ZONE 'Asia/Shanghai')::date::timestamp AT TIME ZONE 'Asia/Shanghai')
  AND requested_at<(((now() AT TIME ZONE 'Asia/Shanghai')::date+1)::timestamp AT TIME ZONE 'Asia/Shanghai');
COMMIT;
SQL
```

- 通过：`charged_calls<=7`、`directory_calls<=1`、`error_signals=0`；X1 已齐全时允许 0 请求。不通过：超 cap、目录重复非 dropped 调用或出现上述错误码。

## 4. 迁移版本与目标头（2 项）

### M1 库版本保持 0058

- 出处：`src/backend/migrations/versions/0058_m1206_cd02_stop_loss_cooling.py:1-35`；三项改动均无 migrations 文件。
- 命令：

```bash
docker exec -i aia-local-postgres-1 sh -c 'psql -At -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT version_num FROM public.alembic_version"'
```

- 通过：恰一行 `0058`。不通过：其他版本、多行或查询失败；不得为通过而自动 upgrade/downgrade。

### M2 三个固定改动均为运行树祖先且未新增迁移

- 出处：`docs/api-contract.md:46,2344-2355`（#890 定稿），INDEX `docs/reviews/DIR-INDEX-COVERAGE-IMPL.md:1`。
- 命令：

```bash
git -C /mnt/f/ashare-invest-assistant/.worktrees/main-live merge-base --is-ancestor 5092b11572161d95bcd4f2eb8014aceb98d88cb9 HEAD &&
git -C /mnt/f/ashare-invest-assistant/.worktrees/main-live merge-base --is-ancestor dd41f481feef4e9482df7e1a6cb608c39eb32a25 HEAD &&
git -C /mnt/f/ashare-invest-assistant/.worktrees/main-live merge-base --is-ancestor 7821517f HEAD &&
git -C /mnt/f/ashare-invest-assistant/.worktrees/main-live diff --name-only 06f865319988d817a2fe11fe6994b981956893c8..HEAD -- src/backend/migrations
```

- 通过：三个 ancestor 均退出 0，最后 diff 为空。不通过：任一退出非 0、目标头缺失或出现迁移文件。运行树 locked 不影响只读命令。

## 5. 容器标签与健康（3 项）

### C1 八服务 healthy 与 ready

- 出处：`deploy/compose/docker-compose.yml:69-79,97-141,176-227,263-295,459-492`；健康语义 `docs/api-contract.md:2203`。
- 命令：

```bash
docker ps --filter label=com.docker.compose.project=aia-local --format '{{.Names}} {{.Status}}'
curl -sS http://127.0.0.1:8080/api/v1/health/ready | python3 -c 'import json,sys
d=json.load(sys.stdin); print({k:d.get(k) for k in ("status","db","redis","ingest")})
assert d["status"]=="ok" and all(d.get(k)=="ok" for k in ("db","redis","ingest"))'
```

- 通过：八个常驻服务均 healthy，ready HTTP 200 且 status/db/redis/ingest 均 ok。不通过：数量不足、非 healthy、非 200 或任一组件非 ok。

### C2 后端镜像一致且相对同步前已更新

- 出处：`deploy/compose/docker-compose.yml:133-140,176-182,220-227,263-287`。
- 命令：`OLD_BACKEND_IMAGE_ID` 取同步前只读记录，缺该基准则“更新”部分未验证。

```bash
docker inspect --format '{{.Name}} {{.Image}} {{.Config.Image}}' aia-local-api-1 aia-local-worker-1 aia-local-ingest-1 aia-local-beat-1 aia-local-signal-rt-1
python3 -c 'import os,subprocess
names=["api","worker","ingest","beat","signal-rt"]
ids=[subprocess.check_output(["docker","inspect","-f","{{.Image}}",f"aia-local-{n}-1"],text=True).strip() for n in names]
assert len(set(ids))==1
old=os.environ.get("OLD_BACKEND_IMAGE_ID")
if not old: print("UNVERIFIED: no old image baseline")
else: assert ids[0]!=old
print("backend image set consistent")'
```

- 通过：五容器 Config.Image 均为 `aia-backend:aia-local`，实际 Image ID 相同且不同于旧基线。不通过：镜像分叉、标签不符或仍等于旧 ID。

### C3 一次性 job 成功且 postgres/redis/nginx 未被重建

- 出处：`deploy/compose/docker-compose.yml:69-79,303-379,459-492`。
- 命令：同步前保存 `StartedAt` 到仓库外基线；同步后比较，缺基准则未验证。

```bash
docker ps -a --filter label=com.docker.compose.project=aia-local --format '{{.Names}} {{.Status}}' | python3 -c 'import sys
rows=sys.stdin.read().splitlines()
for job in ("migrate","timescale-apply","db-roles"):
 matches=[r for r in rows if f"-{job}-1 " in r]
 assert matches and all("Exited (0)" in r for r in matches),job
print("one-shot jobs: PASS")'
docker inspect --format '{{.Name}} {{.State.StartedAt}}' aia-local-postgres-1 aia-local-redis-1 aia-local-nginx-1
```

- 通过：三个 job 均 Exited (0)，三常驻服务 StartedAt 与同步前相同。不通过：job 非 0/缺失或任一 StartedAt 改变；不得为修复清单而重启它们。

## 6. compose 合成层（3 项）

### L1 config_files 文件集合未丢

- 出处：`deploy/scripts/compose.sh:365-373`（普通路径 base/dev）；现役逐服务集合来自只读容器标签，三项 PR 未含外部层内容，故层内容语义「未验证」。
- 命令：

```bash
python3 -c 'import json,subprocess
expected={"api":["docker-compose.yml","docker-compose.dev.yml","d1-override.yml","amount-evidence-env.compose.yml"],"worker":["docker-compose.yml","docker-compose.dev.yml","amount-evidence-env.compose.yml"],"ingest":["docker-compose.yml","docker-compose.dev.yml","d1-override.yml"],"beat":["docker-compose.yml","docker-compose.dev.yml"],"signal-rt":["docker-compose.yml","docker-compose.dev.yml"]}
from pathlib import Path
for svc,want in expected.items():
 name=f"aia-local-{svc}-1"; raw=subprocess.check_output(["docker","inspect","-f","{{index .Config.Labels \"com.docker.compose.project.config_files\"}}",name],text=True).strip()
 got=[Path(x).name for x in raw.split(",")]
 assert got==want,(svc,got)
 print(svc,len(got),"PASS")'
```

- 通过：api 4 层、worker/ingest 3 层、beat/signal-rt 2 层，顺序和文件名完全一致。不通过：缺层、多层或顺序改变。完整绝对路径还须与同步前基线一致，否则未验证。

### L2 有效 env 键、挂载目标和 extra-host 键未丢

- 出处：`deploy/compose/docker-compose.yml:133-167,176-214,220-257`；外部层内容不属三项 PR，具体值未验证。
- 命令（只输出键/目标，不输出值或地址）：

```bash
for svc in api worker ingest; do
  docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "aia-local-$svc-1" | cut -d= -f1 | sort -u > "/tmp/tb31-$svc-env-keys"
  docker inspect -f '{{range .Mounts}}{{println .Destination}}{{end}}' "aia-local-$svc-1" | sort -u > "/tmp/tb31-$svc-mounts"
done
python3 -c 'from pathlib import Path
for svc,keys in {"api":{"DAILY_AMOUNT_UNIT_EVIDENCE","MAIRUI_MODE","REALTIME_QUOTES_SOURCE"},"worker":{"DAILY_AMOUNT_UNIT_EVIDENCE"},"ingest":{"MAIRUI_MODE","REALTIME_QUOTES_SOURCE"}}.items():
 got=set(Path(f"/tmp/tb31-{svc}-env-keys").read_text().splitlines()); assert keys<=got,(svc,keys-got)
for svc in ("api","worker"):
 got=set(Path(f"/tmp/tb31-{svc}-mounts").read_text().splitlines()); assert "/run/aia-daily-amount-unit.json" in got
print("env keys and mounts: PASS")'
docker inspect -f '{{range .HostConfig.ExtraHosts}}{{println .}}{{end}}' aia-local-ingest-1 | sed 's/:.*//' | sort -u
```

- 通过：三个服务必需 env 键齐全，api/worker 挂载目标存在，ingest 至少保留原 extra-host 主机键。不通过：任一键/挂载缺失或主机键为空。值是否与原层逐字一致未验证，必须靠同步前后掩码摘要比较才能签字。

### L3 应用依赖链保持 db-roles 在应用前

- 出处：`deploy/compose/docker-compose.yml:69-79,303-379`、`deploy/scripts/up.sh:8-16,88-114`。
- 命令：

```bash
python3 -c 'import datetime as dt,subprocess
def stamp(name,key):
 raw=subprocess.check_output(["docker","inspect","-f","{{.State."+key+"}}",name],text=True).strip()
 return dt.datetime.fromisoformat(raw.replace("Z","+00:00"))
jobs=[stamp(f"aia-local-{n}-1","FinishedAt") for n in ("migrate","timescale-apply","db-roles")]
apps=[stamp(f"aia-local-{n}-1","StartedAt") for n in ("api","worker","ingest","beat","signal-rt")]
assert min(apps)>=max(jobs),(min(apps).isoformat(),max(jobs).isoformat())
print("jobs completed before applications: PASS")'
```

- 通过：db-roles Exited (0)（由 C3 检查），且 `min(app StartedAt)>=max(job FinishedAt)`。不通过：db-roles 失败、任一应用先于任一 job 完成启动、零时标或 `--no-deps` 留下无法证明的顺序。

## 7. 未验证项汇总（不得以其他 PASS 代替）

- 登录后的页面组件、图表、交互和视觉渲染；匿名 200 不代表已验证。
- 候选到期投影的真实 HTTP 行为、末因解除恢复原草案、同批首版归档、POST/DELETE/确认/关闭等写路径；生产只读单不执行，须沿用隔离 PG 测试证据。
- SSE、断线续传、存储态与当前有效态对拍。
- 任一空 items 接口的逐条字段行为；测试账号配置不可读、被禁用或正常登录失败时五项均记 BLOCKED，不换账号、不绕过。
- 外部 compose 覆盖层的具体环境值、挂载源内容和 host 地址；本清单只验键/路径/层未丢。
- 缺同步前镜像、StartedAt、完整 config_files 或掩码摘要基线时的“更新/未变”判断。
