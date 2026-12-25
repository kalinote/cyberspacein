# CSI Telegram 采集、消息存储与检索开发方案

**状态**　Telegram 采集器、专用行动节点、消息入库、统一关键词检索和 PC / 移动端详情已上线。已完成公开频道小批量验收。**后续 Telegram 开发暂停**，附件暂存、下载、归档和预览等待统一文件管理方案确定。

**目标**　让操作员通过独立的 Telegram 行动节点，使用已登录的普通用户账号回补获准群组和频道的可见历史、持续同步新消息、按权限更新可见成员及用户资料。检索人员可以先找群或频道，也可以直接找到一条消息，从命中位置进入同一会话，沿时间线阅读或沿回复链追溯。

**架构决策**　每条 Telegram 采集账号独立保存 API ID、API Hash 和用户会话。Telegram 专用行动绑定一个采集账号。采集器通过 `ctx.get_credentials()["account"]` 取得这三项，在执行器进程内使用 Telethon 直接访问 Telegram，通过 `ctx.report_account_status()` 反馈账号状态。CSI 后端管理凭据、任务、进度、数据权限和告警，不连接 Telegram。沿用[通用账号与凭据管理](collection-account-development-plan.md)，不新增账号服务。

**采集侧发布**　组件运行镜像和 SDK wheel 为 `2.19.0-7`，Telegram 采集器为 `1.0.0`，最终实体存储为 `1.0.10`。审核与执行使用相同镜像，只有 Telegram 子进程加载 [Telethon 及代理依赖](../csi-component-runtime/telegram-requirements.txt)。实际入口见[站点实现](../csi-collectors/telegram/collector.py)、[专用节点](../csi-back/app/service/action/telegram.py)、[节点表单](../csi-front/src/components/action/nodes/TelegramFields.vue)、[批次与回执](../csi-back/app/service/action/messaging.py)和[消息入库](../base_components/data_verify_storage/message_store.py)。

