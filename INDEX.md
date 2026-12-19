# NIO for Home Assistant / ha-nio 项目索引

本文件是车辆子仓的入口地图；操作和发布状态以 `README.md`、`docs/PLAN.md`、代码与通过的测试为准。最后核对：2026-12-19。

## 身份与边界

- GitHub fork：`BillDior/ha-nio`；开发分支 `feature/ha-core-foundation`；`main` 仍是上游发布线。
- 上级来源：`genelee26/ha-nio`。`third_party/NIO-Dash-iOS` 是固定到上游提交的参考 submodule，只用于核对车况、算法和设计语义，不是运行时依赖。
- 目标：把 NIO 车辆、历史、订单、提醒/Dashboard 能力集中在 HA 后端，前端由 HA 提供；不依赖手机模拟器常驻。
- 作为 submodule 被 HA 配置父仓在 `vendor/ha-nio` 引用；部署只安装本仓内部的 `custom_components/nio`，不把仓库根当作 HA 集成目录。父仓固定已推送提交；本仓不编辑父仓或 HA 主机。
- 当前功能是开发候选，不等于已经通过 HACS 发布。`README.md` 的状态表比 `docs/PLAN.md` 的阶段验收记录更适合判断现状；PLAN 中“尚未提交/推送”等句子可能是历史记录。

## 代码地图

| 路径 | 职责 |
| --- | --- |
| `custom_components/nio/__init__.py`、`config_flow.py`、`const.py` | HA 生命周期、配置/选项、常量与安全开关 |
| `coordinator.py`、`sensor.py`、`binary_sensor.py`、`device_tracker.py` 等 | HA 实体与数据刷新适配层 |
| `api.py` | 受控 NIO HTTP 请求、动态签名、状态/账号/控制协调；测试通过 AST 抽取类和注入依赖 |
| `services.py`、`services.yaml` | HA 服务定义、权限/确认/开关边界 |
| `checkin_coordinator.py`、`history_coordinator.py`、`orders_coordinator.py`、`realtime.py`、`push.py` | 签到、历史持久化、订单分页同步、WebSocket 实时连接与通知 |
| `e2e.py`、`pin_crypto.py` | E2E 签名/证书与 PIN 加密边界，只有显式控制路径可使用 |
| `static/nio-car-card.js` | 车辆卡片前端；另有全景/仪表盘相关契约测试 |
| `strings.json`、`translations/`、`manifest.json`、`hacs.json` | 翻译、依赖、版本与 HACS 元数据 |
| `custom_components/nio/nio_core/` | 尽量平台无关的签名、身份、模型、控制、签到、历史、提醒、推送、WebSocket 原语；`pyproject.toml` 的 `nio-ha-core` 可独立构建 |
| `tests/` | 合成捕获、核心、适配器、PIN/E2E、前端契约测试；真实凭据不得进入 |
| `third_party/NIO-Dash-iOS/` | 固定提交的只读参考工程；不构建移动 App、不导入 HA 运行路径 |
| `docs/PLAN.md`、`README.en.md`、`THIRD_PARTY_NOTICES.md` | 阶段设计/验收、英文说明与第三方归属 |

## 任务路由

- 签名、RVS 字段、能量/轮胎/门窗解析：从 `nio_core/signing.py`、`models.py` 或相应适配器与 `test_nio_core.py`/`test_panorama_adapter.py` 入手。
- 历史、能耗、预测：`nio_core/history.py`、`history_coordinator.py`、`test_history*.py`；缺失值不能冒充 0，真实样本不足应保持未知。
- 订单/换电/服务：`orders.py`、`orders_coordinator.py`、`test_order_ranking.py`、`test_orders_adapter.py`、`test_orders.py`。
- 控制、PIN、E2E：先读 `nio_core/controls.py`、`pin_crypto.py`、`e2e.py`、`api.py` 的保护分支和 `test_*control*`、`test_pin*`、`test_e2e*`。这里是高风险区域。
- 实时、推送、提醒：`realtime.py`、`push.py`、`nio_core/ws.py`、`nio_core/push.py`、`nio_core/alerts.py` 及对应测试；长连接必须不阻塞 HA bootstrap。
- HA 实体/服务/翻译：先改适配层和翻译源，再查生成/静态契约。`README.md` 的移动端/部署验收记录不能替代当前本地自动化测试。

## 验证

当前分支 2026-12-19 的基线：完整 Python `unittest discover -s tests -p 'test_*.py'` 为 158 项通过，`node tests/test_panorama_card.cjs` 通过。完整 Python 套件使用仓库外的隔离虚拟环境，并安装 `cryptography` 与 `pycryptodome==3.23.0`；核心 `nio_core` 本身保持标准库依赖。

README 给出的快速入口（在仓库根执行）：

```powershell
python -I -X utf8 -m unittest discover -s tests -p 'test_nio_core.py' -v
python -I -X utf8 tests/test_capture.py
python -I -X utf8 tests/test_orders.py
python -I -X utf8 tests/test_pure_logic.py
python -I -X utf8 -m unittest discover -s tests -p 'test_*adapter.py' -v
node tests/test_panorama_card.cjs
```

`tests/test_checkin.py` 会临时打开测试模块内的启用标记来验证启用流程，生产 `CHECKIN_ENABLED=False` 仍是默认安全状态；只运行 README 快速入口不等于跑了全部 158 项。测试依赖缺失时安装到临时的仓库外 venv，不提交环境文件。

## 凭据与车辆安全

- NIO token、refresh token、账号配置、车辆 ID、证书/私钥、PIN、设备绑定和原始抓包永不入库。测试用 `synthetic-*`、临时 RSA/PIN 或 mock session。
- 不使用真实账号、PIN 或车辆进行普通调试。锁/解锁、解锁启动、空调、寻车、签到、真实推送订阅/测试、证书交换或其他有副作用的服务调用必须由用户明确要求，并遵守设备端确认；测试只证明请求形态，不代表允许执行。
- 不在日志/异常里返回 token、PIN 密文、证书、ticket 或控制 response 的未审查字段；诊断需保持脱敏。默认只读/控制开关、PIN 只尝试一次、风险冷却、防重放、E2E 字段不可为方便绕过。
- 凭据库是用户级 `cred.cmd`；缺失标签由用户自己隐藏录入，不从 HA `.storage`、`/config/nio-certs`、旧抓包或 scratch 文件复制。

## Git 与发布

- `origin` 指向 `BillDior/ha-nio`，`upstream` 指向 `genelee26/ha-nio`。开发提交推到 `feature/ha-core-foundation`，不要直接推上游 main，不把 fork main 当成当前功能。
- 父仓更新前先推送本仓提交并验证远端 SHA 存在。HACS 版本/发布包、`manifest.json` version 与开发分支是否发布是不同步骤，未经用户要求不要打 tag 或创建 release。
- `third_party/NIO-Dash-iOS` 固定提交；只有需要移植参考语义时才升级，升级后重跑相关脱敏测试。
