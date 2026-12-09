# DS-DOCLINK-1209 docs/ Markdown 链接死链普查

- 抬头：2026-12-09 15:14 MST（America/Denver；北京 2026-12-10 06:14 CST）｜执行人：ai.3（%4）｜单据：`pane/DS-DOCLINK-1209.md`
- 固定基线：`origin/main`=`b44ee8c4103cf4a951aae2f3ff1e48f9faab494a`（`git fetch origin main` 实测；与上次相同）；工作树 `.worktrees/DS-DOCLINK-1209`，分支 `cli/DS-DOCLINK-1209`。
- 范围：`docs/` 下全部 `.md`（含子目录，754 个）；仓库根/其他工具 `.md` 未纳入，范围固定为 docs/。
- 方法：逐文件读取文本，跳过 ```/~~~ 围栏代码块与行内反引号代码；正则提取 `[文字](目标)`、`![图](目标)`、`[标签]: 目标`、HTML `href=`/`src=`；目标按文档目录解析（URL 解码、去 `#anchor`/`?query`），用 `git ls-tree -r --name-only origin/main` 的树判断文件/目录，不用工作树磁盘状态。
- 分类：外部 `http/https/mailto/#纯锚点` 单独计数；死链=解析后文件不在基线树；目录=解析到目录；越界=`../` 出仓库；绝对=以 `/` 开头；带锚点且文件存在=文件存在、锚点未验证。

## 汇总

- 扫描文件：**754**；链接总数（含外部/锚点/引用式）：**1208**。
- 命中文件：valid **435**、带锚点且文件存在 **20**、指向目录 **2**、越出仓库根 **0**、绝对路径 **0**、纯锚点 **1**、外部 **745**（http/https 745、mailto 0、其他 scheme 0）、**死链 5**。
- 死链去重后：**5** 条；死链引用总数：**5**。

## 死链（按被引用次数降序；同一目标合并）

| 死链目标（仓库相对） | 引用次数 | 引用文档（路径:行） |
|---|---:|---|
| `docs/handover/ashare-invest-assistant/deploy/drills/20261101T195840Z-restore-drill.md` | 1 | `docs/handover/team/reports/T-O08.md:160` |
| `docs/handover/ashare-invest-assistant/deploy/drills/20261101T195920Z-restore-drill.md` | 1 | `docs/handover/team/reports/T-O08.md:161` |
| `docs/handover/ashare-invest-assistant/deploy/drills/20261101T200003Z-restore-drill.md` | 1 | `docs/handover/team/reports/T-O08.md:162` |
| `docs/handover/team/reports/T-T21-closeout-logs/failures.md` | 1 | `docs/handover/team/reports/T-T21.md:12` |
| `docs/handover/team/reports/T-T22-closeout-logs/failures.md` | 1 | `docs/handover/team/reports/T-T22.md:10` |

## 其他异常分类

- 指向目录：2 条；越出仓库根：0 条；绝对路径：0 条；纯锚点：1 条。
- 带锚点且文件存在：20 条；文件存在已核，`#section` 是否存在**未验证**，不猜。
- 外部链接：745 条（http/https 745、mailto 0、其他 0），未判死链。

## 未验证与限制

- 未做网络可达性检查；所有 http/https/mailto 仅计数，未访问。
- 带锚点且文件存在的链接只核了文件，未验证 `#section` 锚点是否存在。
- 未验证 Markdown 渲染器行为（如引用式链接大小写、嵌套括号、HTML 属性转义等边界）；正则口径可能漏掉极少数非常规写法。
- 未覆盖 docs/ 之外的 `.md`（仓库根 README、工具目录等），范围固定为 docs/。
- 未跑 pytest/服务/数据库/容器；未读 `.env`；未 `docker inspect`。

## 越界与脱敏自述

- 只读：只读 docs 文本、Git 基线树与状态；未改任何文档/代码、未跑 pytest、未起服务、未读 `.env`、未 `docker inspect`、未动运行树/容器/密钥/HALT；只新建本报告并推 `cli/DS-DOCLINK-1209`。
- 报告只给文档路径、行号、目标路径与分类；未抄链接目标中的敏感内容，未输出真实证券代码、价格、持仓、连接串、证书、口令、Cookie、令牌或环境值。

## 门禁自检

- UTF-8 无 BOM；抬头完整日期时间带时区；结论/范围/方法/汇总/死链/其他异常/未验证/越界/门禁齐全；754、1208、各分类与死链去重 5 均由脚本统计；无真实证券代码、持仓、价格、连接串、证书。

