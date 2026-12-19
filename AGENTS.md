# Agent instructions for ha-nio

先读 `INDEX.md`、`README.md` 的状态与相关源码。此仓库是车辆集成，任何便利都不能越过真实车辆控制和凭据边界。父仓若同时出现，父级 HA 规则仍适用，本文件提供更具体的子仓约束。

## 安全红线

- 真实 NIO token、refresh token、账号配置、车辆标识、PIN、证书私钥、设备配置和私人历史不能出现在代码、测试、文档、命令输出或 Git。用 synthetic/mock 与临时生成密钥。
- 未获用户明确授权，绝不向真实 NIO 服务或车辆发送有副作用的请求：锁/解锁/解锁启动、空调、寻车、签到、PIN 验证、E2E 签名、证书注册/交换、推送订阅/测试、设置或服务调用。普通单测只能调用 fake session。
- 不削弱 `READ_ONLY_MODE`、`CONTROL_ACTIONS_ENABLED`、`CHECKIN_ENABLED`、PIN 一次性尝试、风险冷却、操作确认、防重放、E2E 签名字段、脱敏诊断或 HA 权限检查。默认 `CHECKIN_ENABLED=False` 是部署选择，不要顺手改为 True。
- 不读取 `/config/nio-certs`、HA `.storage/nio_*`、旧抓包或硬编码账号来补测试。需要真实线上验证时先停下说明风险并取得明确指令。凭据统一用用户级凭据库（调用约定见用户级 harness 指令），秘密只注入子进程 `T3_SECRET`，不打印。

## Harness 与编辑方式

- 从 `INDEX.md` 路由到最小文件。对 `api.py`、`sensor.py` 等大适配器先按函数/常量名 `rg`；不要递归读 `third_party/NIO-Dash-iOS` 整个移动工程，也不要把 150 张品牌图读入上下文。
- 小改直接最小补丁。涉及签名、PIN/E2E、控制白名单、后台连接、凭据/证书、持久化迁移或跨父仓版本时先列简短计划及威胁边界。
- 只有用户或上层 harness 明确要求时启用子 agent。并行写任务用独立工作树或清晰文件所有权；不要让多个 agent 同时改 `api.py`、`services.py`、`static/nio-car-card.js` 或翻译生成组。
- 不改 `third_party/NIO-Dash-iOS` 参考代码来实现功能；需要时在 `nio_core`/适配层写清楚移植依据与许可证。
- 改了模块职责、入口、测试命令或安全开关，更新 `INDEX.md` 与必要的 README/PLAN 状态。PLAN 是阶段记录，不把历史“未推送/已验证”文字当当前事实。

## 验证

- 快速回归按 README：核心、capture、orders、pure logic、adapter unittest、Node panorama card。完整 Python suite 需要 `cryptography` 与 `pycryptodome==3.23.0`，装在临时仓库外虚拟环境。
- 修改 API 形状同时跑对应 adapter 测试；修改签名/PIN/E2E/控制时至少跑全部相关合成测试，并检查敏感字段没有被返回或记录。
- 默认 `npm`/Node 前端契约：`node tests/test_panorama_card.cjs`；修改 Python 或翻译文件时检查 `strings.json` 与 `translations/en.json`、`zh-Hans.json` 的键一致。
- 测试通过只能说明合成行为；最后报告不得写成真实车辆动作已验证或已执行。未安装依赖/未跑云端 HA 测试如实说明。
- 提交前 `git diff --check`、审查 diff、检查新文件不含真实车架号、账号、手机号、token、证书或抓包。不要提交 `.venv`、缓存、build/dist/egg-info。

## Git 与父仓

- `origin` 是 `BillDior/ha-nio`，`upstream` 是 `genelee26/ha-nio`。日常开发分支 `feature/ha-core-foundation`；未明确要求不推 `main`、不改写历史、不 force push。
- 只有用户要求或任务明确包含提交/推送时才 Git 写入；只暂存本任务变更，保留别人的脏文件。
- 需要父仓更新时先推送本仓提交并核对远端 SHA，再让 HA 配置父仓更新 `vendor/ha-nio` 指针；实际安装目录仍是 HA 的 `custom_components/nio`。父仓或 HACS 发布由单独明确步骤处理。
