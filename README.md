# NIO for Home Assistant

面向 Home Assistant 的蔚来车辆与服务看板，基于 [genelee26/ha-nio](https://github.com/genelee26/ha-nio) 扩展，参考 [kissggj123/NIO-Dash-iOS](https://github.com/kissggj123/NIO-Dash-iOS) 的车况、服务与分析能力。

目标是把车辆能力集中在 HA 后台，手机、平板和电脑使用同一套 Web 看板；不依赖 iOS、Android App 或模拟器持续运行。

## 当前状态

当前开发分支 `feature/ha-core-foundation` 已推送到 GitHub fork，尚未发布新版本。GitHub fork 的 `main` 仍是上游代码，不能把未发布能力当作 HACS 已提供的功能。

| 能力 | 状态 |
| --- | --- |
| 完整 RVS 只读查询与原样重放 | 已验证 |
| 每次请求生成新时间戳与签名 | 已验证的 HA 基线已纳入本项目 |
| 电量、两种续航、门窗、温度、车辆状态、四轮胎压 | 已在现有 HA 验证 |
| EC6 渲染卡片、移动端布局 | 已在现有 HA 验证 |
| 驾驶 / 白天 / 夜间 5 / 15 / 30 分钟刷新 | 已配置并验证 |
| 平台无关 `nio_core` | 第一阶段本地完成：22 项核心测试、适配测试和独立 wheel 安装通过 |
| 六分类全景看板、胎温、采样时间、充电详情、门窗与舒适详情 | 已部署到现有 HA，支持未知值与独立采样时间 |
| 换电与服务订单、覆盖范围、费用、站点排行与账单详情 | 真实游标分页已验证，已记录 100 笔；12 小时同步与每页 10 分钟完整回填，未完成时标近期覆盖 |
| 最近行程与历史 | 已实现小时级最近行程查询、HA Store 持久化和去重；日里程为 HA 已观测里程，不冒充官方日里程 |
| SOC 差值能耗与微型预测 | 已实现有效段过滤、容量配置、标准库岭回归及可迁移权重；需真实有效样本；本人 HA 已配置用户确认的 100 kWh 容量，未知容量不计算 |
| HA 中短信重新认证 | 已实现基于捕获账号配置的短信与验证码流程；不依赖模拟器常驻，已完成真实短信登录与同车验证，新 token/refresh token 已保存 |
| refresh token 自动续期 | 未确认真实刷新接口，不冒充短信重登录或动态重签 |
| 每日签到与连续天数 | 官方接口真实成功，HA Store 恢复；每日最多一次，失败当天不重试 |
| 远程车控 | 两次分别授权的锁车均返回 resource_not_found，未受理；官方运行时基地址、表单 device_id 与路径匹配器已核对，端到端协议仍在研究，默认关闭 |
| 数字钥匙 | 云端只读查询成功，仅返回脱敏数量；蓝牙终端适配未实现 |

完整验收范围和阶段顺序见 [实施计划](docs/PLAN.md)。

## 架构

```text
custom_components/nio/
├── nio_core/              # 纯 Python：签名、客户端身份、车况与采样模型
├── api.py                 # HA HTTP 适配：aiohttp、错误分类
├── coordinator.py         # 统一轮询与退避
├── config_flow.py         # HA 配置和重新认证
├── sensor.py              # HA 实体映射
└── static/nio-car-card.js  # Web 卡片：只读取 HA 数据
third_party/NIO-Dash-iOS/   # 固定提交的上游参考，不作为运行时依赖
```

- **核心层**不导入 Home Assistant、SwiftUI、CoreML 或 Android SDK，也不自行保存凭据、创建后台轮询。
- **HA 适配层**持有凭据、调用 NIO API、管理实体和持久化；同一车辆只有一个状态协调器。
- **Web 层**使用 HA 状态和服务，不直接访问 NIO API，不持有车辆 token 或签名密钥。
- 核心放在集成目录中是为了随 HACS/手动安装一起交付；它仍可以单独导入和测试，之后确有独立消费者时再拆成外部包。

## 凭据与签名

配置需要本人车辆的状态请求、账号 token，以及动态签名密钥。密钥只在 HA 配置或本机私密存储中保存，不进入源码、示例、测试数据和 submodule。

动态签名覆盖请求方法、路径、解码后排序的参数、应用密钥与完整 Authorization。每次轮询重新生成 timestamp 和 sign，不依赖旧抓包签名长期有效。

客户端身份保持同一组 `app_id`、`app_ver`、`device_id`、`User-Agent` 和 `User-Guid`，主 App 来源优先；缺少捕获的 User-Guid 时，按参考项目使用同一 device_id。

**重新签名不是 token 续期。** 当前 token 被拒时，由 HA 的重新认证流程暂停自动查询并提示更新凭据；短信表单已实现：使用同组捕获账号配置中的加密手机号、客户端参数与新 POST 签名；用户主动发一次短信、输入验证码，同车查询验证后保存新 token。此路径不实现任意新手机号加密，首次配置仍需本人官方 App 的账号请求配置。自动续期尚无真实刷新接口。服务器返回的到期时间是标称期限，不替代实际的失效处理。

## 数据与刷新

默认驾驶 5 分钟、白天 15 分钟、夜间 30 分钟，所有卡片共享协调器数据，不为每张卡片各发一个查询。

车辆采样时间和 HA 获取时间分别记录：新获取的响应也可能包含休眠车辆的旧采样。缺失值保持未知，不填成 0；四轮胎压使用 bar，胎温使用摄氏度。限流、网络错误、签名错误和账号认证错误分别处理。

历史、订单与分析将使用自己的低频采集节奏，不把遥测轮询频率直接套用到所有服务接口。

## vivo 与其他终端

使用官方 Home Assistant App 或浏览器打开同一个 HA 服务即可访问车辆和全屋看板。远程访问可复用已有 Tailscale 子网连接；不需要把 NIO 密钥放进手机，也不需要另建 NIO-Dash 安卓客户端。

车辆视图位于 HA 的 `/home-floor/car`，使用 `custom:nio-panorama-card`。六类车况和近期服务记录采用石墨灰 / 深蓝 / 青色强调；保留 `custom:nio-car-card` 与原有车型/涂装选择，不复制上游的粉嫩主题。

## 开发与测试

```bash
git clone --recurse-submodules https://github.com/BillDior/ha-nio.git
```

已克隆仓库可执行 `git submodule update --init`。上游参考版本见 [third_party/README.md](third_party/README.md)，不要对参考工程运行移动端构建或把它导入 HA 运行路径。

核心测试只需要 Python 3.12 或更新版本：

```bash
python -I -X utf8 -m unittest discover -s tests -p 'test_nio_core.py' -v
python -I -X utf8 tests/test_capture.py
python -I -X utf8 tests/test_orders.py
python -I -X utf8 tests/test_pure_logic.py
python -I -X utf8 -m unittest discover -s tests -p 'test_*adapter.py' -v
node tests/test_panorama_card.cjs
```

安装核心包进行独立使用可执行 `python -m pip install .`，它不安装 Home Assistant。集成测试需要另行准备与目标 HA 对应的依赖环境。

手动部署时，完整复制 `custom_components/nio/`，包括 `nio_core/` 与静态资源；先备份现有集成与仪表盘，再验证配置和重载。开发阶段不会自动覆盖现有 HA。

## 上游维护

`origin` 指向本项目 fork，`upstream` 指向 genelee26/ha-nio。升级流程为：读取上游变更、在干净工作树中合并、运行契约测试、检查实体与配置迁移，再进行部署；不要用强制重置覆盖本地开发。

参考 submodule 只按固定提交升级，升级前对比所移植的算法与字段语义，升级后重跑同一组脱敏测试。HACS 发布包与核心 wheel 都不需要携带完整移动端工程。

## 许可与致谢

本项目沿用 MIT 许可；来源与保留的版权说明见 [LICENSE](LICENSE) 和 [第三方声明](THIRD_PARTY_NOTICES.md)。车辆宣传图及品牌标识的版权属于蔚来，软件的 MIT 许可不自动授予这些素材的额外权利。

本项目与蔚来公司无隶属关系，仅用于本人车辆的授权接入。
