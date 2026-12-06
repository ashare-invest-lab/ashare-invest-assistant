新账号建队先看 [NEW-ACCOUNT-SETUP.md](NEW-ACCOUNT-SETUP.md)

> **2026-12-02 运维交接与计数订正**：见 [grok-1202/05-ops-handoff.md](grok-1202/05-ops-handoff.md)（本段承接并替代 #656 的日线补采计数口径，原 #656 保留可读；完整原始归档见 [`a00d7604`](https://github.com/ashare-invest-lab/ashare-invest-assistant/tree/a00d7604a0100293c06970139a8d5dd15de44127/docs/handover/grok-1202)）；文中 Grok 负责人、在途与下一批状态均为 2026-12-02 当时的历史快照，不代表现行分工或批次。

# 脱敏收尾交接手册（草案）

> T-A46 收口：2026-11-08 MST。当时已合并/推送并部署基线为 7e167f7（历史，T-O35），迁移 head=0027；该次仅补文档与脱敏归档，未执行推送、部署或测试。
>
> 当前 `origin/main=43b252ab101cfd632a82e9506ee10ee95fddec52`（2026-11-10，第 12 批）。此前第 11 批 `bb27e7110942cb277f1760202c291395b076e88b`、第 10 批 `00538a1760d704eab6c36789ae36a0784a9566b9`、第 9 批 `3ede1c2c0fbc46da0aca159b337037fd7e32f5e5` 仅作历史引用。G7 现状与用户本人决定项见 [START-HERE.md](START-HERE.md)。

## 阅读顺序
先读 [START-HERE.md](START-HERE.md)（必读导航、用户本人决定项与当前卡点）。
1. [进度、看板与阻塞](progress-board.md)：先判断哪些只是本地实现，哪些仍待复审。
2. [角色、目录与团队规则](roles-rules.md)：明确接班权限与审批边界。
3. [本地部署与检查](local-operations.md)：默认隔离回放，先核验版本与迁移门槛。
4. [另行补齐的私有前置](private-prerequisites.md)：仅名称/用途，不含任何值或样本。
5. [数据验证交接（G2 剩余键、T-B86/T-B59）](data-validation-handoff.md)：新团队续做 F21/F23/F14/F15 与实测批次的步骤（T-A110）。G7 代批与晋级只引用 T-A109，见该文第 5 节（随 T-A109 合入）。

## 权威依据与冲突处理
- 产品架构：[plan](../plan.md)；接口：[api-contract](../api-contract.md)；当前最小切片：[plan-phase2-next](../plan-phase2-next.md)。明确的新裁定优先于旧描述；后续正式修订仍须核对。
- 历史评审可从 [reviews](../reviews/) 查证。实现已提交、角色自测通过、架构复审通过、测试集成通过、运维试合通过、用户批准上线是不同状态，不得互换。
- 仓库外的任务、状态、报告、规则原档是本草案的只读依据，没有原样拷入仓库。原档会过时或包含私密标识；接班需要的是经过复核的脱敏摘要，不是原始聊天或日志。
- 旧根 README 的“骨架/占位”是早期描述，不代表所有后续业务未实现；同样不能据新功能提交声称整个阶段已验收。
- 本文不包含人员姓名、账户、内部通信ID、代理ID、真实密钥、个人目录、私有样本内容或原始服务响应。

## 已知交接与收尾签字栏
| 项目 | 已确认内容 / 保留项 |
|---|---|
| 本次交接任务 | T-A44；原交接草稿 T-A39（373b680） |
| 最终合并/推送基线 | 【历史·T-O35/T-A46】7e167f748cb6214432561a4e57f6da34488fc0fa（7e167f7）；当时 origin/main 与用户电脑一致，迁移 head=0027。【历史·第 9 批】`3ede1c2c0fbc46da0aca159b337037fd7e32f5e5`。当前 `origin/main=43b252ab101cfd632a82e9506ee10ee95fddec52`，以 START-HERE 为准 |
| 已知测试冻结/结果 | T-A41（8fdfb11）：05j解释相关55通过；T-A42（3fcb354）：7节点因PG不可用未跑；T-A43（ef090fa）：后端抽测2通过、ACL393项仅state.id差异，现按新裁定解除；T-O33报告原7节点通过 |
| 运维评审分支/提交 | review/T-O33-candidate：afccd5e；运维修复5a26d17，通过；条件候选不冒充最终合并 |
| 用户审批 | 交接当时（T-A46）记「G7待用户本人测试后审批」。T-A109（2026-11-10）已修订代批条款，见 plan 2.5.13 与 docs/reviews/T-A109-g7-delegation.md；推送/本机部署授权边界见roles-rules及team/rules/standing-auth-2026-11-08.md，不自动扩展真实麦蕊/其他外部操作或未覆盖卡片的 G7 |
| 推送结果 | 【历史·T-O35】当时确认 origin/main=7e167f7，用户电脑同一基线；T-A46 文档当时未 push。其后多批已推，当前见文首 |
| 部署方法 | 见local-operations：fetch+ff-only→备份→新库恢复校验→closeout deploy；绝不 down -v。T-O35已部署到0027；带数据降级/再升维护窗口复验仍不能据此认定完成 |
| 私密交付渠道 | 密钥与私有样本不入库，由用户本人另行提供 |
| 下一负责人 | 用户的另一个Grok账户团队；先处理测试隔离设施及下列未完项，不自动启用真实调用；G7 仅可按 T-A109 在授权范围内代批 |

接班第一步：核对上述版本和实际工作树，不自动重启暂停队列，不把未提交修改算作交付，不默认有任何账号或凭据访问权。

DeepSeek：未用，原因 本任务明确禁止使用，且涉及权限与交接边界。

## 团队文本与待办
- [脱敏团队资料](team/README.md)：tasks/reports/rules与board、token-rules、vision；不包含私密目录、二进制证据或报告子目录。历史记录不视为新派单。
- [Bot 职责设定原文](team/bots/bot-profiles.md)：各角色 Bot 的名称、职责、权限边界与协作方式，新团队可直接复用。
- [最新待办](progress-board.md)：T-T22隔离设施、P2N-08剩余、P2N-09、H-01、多周期/前端SSE及交易时段提醒端到端验证。