设计依据为 Trilium [内容存储字段设计(v1)](http://192.168.31.51:8099/#root/tGzlE0g7SOw8/dUmxvZoVX47e)、[即时通信消息(message)](http://192.168.31.51:8099/#root/tGzlE0g7SOw8/dUmxvZoVX47e/8NgmkGik5177) 和 [用户(user)](http://192.168.31.51:8099/#root/tGzlE0g7SOw8/dUmxvZoVX47e/BzSLdVk9saKn)。字段定义以这三篇笔记为准。第 2 节记录开发前基线，第 3–5、8–10 节同时包含未交付的目标与验收要求。当前上线范围和限制以第 1.3、1.4、6、7 节为准。

**阅读路径**　准备测试账号先看第 1.3 节。账号与采集接口看第 4、5 节。消息与用户结构看第 3 节，检索及双端交互看第 6、7 节。权限、验收和发布看第 8–10 节。

**待补的跨会话综合验收场景**　用离线样例模拟分页回补两个测试会话，它们各有一条编号为 106 的消息。搜索群名只得到一张群资料卡。进入群内搜索文件名，点击结果后定位到该群的 106，点击引用回到 104，查看按时间紧邻的 103 和实际被回复的 102，再返回原检索位置。整个流程不依赖真实 Telegram 凭据。

## 1. 交付范围与前置条件

| 需求 | 完整方案目标 | 预期验收结果 |
|---|---|---|
| 新增内容类型 | 新增 `message`，用 `record_type=conversation / message` 区分会话资料和实际消息 | 同群 1 条资料加 6 条消息，检索会话得到 1 项，消息流只有 6 条 |
| 普通用户会话 | 手动导入已授权的 Telethon 会话，复用现有平台和账号管理 | 采集器冷启动能核实用户，失效时反馈并停止，不在 CSI 收集验证码或两步验证密码 |
| SDK 边界 | 所有基础组件经 SDK 与 CSI 交换数据。只有获得使用凭据授权的采集任务读取平台及账号原始字段 | 外部请求来自采集器，凭据不进入蓝图、队列、媒体组件、搜索文档或日志 |
| 平台和采集器 | 一个 Telegram 平台，通过 Telethon 用户客户端采集普通群、超级群、广播频道、历史与新增消息、可见用户和获准媒体 | 能单独回补历史、刷新名单和指定用户。同一个用户跨群复用，角色按群保存。名单受限时消息仍能同步 |
| 独立行动节点 | 蓝图库中单列“Telegram 采集”，独立表单、目标、运行统计和审核样例，账号使用授权沿用账号管理，复用 CSI 执行与发布体系 | 通用采集节点无法选中或注入 Telegram。站点可离线审核，专用节点通过正式行动运行。定时、暂停、恢复、停止和重试按场景验收 |
| 搜索和详情 | 统一搜索新增“群组与频道”“消息”入口，支持会话内搜索和发送者过滤 | 会话命中打开最近消息，消息命中打开前后文并高亮原条目，返回保留原检索位置 |
| 其他兼容 | 覆盖权限、安全模式、平台统计、重点目标、标注、时间线、证据引用、行动调试及发布工具 | 每个入口明确支持、限制或关闭，旧三类数据和旧蓝图继续可用 |

### 1.1 接入决策与能力边界

**接入方式**　采用普通用户身份，首选经兼容性验证并锁定版本的 Telethon 1.x，通过 MTProto 读取历史和可见成员。首期不使用 Bot API、Webhook、Desktop 数据目录导入或 CSI 交互登录。一个账号可分批服务多个测试会话，业务目标与站点凭据授权分开。

| 业务目标 | 首选方法 | 实际可交付结果 |
|---|---|---|
| 历史与新消息 | Telethon `iter_messages` 或受控调用 [messages.getHistory](https://core.telegram.org/method/messages.getHistory) | 该方法要求用户身份。读取当前账号获准查看的历史，支持日期范围、向前翻页、断点续跑。入群前历史隐藏、已删除、已过期和不可访问的内容均可能缺失 |
| 普通群资料与成员 | [messages.getFullChat](https://core.telegram.org/method/messages.getFullChat) | 解析群信息及返回的参与者集合，明确区分完整列表与受限构造。即便拿到完整名单也只对应观察时点 |
| 超级群、频道与订阅者 | [channels.getFullChannel](https://core.telegram.org/method/channels.getFullChannel)、[channelFull](https://core.telegram.org/constructor/channelFull)、[channels.getParticipants](https://core.telegram.org/method/channels.getParticipants) | 依据账号能力、成员隐藏设置和实际返回分页。可读频道历史时仍可能看不到订阅者。单独报告平台人数、可见成员数、时间段内发言人数 |
| 用户资料 | 读取消息和名单所带的 User，指定账号按需用 [users.getFullUser](https://core.telegram.org/method/users.getFullUser) | 只更新能在授权上下文解析且允许保存的字段。历史发送者、当前成员、频道署名分开处理，不从发言记录推断完整名单 |
| 媒体 | 通过同一登录会话按需读取获准附件 | 先存元数据，独立配置下载预算。受保护或过期内容按来源约束跳过或清理 |

**首版范围**　只读已获准的群组和频道。禁用自动加入、申请入群、导入通讯录、私聊和秘密聊天、发信、标记已读及管理群组。关联讨论群和迁移后的超级群分别配置。公开用户名只用于解析目标，解析结果须与确认过的会话 ID 相符。

### 1.2 真实接入的前置条件

1. 由账号持有人或获授权的管理人员准备专用普通账号，按[官方申请流程](https://core.telegram.org/api/obtaining_api_id)登记自有应用。明确可访问的具体会话、用途、时间范围、成员及附件权限、可读人员、保留期与删除渠道。先用受控测试群验证历史下界和名单可见性。
2. [Telegram API 条款](https://core.telegram.org/api/terms)和[内容许可条款](https://telegram.org/tos/content-licensing)对用途、数据处理和 AI 使用设限。登录成功、群内可见或管理员同意本身不能证明允许集中归档、建索引和向其他人员展示。真实接入前逐项确认适用许可、必要性和数据主体授权，不能满足时关闭相应功能，仅用合成样例。默认阻断 Telegram 数据进入模型、向量化、自动翻译、AI 报告及训练样本，含重跑与补算。
3. 核实执行环境出口、依赖、限流预算和凭据传输。当前站点及 API 使用内网 HTTP，`ACCOUNT_SESSION_KEYS` 负责存储加密。真实会话仅通过受保护的管理通道录入，检查 SDK 到 API 的实际网络边界。成员采集和媒体归档默认关闭，分别确认用途、来源权限及可见范围后开启。

### 1.3 真实账号准备和验收

已在正式环境通过一次普通用户身份核验和一次手动限量回补。真实测试仅使用公开官方频道 `@telegram`，未采集成员或下载附件。其他目标的可见范围需逐一核对。

| 资源 | 当前状态 | 下一步 |
|---|---|---|
| [Telegram 平台](http://192.168.31.51/details/platform/bf2e7cd5242f4e5cba3130cb6b325563) | 已有一条档案，类型 `message`，爬虫名称 `telegram`，另有历史应用凭据 | 保留平台关联。Telegram 采集器只采用账号内的完整凭据，不从平台组拼接或补缺 |
| [采集账号](http://192.168.31.51/action/resource-config) | 「Telegram 测试账号」已启用，`api_id`、`api_hash`、`session` 已整体保存至账号专属凭据，SDK 反馈成功 | 使用现有账号管理维护持有人与执行人的站点使用权。轮换时保持账号身份一致 |
| 通用能力 | 后端已加载密钥，支持手动凭据、目标授权、SDK 反馈及账号告警 | 无需重新初始化密钥、创建登录适配器或新增认证枚举 |
| Telegram 运行条件 | 已注册内置节点 `telegram.collect`，采集与存储制品已通过离线试跑和正式发布，18 个生产制品通过部署检查与后端审计 | 现有验收蓝图为手动运行，未配置定时任务 |

**账号使用授权**　由 CSI 账号管理统一负责。执行人沿用现有权限 `operation:action:account-use:execute` 和「目标授权」中的 `telegram / use_credentials`。已有授权直接复用，专用节点、采集器和身份核验流程都不新增授权记录、审批或确认步骤。录入凭据无需先授予执行人使用权。

**凭据来源**　每个账号独立保存完整三项。SDK 通用接口仍返回两组字段并校验有效组的版本，Telegram 采集器只读取账号组。历史平台组的版本变化仍可能使旧行动的冻结版本失效，保留原配置，不自动删除。

**准备与联调**

1. 准备专用普通用户账号、只含合成消息的测试群和测试频道。通过已有客户端确认预期账号和可见范围，分别准备成员可见和受限场景。
2. 新增或轮换账号凭据时，在「账号专属凭据 → 编辑字段」中填写「API ID + Hash」和「Session」，一次保存三项。会话采用已登录的 Telethon [StringSession](https://docs.telethon.dev/en/stable/concepts/sessions.html) 字符串，不接受 SQLite 文件、路径或 Desktop 目录。本期仅支持手动录入，不随 CSI 提供会话生成工具。后续如需集成登录，统一放在账号管理中。
3. 绑定已启用的账号，选择「核验身份」。核验模式不连下游，填写公开用户名后可在运行中心的采集执行详情查看带负号的会话 ID。切换到业务模式后填写 ID，公开会话建议同时保留用户名，连接一个独立的「最终实体存储」，按正式行动运行。核验不会新增授权或改变授权范围。
4. 撤销现有账号使用授权可阻断后续取值。已取得会话的任务需停止并断开客户端。需要使会话失效时，由持有人在 Telegram 设备管理中终止对应会话。

**本次验收与操作边界**

- 手动蓝图「Telegram 官方频道 · 采集入库测试」的首次历史回补限制为 5 条、60 秒。写入 ES 的 `message` 别名指向 `message_v1`，其中 1 条会话资料和 5 条消息分别以 `record_type=conversation` 和 `record_type=message` 存储。消息序号为 456–460，包含图片、视频和链接，发送者均为频道。没有生成个人资料和群成员关系。
- MongoDB 的 `message_accounts` 保存核验身份及运行租约，`message_sources` 绑定会话来源，`message_sync` 保存分范围进度、待确认页及回执。本次 6 份回执齐全，租约已释放。再次运行同一范围会从 456 之前继续读取。若只想获取新消息，另建「增量追新」节点，选择「延续历史基线」。该基线来自勾选「回补全部可见历史」后成功入库的首批上界，指定时间窗的历史任务不提供此基线。
- 「可见成员」和「刷新资料」使用独立模式。用户写入 `external_users`，成员关系写入 `conversation_members`。仅保存显式可见的关系。指定用户刷新只匹配可见名单，超级群和频道只核对本轮成员预算内的名单。无公开用户名时仅在最近 100 个可见对话内按带符号 ID 解析。登录成功不能保证名单完整。
- 历史分页、增量追新、回复、用户、名单范围和回执重放有离线测试。真实群成员、受限会话及增量追新仍需另行验收。当前仅保存附件元数据、直接回复及来源提供的话题线索。跨页回复根回填、定期复查旧消息、成员跨轮完整度统计和二进制归档仍待实现。查询及展示进展见下节。

### 1.4 检索与双端详情发布记录（2026-12-20）

| 范围 | 发布与验收结果 |
|---|---|
| 已部署 | 仅更新 CSI API 和前端。沿用原有索引、SDK、采集器与组件运行环境。保留前端和 API 回退版本。18 个生产制品核验通过，行动退出审计无阻断，服务就绪 |
| 正式数据 | 复用第 1.3 节的公开频道测试数据。检索得到 1 个频道、5 条消息，其中图片 2 条、视频 2 条、链接 1 条。定位第 458 条，限制 3 条时返回 457–459，继续向前读到 456，向后读到 460。未发起新采集、下载附件或拉取成员 |
| 浏览器 | 桌面 1440×960 和手机视口 375×812、390×844 验证了检索、跳转、定位和主要交互。覆盖标注弹窗、会话内搜索、分析、媒体跳转、未扫描名单及回复面板。频道样本不含真实多人回复链 |
| 本地测试 | 检索、权限、证据、标注等后端专项及回归共 68 项通过，前端共 336 项通过，生产构建通过。见[消息服务与隔离库测试](../csi-back/tests/service/test_message_detail.py)和[检索页面测试](../csi-front/tests/search-post.test.mjs)。同秒排序、循环回复、跨群引用、成员关系和标注增删改查使用合成数据或隔离库 |
| 暂停点 | 未开展真实多人群、受限名单、增量追新验收及大规模性能验证。附件仅有元数据。后续先明确统一文件标识、来源引用、访问权限和失败恢复，再决定 Telegram 附件如何接入。保留现有来源绑定、游标和回执，暂停不要求停止线上服务 |

可复核[统一检索](http://192.168.31.51/search)、[频道详情](http://192.168.31.51/details/message/telegram/-1001005640892)和[第 458 条消息](http://192.168.31.51/details/message/telegram/-1001005640892?anchor=0313051d7b3e2549b10c9266832d8a5f)。测试消息尚无明确的 NSFW 判定，开启安全模式后可能不可见。

## 2. 开发前基线与改造切入点（`924c811`）

| 位置 | 开发前状态 | 对实施的影响 |
|---|---|---|
| [采集协议](../base_components_sdk/csi_base_component_sdk/collector/__init__.py)、[运行入口](../base_components_sdk/csi_base_component_sdk/collector/main.py) | 清单版本 1.0–1.3，单一输出 article、forum 或 post。校验要求 URL、raw_content 等非空，贴文还要求正文。通用运行器向全部 Reference 输出队列发送同一条数据 | 新协议单独校验消息、账号和关系，不能靠多接几条线分流，也不能套用 post 校验 |
| [编译器](../csi-back/app/service/action/compiler.py)、[目录](../csi-back/app/service/component/catalog.py)、[组件执行器](../csi-back/app/service/node_executors/component.py) | 编译时将 collector_ 前缀制品汇入冻结目录，输入绑定完毕才按 platforms 选择。组件派发复用 COLLECTOR_COMPONENT_ID | 必须同时隔离目录、编译、运行和重放。仅在 UI 隐藏站点仍会被模板带入 |
| [制品校验](../csi-component-runtime/component_runtime/artifacts.py)、[本机执行](../csi-component-runtime/component_runtime/runtime.py) | Python 采集器包只接收 manifest.json 和 collector.py，入口为同步 collect(ctx)。执行服务校验站点快照和固定采集组件 ID | 保留双文件站点包，通用能力放 SDK。专用节点可复用执行驱动，无需独立调度系统 |
| [账号接口](../csi-back/app/api/v1/endpoints/action/accounts.py)、[凭据读取](../csi-back/app/service/action/account/credentials.py) | `collector_credentials` 按账号的 `platform_id` 和平台 `spider_name` 取两组手动字段。一组有效即可返回，另一组可能为空 | 只校验账号组三项是否齐全。管理页只显示字段名、版本与状态 |
| [授权](../csi-back/app/service/action/account/service.py)、[运行校验](../csi-back/app/service/action/account/runtime.py) | 直接采集以站点为目标，提供 `use_credentials` 和 `report_status`。注册交互认证适配器或存在托管身份会改变这条路径 | 沿用普通采集账号，避免把 Telegram 注册进 `providers`。会话、用户和采集范围由专用节点表达 |
| [账号告警](../csi-back/app/service/action/account/alerts.py)、[更新与待投递记录](../csi-back/app/service/action/account/repository.py) | 已有 `action.account` 规则、实时观测、投递补偿和周期扫描 | Telethon 提供标准事实。沿用现有状态更新和告警恢复流程，避免二次计数 |
| [采集上下文](../base_components_sdk/csi_base_component_sdk/collector/context.py)、[SDK 客户端](../base_components_sdk/csi_base_component_sdk/backend_client.py)、[运行接口](../csi-back/app/api/v1/endpoints/action/sdk.py) | 现有 `has_credentials`、`get_credentials()`、`report_account_status()`，离线时无凭据或反馈能力。`params` 当前仅为 Twitter 组装 | 扩展 Telegram 的结构化节点参数、样例及输出校验。断点、业务回执和用户关系写入属于新增能力 |
| [执行镜像](../csi-component-runtime/Dockerfile)、[运行依赖](../csi-component-runtime/requirements.txt)、[环境锁](../csi-component-runtime/component_runtime/artifacts.py) | 共享 Python 环境未声明 Telethon，锁包含全部已安装包版本。SDK 固定 HTTP 代理仅覆盖现有请求助手 | 在组件运行环境验证 Telethon、代理和旧制品兼容性。后端镜像不安装 Telegram 客户端 |
| [校验入库](../base_components/data_verify_storage/main.py)、[字段过滤](../base_components/data_verify_storage/validator/__init__.py)、[ES 写入](../base_components/data_verify_storage/es_client.py) | 只识别三类，未知类型拒绝且不重排，未声明字段被过滤。按 uuid 整文档 bulk 写入 | 消息新增独立白名单、显式映射、局部合并和版本保护。新消费者必须先于生产者发布 |
| [搜索](../csi-back/app/service/search.py)、[类型常量](../csi-back/app/schemas/constants.py)、[平台](../csi-back/app/api/v1/endpoints/platform.py) | ALL_INDEX 和 EntityType 覆盖三类，作者按 author_name，过滤依赖部分 .keyword 子字段。平台由名称和 URL 生成 ID 并分别查重 | 分开维护内容类型注册和各能力可读索引。消息使用 sender 字段，平台只建一条 |
| [前端搜索](../csi-front/src/views/Search.vue)、[路由](../csi-front/src/router/index.js)、[权限](../csi-back/app/core/route_permissions.yml) | 搜索类型选项、详情链接和权限存在三类白名单。详情按单个内容 UUID 进入 | 增加会话路由与可选消息锚点，统一各处链接生成，后端按会话授权过滤 |

发布参考[行动运行方案](action-runtime-refactor.md)和[权限方案](permission-system-refactor.md)。开发前 SDK 包为 `2.19.0`，镜像和 wheel 构建为 `2.19.0-6`。部署时使用[当前运行版本](../csi-component-runtime/.env.example)。核对 [sdk.sha256](../csi-component-runtime/sdk.sha256) 和功能探测。参考 [X 采集器](../csi-collectors/twitter/collector.py) 的凭据读取与反馈方式，Telegram 不复用其 Cookie、HTTP 或搜索协议。

## 3. 数据流与职责

```mermaid
flowchart LR
  U[平台与账号管理] --> B[CSI 后端]
  A[Telegram 采集节点] --> C[执行器内的采集器与 Telethon]
  C <-->|MTProto| T[Telegram]
  C <-->|凭据、状态、批次进度| S[基础组件 SDK]
  S <--> B
  B --> Z[账号状态与告警]
  C -->|经 SDK 输出 Reference| V[校验与分流入库]
  C -.->|规划中的附件暂存| F[私有对象存储]
  F -.-> M[媒体处理组件]
  M -.->|规划中的归档结果| V
  V --> E[(ES message)]
  V -->|用户、成员与入库回执| S
  B --> D[(MongoDB 用户、成员与进度)]
  E --> Q[权限过滤的检索与详情]
  D --> Q
  Q --> P[PC 与移动消息流]
```

实线为当前链路。凭据与状态反馈、消息封装、进度、成员写入、检索与详情均已接入。虚线为尚未实现的附件归档路径，待统一文件方案确定后复核。只有采集器连接 Telegram。媒体处理和校验组件沿用各自的运行身份，不取得账号凭据。

### 3.1 业务记录

| 数据 | 存储与唯一键 | 规则 |
|---|---|---|
| 会话资料 | ES 逻辑索引 `message`，`source_id=telegram:conversation:{conversation_id}` | `entity_type=message`、`record_type=conversation`。每个会话至多一条当前资料，不创建 conversation 实体或虚拟消息 |
| 聊天消息 | 同一索引，`source_id=telegram:{conversation_id}:{message_id}` | `record_type=message`。无正文、无公开链接、只有文件、表情或系统事件均可入库，实际消息必须有可靠 ID |
| 外部用户 | MongoDB `external_users`，唯一键 `(platform,user_id)` | `entity_type=user`，与登录账号 auth_users、采集授权账号隔离。source_id 为 telegram:user:{user_id}，uuid 沿用用户笔记 |
| 当前成员 | MongoDB `conversation_members`，唯一键 `(platform,conversation_id,user_id)` | 辅助集合，不注册新实体。与用户、会话资料允许乱序到达，不复制头像、简介和全量 ID 数组 |

- 平台展示名统一 Telegram，固定代码 telegram。两类 ES 文档均以 UTF-8 的 `md5("message:" + source_id)` 生成 uuid，作为 ES _id。外部用户按 `md5("user:" + platform_key + ":" + user_id)`。MD5 仅用于匹配已有标识规则。Telegram 原生数值 ID 对外使用十进制字符串。会话以 [Telethon 标记 ID](https://docs.telethon.dev/en/stable/concepts/chats-vs-channels.html) 为准，先识别 PeerChat 或 PeerChannel，再用 `utils.get_peer_id` 转换一次。数值 456 对应普通群 `-456`，超级群或广播频道 `-1000000000456`。后两者按 megagroup、broadcast 等标志区分。用户 ID 保留正值。前端不拼接、不转浮点数。
- **普通群固定一个采集账号。** [消息编号作用域](https://docs.telethon.dev/en/v2/concepts/messages.html#message-identifiers)在普通群随账号变化，在超级群和频道由会话共享。普通群首次绑定时记录持有账号的稳定 Telegram 用户 ID，校验通过才沿用现有 source_id。换账号时禁止自动续写或复用游标，需单独规划隔离迁移。超级群和频道首版也只设一个活动来源，切换时重新验权并重建同步进度，业务键保持稳定。普通群升级后保留旧标识，按迁移事件建立受控跳转。
- 有可靠会话资料时用同一主键更新。当前详情依赖可见的会话资料，只有消息时的快照降级与资料补建仍待实现。会话列表按会话去重，统计、最近发言和回复均限定实际消息。
- 会话复用 conversation_name、conversation_type、url、clean_content、publish_at、media_resources、media_summary。创建时间未知留空，头像用 role=avatar。专属字段为 conversation_username、announcement、pinned_message_ids、member_count、visibility、verified、linked_conversation_id、parent_conversation_id、has_topics、status。置顶列表存完整消息 source_id，部分更新不能清空旧列表。公告与置顶分别展示。
- 以 [Message](https://core.telegram.org/constructor/message) 的 `peer_id` 确定所在会话，`from_id` 区分个人、机器人、群或频道。按可见证据填 sender_type、sender_id、sender_name、sender_username。频道帖缺 from_id 时仅在频道发布身份明确时使用频道。`post_author` 只填 sender_signature，`via_bot_id` 记录代发机器人，`fwd_from` 记录转发来源。匿名管理员、署名和未解析用户名不生成个人档案。
- `id` 映射 message_id 和数值 sequence，`date` 保存为 UTC 发布时间，`edit_date` 用于版本判断。[回复头](https://core.telegram.org/constructor/messageReplyHeader) 的 reply_to_msg_id 配合 reply_to_peer_id 或当前会话构成 reply_to.source_id，reply_to_top_id 是话题或讨论线索。reply_to.source_id 只指向直接回复对象。thread_id、reply_root_id、quote、forward_origin 互相独立。仅确认无父时根为自身，缺父、循环、越权或未知时不猜测。目前按直接引用回溯，后续再按目标 source_id 做有界反向补算。跨会话引用不得改变本条归属和排序。
- 文本、说明、链接、提及、行内自定义表情转成有序 content_blocks，按 [UTF-16 偏移](https://core.telegram.org/api/entities) 解析。图片、视频、音乐、语音、视频留言、文件、动画、贴纸保留类型和 media_id。按 DocumentAttribute 区分同属文档的语音、视频和贴纸。grouped_id 映射为 media_group_id，后续可按会话与 media_group_id 聚合展示相册，每条消息仍可定位。投票、联系人、位置、服务及未知类型提供安全摘要。reactions 使用对象数组，未知量保留空值。

### 3.2 映射、更新与资料合并

1. 建立 `message_v1` 和读写别名 `message`。发布前检查同名物理索引冲突，禁止依赖自动建索引。按角色校验必填、互斥字段和嵌套对象。显式定义 keyword 标识及枚举、long 顺序与计数、boolean 状态、date 时间、text 正文，名称和文件名带 keyword 子字段。原始内容不索引，未知平台扩展不动态展开。content_blocks 主要用于展示，按需仅存源数据。media_resources 等需同一数组项多条件查询时用 nested 并测代价。跨旧索引查询逐字段验证 `field_caps`，避免对纯 keyword 强加 .keyword。
2. 消息按内容、互动、媒体、人工字段分区合并。以实际编辑或发布时间防止旧正文覆盖，首选平台事件版本，时点相同且内容冲突时记录冲突，不能比较时不覆盖。使用 ES 条件更新和冲突重读，禁用整文覆盖。content_hash 基于有序正文块和稳定附件标识的规范化 SHA-256，排除下载地址、统计、昵称和采集时间。当前未启用 message_history，后续仅在实质变更且获准时按 uuid 和版本幂等追加。编辑后旧文件归档回调需核对 media_id 与内容版本。重点标记和人工评分不由爬虫重置。
3. 外部用户按原表 30 项定义做字段白名单，先合并再算 profile_hash。稀疏快照缺字段不清空，可靠的明确删除才清空。first_seen_at 取最早观察，last_seen_at 取最近观察，last_active_at 仅取有证据的实际行为时间。默认不采联系方式、生日、性别、在线状态和凭据。用户跨群共用稳定标识，展示受限资料须保留来源授权依据，无依据只展示当前会话可见快照。
4. 成员记录保留 role、status、joined_at、left_at、first_seen_at、last_seen_at、crawled_at。以有时间依据的成员事件或快照更新，内部同步状态保存最近有效事件时间和去重键。重新加入清除离开时间，重设角色和加入时间。有限名单缺席不代表退群。群主、管理员和已知成员从 active 关系分页查询。可建 `(platform,conversation_id,status,user_id)` 索引。历史发言不证明当前在群。
5. 消息缺号、访问失败、账号退群均不能推断逐条删除。明确删除及用户删除请求覆盖源文、预览、媒体、缓存、历史、重放数据和派生记录，按策略保留最小防重放标记，防止旧事件复活。成员和用户数据按剩余合法来源分别处理。无通用删除通知时提供人工撤回和到期清理，详情不宣称实时镜像。

## 4. Telegram 平台、采集器与专用行动节点

**职责划分**　平台、账号、授权和反馈沿用现有实现。Telegram 差异集中在采集器、专用节点和消息数据处理。CSI 只处理本系统的状态及数据，目标解析、历史分页、身份核实、名单和附件均由采集器执行。

### 4.1 注册与发布

- 平台初始化复用 PlatformModel 和平台创建校验，名称 Telegram，URL `https://telegram.org/`，类型 message，spider_name 为 telegram，分类沿用现有字典。按名称和规范化 URL 预检，已有同一平台则复用，冲突列清单后处理。沿用 [generate_id](../csi-back/app/utils/id_lib.py) 和原平台 ID，不手写另一种哈希。sections 不枚举群组。更新平台管理的筛选、创建、编辑和移动端选项。
- 沿用现有注册方式。站点清单 `id=telegram`，制品 `collector_telegram`，与平台 `spider_name=telegram` 精确匹配。平台模型目前没有对该字段设唯一约束，发布前检查有效平台匹配数为 1，缺失或重名时指出冲突。不同环境不硬编码平台数据库 ID，也无需新建注册表。
- 使用 [feedback_site](../csi-back/app/service/action/account/service.py) 的直接采集路径。`providers` 注册、托管 `identity_id` 或托管会话密文会使该路径不可用。三项凭据均放在账号组，业务侧核实的 Telegram 用户 ID 独立保存在同步状态中。停用采集器时关闭新派发并停止在途任务，不自动清空平台凭据。
- 新增 `csi-collectors/telegram/manifest.json`、`collector.py` 和包外合成样例 `csi-collectors/samples/telegram.json`。沿用上传、源码比对、静态校验、离线试跑、版本发布流程。审核运行时不取真实凭据、不连接外网，按相同的转换逻辑处理合成响应。
- 采用清单协议 `1.4`，首个使用者为 Python 消息站点，主输出 `{"type":"message","schema_version":"1.0"}`，关联记录走第 5.2 节封装。保留 `capabilities=["default"]`，令 `crawler_type="default"`，用独立的 `telegram_mode` 选择业务模式。现有清单仅支持 default 和 keyword，直接把 history 等设为能力会被拒绝。显式约定新协议对 `domains` 的校验，MTProto 数据中心连接不能靠网页域名列表约束。原 1.0–1.3 契约不变。
- 在 [组件运行环境](../csi-component-runtime/requirements.txt) 验证 Telethon 1.x、Python 3.13 和所需代理依赖。新增依赖前按项目规则确认，锁定实际验证版本。审核和执行使用同一镜像。先在隔离环境比较新旧环境锁，按第 10 节验证既有制品，不直接替换生产镜像。
- [采集入口](../base_components_sdk/csi_base_component_sdk/collector/main.py) 在站点线程调用同步 `collect(ctx)`。保留入口，每批在该线程内用同一个事件循环执行连接、核验、读取和断开。可按有界页将异步结果交给同步生成器，不逐请求创建事件循环。仅在联网分支初始化客户端。显式设连接与调用超时、限制重连和自动睡眠，轮询首版关闭主动更新接收。取消、失败及生成器关闭时在 `finally` 断开。
- MTProto 不经过 `ctx.get/post_json`。在执行器中按现有出口要求显式配置 [Telethon 代理](https://docs.telethon.dev/en/stable/basic/signing-in.html)，验证目标数据中心、媒体数据中心、超时和断网行为。HTTP 网页可达不足以证明 MTProto 可用。连接测试失败时报告具体原因，不自动改走直连。

### 4.2 节点落地

**独立节点，复用执行器。** 已由 [sync_telegram_node](../csi-back/app/service/action/telegram.py) 注册内置节点 `telegram.collect`，类型 `crawler`，执行驱动 `component.run`。使用独立参数和端口，沿用内部 COLLECTOR_COMPONENT_ID 和 ComponentRun。专用节点身份从节点定义及冻结计划读取。调度与重试仍由 CSI 管理。账号模块只响应授权操作，不自行创建行动。

| 改造位置 | 动作 |
|---|---|
| [节点定义](../csi-back/app/models/action/node.py)、[资源接口](../csi-back/app/api/v1/endpoints/action/resource.py)、[编译器](../csi-back/app/service/action/compiler.py) | 提供幂等注册与版本迁移脚本，保留历史 definition_id。专用节点只冻结 telegram 一项及版本、摘要、依赖环境和能力。通用节点从目录、平台选择器和模板校验排除该项。资源接口按节点身份单列展示和统计，避免前缀归并 |
| [站点选择](../csi-back/app/service/component/catalog.py)、[派发](../csi-back/app/service/node_executors/component.py)、[本地领取](../csi-back/app/api/v1/endpoints/action/local.py) | 绑定输入后重新核验资源、允许的目标和固定站点。专用分支不接收任意 platforms、headers、cookies 或 URL。运行、重试、克隆和恢复都校验冻结身份，已撤销的授权始终阻断 |
| [SDK 初始化](../csi-back/app/api/v1/endpoints/action/sdk.py)、[运行服务](../csi-component-runtime/component_runtime/runtime.py)、[审核](../csi-component-runtime/component_runtime/review.py) | 保留现有组件 ID、单站点发布快照、账号授权、心跳、取消、Reference 关流和制品核验。扩展消息样例和输出校验，逐项核对专用节点、派发、重试及恢复传参 |
| PC 和移动蓝图 | 接入 [GenericNode](../csi-front/src/components/action/nodes/GenericNode.vue)、[移动字段表单](../csi-front/src/components/action/mobile/MobileBlueprintNodeFields.vue) 和资源管理页。PC 分组配置并预览目标，移动端分步选择来源、会话、内容和运行预算，提交前显示授权范围与预计输出。运行详情单列 Telegram 统计 |

#### 表单与端口契约

| 输入 | 规则 |
|---|---|
| 固定运行参数 | 服务端写入 `platforms=["telegram"]`、`crawler_type="default"`。配置、冻结快照和最终输入必须一致。离线审核沿用审核运行标志，不允许业务参数伪造离线状态 |
| account_id | 通过现有账号选择器取一个可用账号。冻结账号引用及授权、凭据版本，不在蓝图中保存字段值，不自动换号 |
| account_target / account_operation | 固定为 `telegram` / `use_credentials`。过滤掉仅有 `report_status` 的选项，离线样例不绑定真人账号 |
| telegram_mode | `verify` 只核实当前普通用户，`history` 回补，`incremental` 追新，`members` 刷新可见名单，`refresh` 更新会话或指定已知用户。一轮一种模式 |
| conversation_id | 除 verify 外，要求一个已确认的带符号十进制字符串。通过专用参数传入，目标按会话拆分。必要时附已知公开用户名作解析提示。不得覆盖账号目标或使用邀请链接自动入群 |
| 时间与起点 | history 必填起止时间或显式选择全部获准可见历史，采用 UTC 左闭右开区间。incremental 选择衔接已建基线或明确从现在开始。缺少基线时禁止静默跳过历史 |
| 范围 | 默认附带最小会话和可见发送者信息。`members` 通过 `member_filter=all / admins` 选择可见名单或管理员。`refresh` 最多指定 50 个 `user_ids`，未指定时刷新会话。附件只采集元数据 |
| 预算与恢复 | `max_messages` 为 1–500，默认 500。`max_members` 为 1–200，默认 200。`max_runtime_seconds` 为 10–300 秒，默认 60 秒。进度由系统保存，不接受手填游标。目前没有附件下载预算或重试次数表单 |
| 输出 | 只允许正式行动，禁止上游输入和蓝图调试。`verify` 不连接下游，其他模式必须且只能直连一个独立的最终实体存储节点。不能在中间串接现有媒体处理器、任意导出或模型节点。站点审核使用独立离线样例 |

### 4.3 账号绑定与 SDK 契约

**已实现的接口**　以下路径相对 `/api/v1`。管理端操作使用现有用户权限，站点代码只使用公开的 SDK 方法。

| 使用位置 | 已有契约 | Telegram 接法 |
|---|---|---|
| 平台与账号详情 | `GET /platform/{platform_id}/credentials`、`GET /action/accounts/{account_id}/credentials`，同路径 PATCH 管理 | 页面按组展示字段名、版本、状态，不回显字段值。模板见[凭据字段](../csi-front/src/utils/credentialSet.js) |
| 账号授权与选择 | `GET /action/accounts/available?site=telegram`，既有目标授权表单 | 使用执行人的 `{target:"telegram", operation:"use_credentials"}` 授权。列表可选只说明通过 CSI 校验 |
| 采集器读取 | `ctx.has_credentials`、`ctx.get_credentials()` → `POST /action/sdk/{component_run_id}/account/credentials` | SDK 自动发送 site 与 attempt。后端核对当前运行、制品、绑定账号、所属平台、执行人和版本。返回 `application` 与 `account` 两个独立字典 |
| 采集器反馈 | `ctx.report_account_status(status, retry_after=...)` → `POST /action/sdk/{component_run_id}/account/report` | 复用 `sdk:account:credentials` 与 `sdk:account:report`，取值授权包含反馈。仅反馈授权不能读取凭据 |

**节点与运行参数示例**　以下展示编译后的业务字段，不是可以直接导入的完整蓝图。前三个账号字段沿用 [AccountBinding](../csi-back/app/schemas/action/accounts.py)。新增参数需同时打通表单、编译和 SDK。

```json
{
  "account_id": "example-account",
  "account_target": "telegram",
  "account_operation": "use_credentials",
  "platforms": ["telegram"],
  "crawler_type": "default",
  "telegram_mode": "history",
  "conversation_id": "-1001234567890",
  "start_time": 1767225600,
  "end_time": 1767312000,
  "max_messages": 50
}
```

- [行动编译](../csi-back/app/service/action/compiler.py)与 [freeze_accounts](../csi-back/app/service/action/account/runtime.py) 写入 `_account_version` 和 `_credential_versions`。凭据轮换、授权变更或停用后，新读取可能被拒绝。更新后重新发起行动，不能直接用旧快照取得新凭据。
- 现有通用授权只到站点和账号，未限制每个群或 Telegram RPC。会话 ID、采集范围、名单或附件选项属于行动范围。消息查看、成员查看属于入库后的数据权限。不要把群 ID、`members.read` 等写入账号授权。受信采集器拿到有效会话后具备该用户在平台上的实际能力，撤权无法收回已交付的值。
- [SDK 采集运行器](../base_components_sdk/csi_base_component_sdk/collector/main.py)单独校验 Telegram 站点、输入和输出队列。[CollectorContext](../base_components_sdk/csi_base_component_sdk/collector/context.py) 按 `TELEGRAM_FIELDS` 白名单生成 `params`，不接受上游覆盖绑定账号、站点和受控参数。

### 4.4 采集器启动与会话复用

1. **离线分支先行。** 读取包外样例并运行转换、校验与计数。线上若 `ctx.has_credentials` 为假则提示检查绑定与使用权限。每批只取一次凭据，不逐页读取，不在日志或异常中拼接返回字典。
2. **校验账号内的完整凭据。** 使用 `account = ctx.get_credentials()["account"]`。将 `account["api_id"]` 从十进制字符串转为正整数，检查 `account["api_hash"]` 和 `account["session"]` 格式。缺任一项时指出缺少的字段并停止，不读取 `application` 组补值，不触发登录。每个账号独立更新整套凭据。
3. **核验身份。** 用 `StringSession` 构造 [TelegramClient](https://docs.telethon.dev/en/stable/modules/client.html)，显式 `connect()`、`is_user_authorized()`、`get_me()`，拒绝机器人。禁止在工作进程中调用交互式 `start()` 或自动登录。第一次 verify 仅向持有人展示脱敏核验结果。由持有人运行首次核验，采集器通过 SDK 将实测用户 ID 和凭据版本记入该账号的同步状态，后续每批比对。重复 verify 不得覆盖已记录的不同身份。身份不同则中止，不推进进度或覆盖用户。
4. **解析目标。** [Telethon 实体解析](https://docs.telethon.dev/en/stable/concepts/entities.html) 可能需要账号特有的访问参数。不能假定从字符串恢复后按裸 ID 即可读取私有频道。按当前账号从可见对话或已知公开用户名解析，复核规范 ID 和类型后读取。限定解析预算，不持久化无关对话列表，不跨账号重用访问参数。找不到时单独报告目标不可解析。
5. **同一账号串行。** 现有 [exchange_batch](../csi-back/app/service/action/messaging.py) 在 `open` 时对 `message_accounts` 原子领取 480 秒租约，覆盖 420 秒的运行超时上限。`close` 按本轮运行身份释放，异常退出保留到期缓冲。身份核验和来源绑定复用现有账号使用权。不要将同一会话复制到多个档案并行使用。
6. **退出与轮换。** 每页检查取消及预算，在业务页暂存时复核授权，停止新读取后关闭连接。正常结束只断开，保留已授权会话。发生会话变更或失效时由持有人替换凭据并重新核验，首版不增加自动回写明文会话的接口。

### 4.5 历史回补、追新与可靠恢复

进度和待确认页存于 MongoDB `message_sync`。范围摘要包括协议、CSI 账号、会话和模式，按模式追加历史时间窗、成员过滤或刷新用户列表，排除行动 ID 和单轮预算。`message_accounts` 记录实测用户身份，`message_sources` 校验会话来源。凭据轮换后重新发起行动，只有核实同一身份、目标和范围才允许接续。下表含可靠恢复的完整目标，当前实际提交时点以第 5.2 节为准。

| 阶段 | 读取和提交规则 |
|---|---|
| 建立起点 | 首次读取获准范围的最新可见消息，持久记录上界 H 并包含该消息。使用“历史并持续追新”蓝图模板时，配置 history 与 incremental 两个同型节点，历史节点在首批持久保存后登记共享基线 H，定时追新节点据此启动，两者可独立推进。空会话确认后用 0 起步。仅允许回补至当前时间的任务建立共享基线。指定过去结束时间的单次回补不改变追新进度 |
| 回补历史 | [iter_messages](https://docs.telethon.dev/en/stable/modules/client.html#telethon.client.messages.MessageMethods.iter_messages) 默认从新到旧。首批含 H，后续 `offset_id=before_id` 排除上一批最小已接收 ID。起止时间再次本地校验，同秒按数值 ID 分页。到达下界或正常耗尽标记“本范围可见历史已读完”，另记最早可见时间和已知限制。空响应异常、超时和权限拒绝不能视作正常耗尽 |
| 增量追新 | 固定已完成边界 L 与本轮最新可见 H₂。用 `min_id=L` 读取大于 L 的记录，首批含 H₂，后续保持上界并倒序翻页。新到的更大 ID 留给下一轮。整段 `(L,H₂]` 处理完才将已完成边界推进到 H₂，预算耗尽仅保存区间和页内进度。拒绝用首批最大 ID 直接越过中间积压 |
| 复查与缺口 | 每轮按独立预算复查最近一段已入库消息，按编辑时间、内容摘要和观察时间合并正文及互动。老消息可指定区间复核。新增 ID 无法发现全部旧编辑和删除，记录覆盖窗口、缺口原因和最后成功时间，缺号不判删 |
| 断点与回执 | 每页先持久保存裁剪载荷、范围、代次、读取边界和分项恢复依据，成功后才条件推进读取游标。以唯一页键、进度版本和重读修复“已存页但未推进”的中断。按页有序推进已入库游标，任一必需分项未完成则保留待处理页。监控分别展示已接收与已入库。重启优先重放未完成项，无需重新请求已持久页 |

**断点示例**　历史起点 106，第一页拿到 106、105、104，持久保存后下页以 104 为排他边界。期间收到 107～112。若增量本轮只能保存 112、111、110，下一轮继续取 `106 < id < 110`。109～107 确认后才将 L 更新为 112。新增的 113 留待下一区间。即便历史还在补 103 及以前的记录，两条进度也互不覆盖。

**实时事件作为后续增强。** 首版使用已有行动计划定时追新。未来如需低延迟，在采集器侧评估长连接和 [Telegram 更新机制](https://core.telegram.org/api/updates)，验证与分页任务的互斥和差量恢复。更新事件进度与业务回执分开，不在后端或调度进程启用 Telegram 客户端。仅能明确归属的删除事件才触发删除。

### 4.6 成员名单与用户资料

- **普通群**读取 full_chat.participants 中明确列出的关系，以 participant.user_id 匹配 users。返回受限构造或仅能看到自身时标明范围。**超级群和频道**先读取 can_view_participants、participants_hidden 等能力信号，按已获准范围使用 [iter_participants](https://docs.telethon.dev/en/stable/modules/client.html#telethon.client.chats.ChatMethods.iter_participants) 或显式 `channels.getParticipants` 分页。隐藏名单、需要管理员权限或没有访问权时保留原因。禁止利用搜索拆分、账号轮换等方式试图补齐不可见名单。
- **分页与变化**　需跨轮恢复时采用显式分页，记录 scan_id、过滤范围、offset、最近成功时间和去重计数。offset 按服务端原始参与者条数推进，不能按去重后的用户数推进。名单变化可能导致位置漂移。短时中断可重叠复读，长时中断或权限变化重新起轮。重复页无进展时停止，禁止无限循环。按 `(scan_id,user_id)` 临时去重，完成或到期清理。管理员子集单列，不能覆盖普通成员扫描结果。
- **证据与合并**　仅明确的参与者对象形成关系，按构造区分群主、管理员、普通成员、受限及已离开，禁言不等于退群。角色或时间未知留空。消息页附带 users 需先按实际发送者和获准成员筛选。优先批量复用已有资料，指定刷新只解析同一会话可验证的用户，遇到最小化 User、注销账号或无可用 Peer 时保留已知信息和缺失原因。禁止遍历号码、猜测 ID 或为每条消息额外请求完整用户。
- **覆盖度**　按会话和名单范围保存 `not_requested / running / partial / restricted / complete / failed`、最近一次观察时间、原因和本轮唯一可见人数。关系行保存内部最近观察轮次，更新以成员关系和观察轮次为准，上一轮汇总与本轮进度分开显示。只有来源明确给出完整名单才用 complete。分页结束、与平台人数碰巧相同都不足以证明完整。失败不冲掉上次成功快照，缺席不改退群状态。按观察轮次区分本轮可见和过去已确认，计数不累加历次名单。

### 4.7 异常与调度

- 收到 [FloodWaitError](https://docs.telethon.dev/en/stable/concepts/errors.html) 时通过 SDK 上报等待秒数，保存最近安全进度、断开并结束本轮。后端按现有机制保留较晚的等待截止时间。调度可跳过冷却节点，已经结束的行动由下轮计划或显式续跑恢复。`ctx.get_credentials()` 遇可重试等待会循环检查取消，执行前应先排查冷却，避免长时间占用执行槽。MTProto 调用的频率、计数和重试由采集器控制，现有 SDK 的 HTTP 统计不覆盖它们。
- 账号异常、目标受限、存储失败分开处理。在页边界或开始下载前通过 `ctx.raise_if_cancelled()` 检查取消，并在 SDK 批次操作中复核任务与授权，暂停时不取新页，取消或撤权时停止新请求并断开。已取得的凭据不能远程收回，必要时终止 Telegram 设备会话。账号停用不等于删除已入库数据，展示与清理由第 8 节的权限和保留策略决定。

### 4.8 平台异常、SDK 反馈与告警恢复

**统一走现有上报接口。** 采集器识别平台事实，由 SDK 生成事件编号和时间，调用 [report_account_status](../csi-back/app/service/action/account/runtime.py)。后端按运行身份和顺序去重，应用[状态更新](../csi-back/app/service/action/account/scheduler.py)，由[账号告警源](../csi-back/app/service/action/account/alerts.py)处理观测和恢复。相同事实只报一次，不能同时生成第二条账号告警。

| 证据 | 上报或本地处理 | 影响及恢复 |
|---|---|---|
| 已授权会话明确过期或被撤销 | `expired` | A01，停止本轮。持有人重新验证并替换会话，符合现有直接反馈恢复条件后执行「核验恢复」，重新发起行动 |
| 明确的账号风控、人机验证或封禁 | `risk`、`captcha`、`banned` | A02、A03。不可从普通网络错误、单群被移除推断账号被封 |
| 平台要求等待 | `ctx.report_account_status("limited", retry_after=秒数)` | 按现有契约传 1 至 31536000 的整数，仅 limited 可带此参数。A05 按配置阈值判断，短等待也必须遵守 |
| 已确认固定出口故障 | `proxy` | A07 记录连续失败。普通超时、服务端错误或未知异常不自动归因代理 |
| 站点整体访问明确丧失或恢复 | `denied` 或 `success` | A08 只针对曾核验过的目标。当前目标是 `telegram`，成功可清除该站点丢失标志和代理失败计数，不能解除失效或等待 |
| 群不可访问、成员列表隐藏、指定用户不可解析、媒体受限 | 记录会话或分项结果，不上报站点级 denied | 分开显示受限原因和覆盖度，其他可见内容照常处理 |
| 缺字段、格式错误、身份不符、取消、存储失败 | 配置或运行错误，身份不符时阻断该次采集 | 不伪造账号状态码。A04、A06、A09 分别依赖通用完整性、占用和注销事实，手动会话不会自动产生这些事实 |

只有实际访问成功才反馈成功。离线样例、重放以及仅取得凭据均不证明目标可用。SDK 反馈失败要单列记录，不能把失败当成功，也不能重新执行整页外部请求来补发状态。

## 5. 基础组件与可靠写入

### 5.1 SDK 是组件与后端的唯一交互入口

**已发布接口**　SDK 继续负责组件初始化、心跳、取消、Reference、凭据读取和状态反馈。采集器用 Telethon 直接访问 Telegram。SDK 运行器和存储组件使用 `ctx.message_batch()`，经 `POST /action/sdk/{component_run_id}/messaging` 以 `sdk:messaging` 权限与后端交换批次及进度。

| 使用方 | 批次操作 | 数据和责任 |
|---|---|---|
| 专用采集运行器 | `open`、`identity`、`close` | 复核运行、账号版本及目标范围，取得本次可提交的进度版本和待处理页。核验模式由采集器完成 `get_me()` 后提交身份比对依据，返回脱敏结果。普通模式若存在未完成页，本轮仅重放缺项，无需连接 Telegram。关闭时释放运行租约 |
| 采集运行器 | `stage` | 接收采集器已转换的有界业务页，包含范围、进度版本、下一边界、分项键与裁剪后的载荷。幂等登记后由运行器通过 Reference 发出，不发原始 RPC 对象 |
| 校验入库组件 | `prepare`、`commit` | 用户和关系由 CSI 侧合并，消息由校验组件写 ES。按页和分项确认持久写入，确认后再推进业务进度 |

- 以上操作仅处理 CSI 数据。站点和组件不自行构造后端 URL 或令牌，新增调用封装在 [SDK 客户端](../base_components_sdk/csi_base_component_sdk/backend_client.py)，同步调整组件 scope、路由权限与运行校验。按冻结计划关联上游页和下游消费节点，不能要求两个节点共享同一运行 ID。
- 先由运行器校验消息、用户和关系，生成稳定分项和页边界。[消息运行器](../base_components_sdk/csi_base_component_sdk/messaging.py) 收集 `collect(ctx)` 的分项，通过 `next_cursor` 和汇总统计区分页结束、受限和预算耗尽。控制信息由 SDK 消费，不作为内容发往 ES。
- 每个范围最多保留一个未确认批次。一个批次允许在预算内合并多个 Telegram 网络分页，SDK 将单页限制为 1,200 个分项、序列化后至多 8,000,000 字节。发完即关流，不在采集线程等待下游。下轮优先重放缺项。
- 离线模式使用合成响应与内存回执。保留审核运行的请求统计格式，校验实际发送数为零，额外记录 MTProto 逻辑操作数。验证现有网页采集、历史快照和仅反馈模式行为不变。

### 5.2 传输协议

专用路径使用单个 Reference 流。采用版本化封装，`kind` 只供组件路由，不作为 ES 实体类型。以下为字段裁剪示例，生产记录仍需满足 Trilium 必填字段和类型。

```json
{
  "schema": "csi.messaging.v1",
  "event_key": "<页摘要>:<分项摘要>",
  "part_key": "message:telegram:-1001234567890:106",
  "kind": "message",
  "payload": {
    "entity_type": "message",
    "record_type": "message",
    "platform": "Telegram",
    "conversation_id": "-1001234567890",
    "message_id": "106",
    "source_id": "telegram:-1001234567890:106",
    "sequence": 106,
    "sender_type": "user",
    "sender_id": "10001",
    "message_type": "file",
    "reply_to": {"source_id": "telegram:-1001234567890:104"}
  }
}
```

- `kind=message` 含两种 record_type。`kind=user` 仅含外部账号，`kind=membership` 仅含一条成员关系。控制字段不进入 ES 或对外 DTO。旧站点继续发原始对象。新消费者拒绝版本、kind、角色或授权范围不匹配的输入，禁止把未识别对象回落到 article。
- `part_key` 为 `kind:source_id`。运行器调用 `ctx.message_batch("stage", …)` 登记整页。页摘要由范围和进度版本生成，分项摘要由 `kind / payload / part_key` 生成。在线 `event_key` 由两个 64 位十六进制摘要以冒号拼接，示例仅为占位。队列消息 ID 不充当业务主键。合法空页可直接提交游标。
- 有分项的页先写入 `message_sync.pending`，通过 Reference 发出。校验入库组件调用 `message_batch("prepare", …)` 核对来源和分项，后端合并用户和关系。组件通过 ES 别名条件写入会话和消息后，调用 `message_batch("commit", …)` 确认分项，再确认队列消息。只有全页确认后才推进业务游标和版本、保存最近回执并移除待确认页。写入后回执失败可以同键重放。组件与后端经 SDK 交换数据。
- **待补**　可查询的异常隔离区、细分失败原因和跨轮统计。后续若接入文件管理，附件失败应保留可读正文，允许单独恢复并核对原附件版本。

### 5.3 逐组件适配矩阵（含后续目标）

| 组件 | 变更或显式兼容策略 | 必测 |
|---|---|---|
| [data_verify_storage](../base_components/data_verify_storage) | 新增 message 校验、角色规则、日期和嵌套字段校验、索引映射、更新策略及分项回执。用户与关系单独校验，写入与回执使用 SDK | 同批混合、无 URL、纯贴纸、同 ID 不同群、局部失败、重投与人工字段保留 |
| [media_processor](../base_components/media_processor/processor.py) | 当前仅处理原有 HTTP 媒体清单。Telegram 不接入。后续按统一文件方案评估暂存对象引用、媒体校验、头像处理及归档回执 | 元数据模式、对象过期、头像、相册、重复附件、受保护和超限文件 |
| [html_analyze](../base_components/html_analyze/main.py) | 对结构化 message 不做 HTML 解析和正文覆盖。专用图默认不连接，兼容路径无损透传，拒绝对成员资料处理 | 带尖括号文本、JSON、空正文、旧 HTML 净化 |
| [content_embedding](../base_components/content_embedding/main.py) | 在取正文和调用模型前检查实体、来源及策略。Telegram 默认禁用，其他获准消息仅对非空可用正文处理。禁止将策略跳过伪装为已向量化 | 空文本、会话和成员不外发，重跑不反复排队，旧站点不变 |
| [data_storage](../base_components/data_storage/main.py) | 通用读写沿用现有行为。Mongo 普通 insert 与 ES 全文覆盖不能代替专用合并。限制对受保护索引、集合、别名及导出的直接访问 | 过滤别名、通配符、未授权队列及导出绕行。通用三类内容读写回归 |
| [conditions_constructor](../base_components/conditions_constructor) | 在节点选项及使用条件的查询端增加消息角色、会话、发送者、时间和类型白名单，不把用户条件直接拼成任意查询 | 多条件组合、旧条件序列化、非法字段拦截 |
| [str_list_constructor](../base_components/str_list_constructor) | 复用字符串列表传递目标和已知 ID，业务校验交给节点。保留负号、长 ID 和字符串精度 | 去空、去重、模板绑定、大整数、跨授权目标 |
| [snapshot](../base_components/snapshot) 及原生节点 | snapshot 目录不在当前七个带 manifest 的组件内。消息不生成网页快照。调试输出只显示脱敏计数，实体分析节点先做策略校验 | 不发布额外组件，不把下载链接或消息送入网页还原、调试或模型 |

**媒体处理（待定）**　当前只入库元数据，Telegram 专用节点直接连接最终实体存储。以下为暂停前的归档设想，尚未接入现有 HTTP 媒体组件。采集器使用本批用户会话在预算内流式下载，按现有存储接入规范写入私有暂存区。若执行器尚无相应存储能力，先补齐受限写入和清理机制，未配置时保留元数据。Reference 只传对象引用、稳定来源键、版本、大小和摘要，不传文件字节、会话、`access_hash` 或 [file_reference](https://core.telegram.org/api/file-references)。引用过期时仅由采集器复核来源和附件身份后限次重读。原文已删、附件改变、无权限、受保护、限时或超预算时跳过并记录原因。

媒体组件校验内容、去重、生成缩略图和归档，失败时保留可读消息。补采必须重新走同一身份的采集任务，媒体组件与详情接口不连接 Telegram。前端懒加载，对已归档对象鉴权后预览或分段读取，未归档时只展示文件信息和状态。

## 6. 后端接口与检索（已上线）

### 6.1 搜索契约

入口为 [POST /search/entity](../csi-back/app/api/v1/endpoints/search.py)，沿用 [EntitySearchRequestSchema 和 SearchResultSchema](../csi-back/app/schemas/search.py) 与原分页响应。以下接口路径均相对 `/api/v1`。**请求用数组 `message_records` 选择角色，响应的单条记录用 `record_type` 标识角色。**

| 请求 | 当前行为 |
|---|---|
| `entity_type=["message"]`、`message_records=["conversation"]` | 检索群组与频道资料，包括名称、公开用户名、会话 ID、简介和公告 |
| `entity_type=["message"]`、`message_records=["message"]` | 检索消息正文、发送者、消息编号及有权限查看的附件文件名。单搜消息时不以群名匹配整群消息 |
| 只指定 `entity_type=["message"]` | 同时查询两种角色，可传 `platform`、`conversation_id`、`sender_id`、`message_type`、时间范围和重点标记等条件。会话内工具使用第 6.2 节的消息流接口 |
| 综合搜索 | 有消息读取权限时，前端默认显式指定 `article / forum / post / message`。旧类型与消息分别过滤，由 ES 合并排序、计数和分页。旧调用方不传类型及消息条件时保留原三类范围 |
| 检索模式 | 消息仅支持 `keyword`。显式组合消息与向量或融合检索会报错。旧三类的向量和融合检索继续使用原路径 |

```json
{
  "entity_type": ["message"],
  "message_records": ["message"],
  "platform": "Telegram",
  "conversation_id": "-1001005640892",
  "keywords": "Placeholders",
  "search_mode": "keyword",
  "page": 1,
  "page_size": 20
}
```

命中结果中，`uuid` 代表该条会话资料或消息，`conversation_id` 为带符号的字符串。前端使用消息自身的 `uuid` 作定位锚点。会话名称在 `title`，类型在 `section`，摘要在 `clean_content`，另有 `author_name`、`sender_type`、`member_count`、`message_type` 等。未知的 NSFW 和 AIGC 判定保留空值。话题、置顶、可见性等高级筛选尚未提供。

### 6.2 会话详情与消息流

[路由](../csi-back/app/api/v1/endpoints/message.py)复用[消息服务](../csi-back/app/service/message.py)做范围校验、字段裁剪和查询。下表中 `{cid}` 为带符号的会话 ID，`telegram` 为现有平台路径。

| 方法与路径 | 已上线行为 |
|---|---|
| `GET /message/conversations/telegram/{cid}` | 可见会话资料、权限标志、已入库的置顶摘要、可见消息数、发言账号估计数、起止时间、类型分布及回复数。需有可见的会话资料，未实现资料缺失时自动重建 |
| `GET /message/conversations/telegram/{cid}/stream` | 默认最近 50 条，`limit` 为 1–100。定位或翻页传 `anchor / before / after` 之一，可用消息 UUID 或本会话消息来源键。可传 `keyword / sender / message_type / start / end / media`，时间左闭右开。返回 `items / anchor_uuid / has_older / has_newer` |
| `GET /message/detail/{uuid}` | 返回 `uuid / conversation_id / record_type`，供通用引用解析链接 |
| `GET /message/{uuid}/replies` | 返回含当前消息的上游链（最多 15 条）、中断标记及直接回复。直接回复按 `page` 每页 40 条。缺失、不可见或成环时停止回溯 |
| `GET /message/conversations/telegram/{cid}/members` | 按 `role` 筛选，按 `page` 每页 40 条。仅合并本会话已记录的关系及可见用户资料，返回观察时间、覆盖度及历史关系数。未扫描且无记录时人数为空 |
| `PUT /message/{uuid}/highlight` | 按 UUID 设置会话或消息的重点标记，使用现有重点目标更新权限 |

**定位与分页。** 消息流按 `publish_at / sequence / source_id` 升序展示。首次倒序读取，锚点向两侧读取并补足剩余位置。翻页使用当前窗口首条或末条的 UUID，服务端在同一过滤范围中重新核验边界，再用三项排序值执行 `search_after`。从筛选结果定位时移除原过滤条件，恢复相邻发言。边界不可见时提示不可用，可重新查看最新记录。

**待办。** 当前没有 PIT 快照或独立游标票据，并发补采和编辑时不保证跨页快照一致。名单按用户 ID 排序分页，未实现按观察轮次回放。个人独立详情、附件二进制读取及媒体授权票据尚未提供。媒体列表调用 `stream?media=true`，不代表已有归档文件。

## 7. 前端设计与实现

账号与节点沿用[凭据管理](../csi-front/src/components/platform/CredentialManager.vue)、[目标授权](../csi-front/src/components/action/accounts/AccountOperations.vue)和[账号选择器](../csi-front/src/components/action/accounts/AccountBindingSelector.vue)。详情页只读取 CSI 中已入库的数据。

### 7.1 搜索到详情的路径

- [统一检索](../csi-front/src/views/Search.vue)在两端提供「全部」「群组与频道」「消息」三个快捷范围。消息结果区按本页数据汇总涉及会话、资料、消息和重点记录。
- [路由](../csi-front/src/router/index.js)为 `/details/message/telegram/{conversationId}`。会话直接进入最新记录，具体消息附加 `?anchor={消息 UUID}`。通用入口 `/details/message/{uuid}` 先解析角色，再替换为会话地址。
- [详情页](../csi-front/src/views/details/MessageDetail.vue)复用[消息 API](../csi-front/src/api/message.js)及[消息展示工具](../csi-front/src/utils/message.js)。两端共用按 UUID 去重的消息窗口，最多保留 300 条，顶部补页时校准滚动位置。可从筛选命中查看前后文、返回筛选、回到命中或查看最新。

### 7.2 PC 端

```text
                   会话名称、认证标志、平台和类型、证据链、来源
             会话 ID、人数、消息数、时间范围或发言人数、采集时间
┌────────────────┬──────────────────────────────────┬──────────────────┐
│ 内容标注       │ 消息记录      会话内搜索 / 筛选   │ 信息、分析、媒体 │
│ 引文、编辑     │ 日期、发送者、时间、引用、正文   │ 成员、回复链     │
│ 删除、定位     │ 附件信息、表情反应、查看上下文   │ 当前消息及来源   │
└────────────────┴──────────────────────────────────┴──────────────────┘
```

- 沿用 `DetailPageHeader`、`ArticleDetailWorkbench` 的可调整分栏、`DetailRightActivityRail`、`MarkingCard` 和证据链按钮。左侧固定为[内容标注](../csi-front/src/components/message/MessageNotes.vue)，可定位、编辑和删除。
- 中间的[只读消息流](../csi-front/src/components/message/MessageStream.vue)按日期分隔，支持关键词、发送者、日期和消息类型筛选。点击可见的父消息预览、媒体条目或标注可定位原消息。
- [右侧面板](../csi-front/src/components/message/MessagePanels.vue)提供基本信息、分析、媒体、成员和回复链。分析展示可见消息的时间范围、类型分布、回复比例及发言账号数，频道署名不算个人账号。未调用模型。成员与媒体按权限加载，区分平台人数与已观察关系。

### 7.3 移动端

全屏展示只读消息流。顶部可返回、点会话名称或资料按钮打开会话信息、展开会话内搜索。底部工具栏按权限提供标注、分析、媒体、成员和回复链，使用 `MobileSheet` 抽屉。长按消息或点更多打开操作菜单，可复制正文、添加标注、查看回复链、筛选该发送者、加入证据链或打开可用的公开原链接。

两端均只展示已采集的附件类型、文件名、大小等可用信息。图片预览、音视频播放、文件下载及缩略图依赖后续统一文件管理能力。

## 8. 横向兼容、权限与治理

**已上线边界**

- 内容读取、成员、媒体分别使用 `operation:content:message:read`、`operation:content:message-members:read`、`operation:content:message-media:read`。检索另需 `operation:search:entity:execute`。系统用户按已绑定来源查询，普通用户限定在本人持有或获 `telegram / use_credentials` 授权的采集账号关联的 `message_sources` 会话。仍须满足安全模式和操作权限。没有增加一套独立的账号使用授权。
- [标注](../csi-back/app/api/v1/endpoints/annotation.py)使用会话 UUID 作为 `entity_uuid`，`meta.message_uuid` 定位具体消息。文字选区使用 UTF-16 偏移与原文快照，附件标注另验媒体权限。正文变化后仅在文本仍匹配时高亮。消息重点标记使用第 6.2 节的专用接口。
- [证据引用](../csi-back/app/service/evidence.py)按 UUID 再核验，仅返回定位所需的有限信息。未启用消息历史版本、向量化及模型分析。平台汇总、最近访问、全局重点列表等尚未完成全面适配。

**完整目标与后续核查项**（下表不代表逐项已交付）

| 模块 | 接入要求 |
|---|---|
| 权限注册 | 同步 [permissions.yml](../csi-back/app/core/permissions.yml)、[route_permissions.yml](../csi-back/app/core/route_permissions.yml)、[前端权限常量](../csi-front/src/utils/permissions.js) 和路由守卫。沿用现有凭据管理、账号使用和站点授权。消息、成员、媒体读取及行动执行范围独立检查。新增进度和回执接口以组件身份校验，不能用普通用户令牌替代 |
| 访问范围 | 建议为资源维护可读角色或用户、平台和会话范围，沿用现有用户组。单会话按统一授权域管理，首版每个会话仅允许一个活动采集身份，来源切换执行第 3.1 节的身份约束。若存在互相隔离的授权域，拒绝混写，另行规划隔离索引。服务端以当前授权和本次操作权限取交集。搜索还要具有搜索执行权限。搜索命中、聚合、数量、详情、头像、引用、成员、文件和批量接口统一过滤。会话缺少资料时仍由授权表判断。撤权使游标、媒体票据和缓存失效 |
| 安全模式 | 复用 [safe_mode.py](../csi-back/app/core/safe_mode.py)。安全模式下仅 nsfw 明确为 false 的记录可见，不能为了展示将未知批量置为 false。无自动判定能力时提供授权人工审核入口或显示未判定。引用片段、相册、置顶、原文和回复链逐项复核，避免从可见消息还原被隐藏内容 |
| 平台与总览 | 更新 [PlatformList.vue](../csi-front/src/views/platform/PlatformList.vue)、PC 与移动平台详情、[overview.py](../csi-back/app/service/overview.py) 及最新内容链接。将实际消息计入内容量，群和频道单独计数。按发送时间汇总，不用群创建时间替代消息时间。用户和群成员不进入内容计数 |
| 重点标记、标注和记录 | 保留消息专用标记接口和对象级校验，核对全局重点列表、筛选与详情跳转。文本标注绑定具体内容版本，编辑后提示失效。更新 [最近访问](../csi-front/src/utils/recentVisitPolicy.js) 和 [目标跳转](../csi-front/src/components/target/targetContent.js) |
| 时间线和证据 | [timeline.py](../csi-back/app/api/v1/endpoints/timeline.py) 的历史版本查询与聊天顺序分开。消息历史关闭时明确提示无可用历史，不能伪造版本。人工证据引用按权限绑定 uuid、内容版本和定位链接，更新 [证据类型](../csi-back/app/schemas/evidence.py) 与可见性检查。来源撤销后停止预览与引用传播 |
| Studio、Agent、告警 | 审计 [Studio](../csi-back/app/api/v1/endpoints/studio.py)、[分析访问控制](../csi-back/app/service/analyst/access.py)、原生 entity.content_analysis、报告、Wiki、证据预览、告警和自动任务。允许授权人工检索和定位。涉及模型的工具、后台匹配、导出和跨系统通知默认排除 Telegram 来源，不能只靠前端隐藏或单个节点开关。账号告警仅使用第 4.8 节的脱敏状态，不向模型或外部渠道传递内容 |
| 运维与审计 | 监控每个账号的登录状态、授权版本、限流截止时间、逐目标最近成功时间、历史与增量积压、名单覆盖度、最老待处理时间、分项失败、媒体失败、权限变化、载荷清理和版本摘要。日志使用运行标识和原因码，禁止输出会话串、租约令牌、应用密钥、登录挑战、验证码、密码、原始响应、消息正文、手机号和名单。存储、临时目录、队列和备份按敏感级别加密隔离，密钥分开管理 |

新增错误按 [状态码规范](状态码编码规范与迁移对照.md) 分配，禁止复用其他模块含义。认证、占用及冷却复用账号模块的错误。平台侧至少区分目标身份冲突、缺少授权、成员受限、历史进度冲突、访问不可用、游标过期、媒体超限、功能未启用。调度和诊断可见具体可操作原因，普通查看者不得据错误探知其他会话存在。

## 9. 实施顺序与验证

**阶段进度**　P0–P3 已跑通真实公开频道小批历史链路，增量等仍有真实场景待验。P4 已有用户、名单、关系和媒体元数据，附件归档未开始。P5 的统一检索与双端详情已先行上线。P6 部分完成。以下顺序与退出条件为完整计划，暂停期间不自动启动下一阶段。

| 阶段 | 工作包 | 退出条件 |
|---|---|---|
| P0 准备真实资源 | 复用现有平台及已保存完整三项凭据的测试账号。按第 1.3 节确认测试群、频道、账号预期身份和执行网络出口 | 记录脱敏身份、测试目标可见性、成员可见范围及限制。未具备真实条件时不宣称账号可用，暂缓完整采集器开发 |
| P1 最小专用节点 | 先完成隔离环境依赖锁验证、专用节点注册、受控参数、离线样例和 verify 模式。仅输出核验结果，未接入库前不开放生产内容输出 | 真实测试任务通过 SDK 取值，Telethon 在执行器冷启动恢复普通用户身份并断开。停用、撤权、字段缺失和重启场景通过 |
| P2 消息及消费者 | 确定消息清单、分项、页边界和回执。建立 ES 映射、Mongo 索引、校验与合并，先发布消费者 | 混合样例可幂等入库。旧三类、X 凭据读取和仅反馈模式不退化 |
| P3 历史和追新 | 完成采集器、站点隔离、来源确认、串行调度、存储回执和断点恢复，放开专用节点业务模式 | 小批历史、积压追新及回执重放通过。普通节点无法注入 Telegram |
| P4 用户、成员和附件 | 用测试群和频道核对名单、稀疏资料、用户刷新、头像与受控附件归档 | 受限名单可解释，媒体异常不影响正文及回复。普通群同一身份续跑 |
| P5 检索及双端详情 | 上线会话与消息搜索、双向消息流、引用跳转和成员面板，覆盖 PC 与移动端 | 从搜索定位到锚点，回看上下文，返回保留检索状态。覆盖度和权限展示一致 |
| P6 兼容与发布 | 核查平台统计、标注、证据、安全模式、AI 隔离、数据清理、执行器负载及全量环境锁 | 旧制品、新制品和回滚验证通过，记录内存、队列积压和执行耗时 |

### 9.1 必测样例与结果

沿用原用例编号。T16～T22 归入[采集账号方案第 7 节](collection-account-development-plan.md)。以下均为验收目标，分别记录离线、真实测试和受限结果。

| 编号 | 输入或操作 | 验收标准 |
|---|---|---|
| T01 | 群 A 含 101–106，101 和 102 同秒，104 回复 102，另有 103 → 105。频道 B 也有 106 | A 有 1 条资料和 6 条消息。两条 106 不冲突。104 前一条是 103，点击引用跳 102。按根可还原两条讨论链 |
| T02 | 先收子消息后补父消息、跨群引用、频道身份、匿名管理员、隐藏转发、未知用户 | 归属不变、根可修复、不生成虚拟用户。不可见父消息不输出摘要或原始 ID |
| T03 | 纯贴纸、空正文、语音、视频留言、组合表情、UTF-16 偏移、相册、PDF、超限和受保护文件 | 可检索可显示，无空白消息或脚本执行。下载失败仍能读消息。归档回调不改变顺序或覆盖新附件 |
| T04 | 同账号跨群、昵称变化、资料缺失、管理员降级、退群再加入、部分名单 | 只建一个账号，按群保留角色。500 名平台成员、120 名本轮可见成员、85 名发言人分开显示。未出现不判退出 |
| T05 | 重复输入三轮、历史与增量重叠、编辑后补旧数据、纯统计变化 | 业务键和数量稳定，实际编辑才触发历史。旧资料、反应、归档结果不覆盖新版或人工标记 |
| T06 | 同一会话并发运行、任务失联、限流、崩溃、回执丢失 | 同一账号同一时刻最多一个客户端。旧代次不可提交，冷却跨重启保留，未确认页可重放。不能仅靠读取前检查忙碌状态保证互斥 |
| T07 | 有搜索权无消息权、有消息权无成员权、撤权后复用链接、游标、媒体票据、安全模式未知值 | 检索条数、片段、上下文、附件及侧栏均无越权信息。受限数据进入模型、任意文件导出和原文日志的次数为零 |
| T08 | 无资料会话、空群、仅资料、已删除锚点、同秒多页、翻页时补采或收到新消息 | 结果可达且提示准确。同一快照跨页无遗漏和重复，锚点仅出现一次。返回恢复查询、页码和滚动位置 |
| T09 | 禁用开关、无 message 索引、旧模板、旧蓝图、旧三类详情及关键词、向量、融合搜索 | 原路径与权限保持可用。新站点不能混入通用节点，未授权来源不参与自动分析 |
| T10 | PC 1440×900、窄屏 1024×768、手机 390×844 和 360×800 | 验证搜索、定位、资料页、群内搜索、回复回跳、媒体预览和蓝图配置。顶部补页不跳动，新消息不强制拉底 |
| T11 | 现有档案导入 StringSession，冷启动、重启、登录被撤销、身份变化、误传文件路径 | 本人身份一致才继续，无验证码交互。机器人、错误账号、失效或无效配置分别处理。凭据不进入预览、日志和业务输出 |
| T12 | 第 4.5 节的 106～113 例子，跨页同秒、缺号、起止边界、空群、入群前历史隐藏 | 两个方向独立续跑，左闭右开，既不吞掉 107～109 也不重复 106。正常读完、权限受限与异常中断可区分 |
| T13 | 普通群完整或受限、超级群隐藏名单、频道需管理员、仅管理员过滤、名单翻页时进退群 | 显示各自覆盖状态，重复成员去重，未知人数不写零，不推断缺席者退群。名单失败仍可独立回补获准消息 |
| T14 | 相同裸 ID 的普通群与频道、普通群切换登录用户、公开用户名易主、群升级、重新登录后缓存失效 | 标记 ID 可逆，拒绝错误续写，重新解析 Peer。迁移只在授权成立时可跳转，回复、附件和搜索锚点不串群 |
| T15 | 代理失败、媒体引用过期、附件替换、账号停用、内容查看权撤销 | 无绕行直连。采集器复核后重试，旧回调不覆盖新版。账号停用阻断新取值，内容撤权阻断存量展示 |
| T23 | 记录模拟 CSI 和 Telegram 两端调用，覆盖验证、两页历史、媒体、关流及取消 | 每个联网批次一次凭据读取。平台流量只来自采集器。基础组件经 SDK 与 CSI 交换数据。离线无联网和真实凭据 |
| T24 | 仅反馈令牌、伪造站点或账号、过期 attempt、跨任务提交、错误角色、丢失回执 | 不泄露其他凭据，拒绝越权提交，重试不重复入库 |
| T25 | 仅账号组三项齐全、仅平台组有应用参数、两组同名值冲突、凭据停用、平台改名或重名 | 平台组为空时完整账号可用。同名字段只使用账号值。账号缺任何一项时明确提示，不回退到平台组或触发登录。重名在发布检查发现，改名后旧任务不能取值 |
| T26 | 新进程恢复会话，只有私有频道数字 ID、缺失实体缓存、目标用户名易主 | 用当前用户可见实体重新解析并比对标记 ID，不猜测、不跨账号复用访问参数 |
| T27 | 将群号填入 account_target、误选仅反馈、篡改 platforms、替换凭据后重试旧行动 | 拒绝错误绑定或旧版本。新行动核实用户、会话和范围后才能续跑 |
| T28 | 同一反馈事件重试、乱序反馈、重复成功、凭证续签及任务取消 | 正常取值任务有反馈能力，反馈重试不重复计数。取消后新读取失败，客户端退出 |
| T29 | 等待 899/900 秒，代理失败 2/3 次，投递失败及恢复 | 按预置阈值和固定时钟检查 A05、A07，短等待也执行。验证后台补偿，普通连接失败不误判 |
| T30 | 明确失效、风控、封禁、身份不符、格式错和人工核验恢复 | A01～A03 仅按平台事实更新，配置问题不伪造完整性告警。恢复后新建行动，不清除强制等待 |
| T31 | 单群不可见、成员隐藏、附件受限、其他群可用、站点级拒绝 | 会话级受限不触发 A08，其他目标不受影响。仅在站点级证据成立时测试失去及恢复 |
| T32 | 暂存响应丢失、空页、等待下游关流、重复提交、预算耗尽 | 进度版本与回执幂等，重放不重复上报平台访问，无关流死锁 |
| T33 | 新依赖导致环境摘要改变，重启旧任务、回放旧蓝图、回滚运行镜像 | 拒绝不兼容环境，旧快照不被静默改写。回退后原发布目录、绑定和运行检查通过 |

**建议性能目标**　用可复现的合成数据建立基线，至少 100 个会话、100 万条消息，其中一个会话 10 万条。记录机器配置、分片、并发、缓存状态及样本规模。预热后 10 并发下，关键词搜索 P95 ≤ 1 秒，50 条首屏和锚点上下文 P95 ≤ 800 毫秒，排除附件下载。连续翻页 100 次检查 DOM、内存和 PIT 回收。目标待按实际硬件校准，不代表已测结果。

**测试位置**　各 Python 工程用自身 `.venv`，运行时使用匹配锁定版本的共享虚拟环境。在 `csi-back` 的 `.venv` 内扩展[采集账号专项测试](../csi-back/tests/service/test_collection_account.py)，验证凭据分组、平台匹配和反馈。采集器侧模拟会话恢复、分页、限流、断线及存储故障，常规 CI 不访问 Telegram，不使用真实会话。SDK 覆盖新旧 manifest、协议与队列结束信号。采集器在 csi-collectors 增加冻结样例测试。基础组件在各自 tests 补回归。运行时扩展 [test_runtime.py](../csi-component-runtime/component_runtime/test_runtime.py)，后端重点扩展 [编译](../csi-back/tests/service/test_action_compiler.py)、[本机派发](../csi-back/tests/service/test_component_local.py)、[检索](../csi-back/tests/service/test_service_search.py)、[权限](../csi-back/tests/core/test_permissions.py) 和 [安全模式](../csi-back/tests/api/test_safe_mode.py)。前端执行 `npm test`、`npm run build` 及上述双端浏览器验收。所有联网试验限定测试资源、专用队列与临时索引。

## 10. 发布、回滚与完成条件

1. **核对发布清单。** [打包器](../csi-component-runtime/component_runtime/package_release.py) 打包 19 份制品，包括 7 个基础组件、10 个通用站点、1 个专用站点和 1 个示例。[运行预检](../csi-component-runtime/component_runtime/runtime.py)与[后端审计](../csi-back/scripts/action_exit_audit.py)核验 18 个生产制品。以现网生效清单为基线，排除无关站点升级。
2. **先验证环境锁。** 运行镜像新增 Telethon 或代理依赖会改变全部安装包的环境摘要，即使 SDK 包版本未变也必须实测。隔离构建审核与执行共用镜像，比较旧制品、环境锁和已冻结快照。如果环境改变，按当前同版本不可替换规则，为受影响制品安排兼容版本、重审和重新绑定，协调同一发布窗口。未通过完整预检前不切换生产。旧任务先完成或保留旧环境，无法兼容时明确提示从蓝图新建，不能直接改写旧记录。
3. **按阶段启用。** 备份现有发布目录、镜像、制品、绑定、节点定义和数据。先发布兼容的 SDK、运行环境和后端接口，再验证消息消费者、测试制品与专用节点。保留通用账号能力和原有授权，不批量启用账号或计划。仅限测试人员先开放 verify，确认真实身份后按小批历史、追新、成员和媒体顺序放量。
4. **验收。** 检查版本、摘要、执行器心跳、离线零请求、真实账号访问、告警、授权、入库回执及双端检索。使用实际生效的完整清单运行 `check-deployment` 和 `action_exit_audit --require-ready`。核查旧站点和 X 的直接取值及状态反馈，检查无模型外发。
5. **分版本回滚。** 仅回退本次检索与详情时，先恢复上一版前端入口，再恢复配套 API，保留现有采集、消息数据和 18 个生产制品，复核检索、就绪及部署审计。只有回退首次 Telegram 采集发布时，才执行以下完整回退流程。停止 Telegram 新任务和在途连接，保留范围内未确认页、凭据密文和必要解密密钥。按匹配的版本恢复发布记录、环境、绑定、节点、后端和前端，重新验收原 17 个生产制品。必要时由持有人终止受影响设备会话。保留通用账号及告警，禁止为了回滚删除既有账号、消息或旧凭据。

**完成定义**　提交平台与账号联调记录、异常映射验证结果、SDK 接口与权限矩阵及组件直连检查结果、字段契约及样例、代码与幂等初始化工具、独立节点与示例蓝图、接口文档、双端截图及验收记录、权限与撤权测试、回放与回滚记录。核对 Trilium 字段变更并同步正式文档。逐项标记离线通过、真实环境通过、受来源能力限制或待确认，禁止以样例成功替代生产接入验收。
