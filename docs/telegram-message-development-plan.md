# CSI Telegram 采集、消息存储与检索开发方案

**修订基线**　2026-12-27，CSI `685a4bc` 之后的 TG-1～TG-6 已上线。见[官方频道媒体](#tg-12-acceptance)、[超级群、成员与同步](#tg-34-acceptance)及[全局入口、历史、分页与规模验收](#tg-56-acceptance)。修订历史默认关闭，采集历史消息仍可用。真实群名单不可见，新增真实群测试按用户决定暂缓。

| 阅读入口 | 解决的问题 |
|---|---|
| [生产基线](#baseline) | 哪些功能已上线，有哪些实测数据可以复核 |
| [文件接入设计](#archive) | 文件如何下载、登记、关联、重试和复扫 |
| [分阶段交付](#roadmap) | 每阶段的依赖、已验范围、受限项和通过标准 |
| [回归用例](#cases) · [发布与回退](#release) | 如何记录结果、控制放量和保护已有数据 |

**目标**　让操作员通过独立的 Telegram 行动节点，使用已登录的普通用户账号回补获准群组和频道的可见历史、持续同步新消息、按权限更新可见成员及用户资料。检索人员可以先找群或频道，也可以直接找到一条消息，从命中位置进入同一会话，沿时间线阅读或沿回复链追溯。

**架构决策**　每条 Telegram 采集账号独立保存 API ID、API Hash 和用户会话。Telegram 专用行动绑定一个采集账号。采集器通过 `ctx.get_credentials()["account"]` 取得这三项，在执行器进程内使用 Telethon 直接访问 Telegram，通过 `ctx.report_account_status()` 反馈账号状态。CSI 后端管理凭据、任务、进度、数据权限和告警，不连接 Telegram。沿用[通用账号与凭据管理](collection-account-development-plan.md)，不新增账号服务。

设计依据为 Trilium [内容存储字段设计(v1)](http://192.168.31.51:8099/#root/tGzlE0g7SOw8/dUmxvZoVX47e)、[即时通信消息(message)](http://192.168.31.51:8099/#root/tGzlE0g7SOw8/dUmxvZoVX47e/8NgmkGik5177) 和 [用户(user)](http://192.168.31.51:8099/#root/tGzlE0g7SOw8/dUmxvZoVX47e/BzSLdVk9saKn)。字段定义以这三篇笔记为准。实现差异以第 2 节列出的代码为准。文件接入遵循[统一文件管理方案第 8.3 节](unified-file-management-development-plan.md)的边界。该方案里的 P6 指 Telegram 文件接入，本文的 TG-1～TG-6 是后续开发批次。

**范围**　现有验收蓝图均手动执行，历史和追新默认只采媒体元数据。补采须明确选择范围，复查只访问已入库的指定消息。测试授权按目标、时间、成员和媒体分别限定，不随版本升级扩大。

## 1. 交付范围与前置条件

| 需求 | 完整方案目标 | 预期验收结果 |
|---|---|---|
| 消息类型 | 沿用 `message`，用 `record_type=conversation / message` 区分会话资料和实际消息 | 同群 1 条资料加 6 条消息，检索会话得到 1 项，消息流只有 6 条 |
| 普通用户会话 | 手动导入已授权的 Telethon 会话，复用现有平台和账号管理 | 采集器冷启动能核实用户，失效时反馈并停止，不在 CSI 收集验证码或两步验证密码 |
| SDK 边界 | 所有基础组件经 SDK 与 CSI 交换数据。只有获得使用凭据授权的采集任务读取平台及账号原始字段 | 外部请求来自采集器，凭据不进入蓝图、队列、媒体组件、搜索文档或日志 |
| 平台和采集器 | 一个 Telegram 平台，通过 Telethon 用户客户端采集普通群、超级群、广播频道、历史与新增消息、可见用户和获准媒体 | 能单独回补历史、刷新名单和指定用户。同一个用户跨群复用，角色按群保存。名单受限时消息仍能同步 |
| 独立行动节点 | 蓝图库中单列“Telegram 采集”，独立表单、目标、运行统计和审核样例，账号使用授权沿用账号管理，复用 CSI 执行与发布体系 | 通用采集节点无法选中或注入 Telegram。站点可离线审核，专用节点通过正式行动运行。定时、暂停、恢复、停止和重试按场景验收 |
| 搜索和详情 | 在统一搜索的实体类型筛选中选择“群组与频道”“消息”，支持会话内搜索和发送者过滤 | 会话命中打开最近消息，消息命中打开前后文并高亮原条目，返回保留原检索位置 |
| 其他兼容 | 覆盖权限、安全模式、平台统计、重点目标、标注、时间线、证据引用、行动调试及发布工具 | 每个入口明确支持、限制或关闭，旧三类数据和旧蓝图继续可用 |

### 1.1 接入决策与能力边界

**接入方式**　采用普通用户身份，使用已锁定的 Telethon 1.46.0，通过 MTProto 读取历史和可见成员。首期不使用 Bot API、Webhook、Desktop 数据目录导入或 CSI 交互登录。一个账号可分批服务多个测试会话，业务目标与站点凭据授权分开。

| 业务目标 | 首选方法 | 实际可交付结果 |
|---|---|---|
| 历史与新消息 | 当前用 Telethon `get_messages` 分页，参见 [messages.getHistory](https://core.telegram.org/method/messages.getHistory) | 该方法要求用户身份。读取当前账号获准查看的历史，支持日期范围、向前翻页、断点续跑。入群前历史隐藏、已删除、已过期和不可访问的内容均可能缺失 |
| 普通群资料与成员 | [messages.getFullChat](https://core.telegram.org/method/messages.getFullChat) | 解析群信息及返回的参与者集合，明确区分完整列表与受限构造。即便拿到完整名单也只对应观察时点 |
| 超级群、频道与订阅者 | [channels.getFullChannel](https://core.telegram.org/method/channels.getFullChannel)、[channelFull](https://core.telegram.org/constructor/channelFull)、[channels.getParticipants](https://core.telegram.org/method/channels.getParticipants) | 依据账号能力、成员隐藏设置和实际返回分页。可读频道历史时仍可能看不到订阅者。单独报告平台人数、可见成员数、时间段内发言人数 |
| 用户资料 | 读取消息和名单所带的 User，指定账号按需用 [users.getFullUser](https://core.telegram.org/method/users.getFullUser) | 只更新能在授权上下文解析且允许保存的字段。历史发送者、当前成员、频道署名分开处理，不从发言记录推断完整名单 |
| 媒体 | 通过同一登录会话按需读取获准附件 | 先存元数据，独立配置下载预算。受保护或过期内容按来源约束跳过或清理 |

**首版范围**　只读已获准的群组和频道。禁用自动加入、申请入群、导入通讯录、私聊和秘密聊天、发信、标记已读及管理群组。关联讨论群和迁移后的超级群分别配置。公开用户名只用于解析目标，解析结果须与确认过的会话 ID 相符。

### 1.2 真实接入的前置条件

1. 由账号持有人或获授权的管理人员准备专用普通账号，按[官方申请流程](https://core.telegram.org/api/obtaining_api_id)登记自有应用。明确可访问的具体会话、用途、时间范围、成员及附件权限、可读人员、保留期与删除渠道。先用受控测试群验证历史下界和名单可见性。
2. [Telegram API 条款](https://core.telegram.org/api/terms)和[内容许可条款](https://telegram.org/tos/content-licensing)对用途、数据处理和 AI 使用设限。登录成功、群内可见或管理员同意本身不能证明允许集中归档、建索引和向其他人员展示。真实接入前逐项确认适用许可、必要性和数据主体授权，不能满足时关闭相应功能，仅用合成样例。默认阻断 Telegram 数据进入模型、向量化、自动翻译、AI 报告及训练样本，含重跑与补算。
3. 核实执行环境出口、依赖、限流预算和凭据传输。当前站点及 API 使用内网 HTTP，`ACCOUNT_SESSION_KEYS` 负责存储加密。真实会话仅通过受保护的管理通道录入，检查 SDK 到 API 的实际网络边界。成员采集和媒体归档默认关闭，分别确认用途、来源权限及可见范围后开启。

<a id="baseline"></a>

### 1.3 真实账号准备与首次历史验收

首次普通用户身份核验和手动回补仅使用官方频道 `@telegram`，当时未采集成员或下载附件。后续范围见第 1.6、1.7 节。

| 资源 | 当前状态 | 下一步 |
|---|---|---|
| [Telegram 平台](http://192.168.31.51/details/platform/bf2e7cd5242f4e5cba3130cb6b325563) | 已有一条档案，类型 `message`，爬虫名称 `telegram`，另有历史应用凭据 | 保留平台关联。Telegram 采集器只采用账号内的完整凭据，不从平台组拼接或补缺 |
| [采集账号](http://192.168.31.51/action/resource-config) | 「Telegram 测试账号」首次验收时已启用，`api_id`、`api_hash`、`session` 已整体保存至账号专属凭据，本次目标核验和 SDK 反馈通过 | 使用现有账号管理维护持有人与执行人的站点使用权。轮换时保持账号身份一致 |
| 通用能力 | 后端已加载密钥，支持手动凭据、目标授权、SDK 反馈及账号告警 | 无需重新初始化密钥、创建登录适配器或新增认证枚举 |
| Telegram 运行条件 | 已注册内置节点 `telegram.collect`，采集与存储制品已通过离线试跑和正式发布，18 个生产制品通过部署检查与后端审计 | 现有验收蓝图为手动运行，未配置定时任务 |

**账号使用授权**　由 CSI 账号管理统一负责。执行人沿用现有权限 `operation:action:account-use:execute` 和「目标授权」中的 `telegram / use_credentials`。已有授权直接复用，专用节点、采集器和身份核验流程都不新增授权记录、审批或确认步骤。录入凭据无需先授予执行人使用权。

**凭据来源**　每个账号独立保存完整三项。SDK 通用接口仍返回两组字段并校验有效组的版本，Telegram 采集器只读取账号组。历史平台组的版本变化仍可能使旧行动的冻结版本失效，保留原配置，不自动删除。

**准备与联调**

1. 准备专用普通用户账号、只含合成消息的测试群和测试频道。通过已有客户端确认预期账号和可见范围，分别准备成员可见和受限场景。
2. 新增或轮换账号凭据时，在「账号专属凭据 → 编辑字段」中填写「API ID + Hash」和「Session」，一次保存三项。会话采用已登录的 Telethon [StringSession](https://docs.telethon.dev/en/stable/concepts/sessions.html) 字符串，不接受 SQLite 文件、路径或 Desktop 目录。本期仅支持手动录入，不随 CSI 提供会话生成工具。后续如需集成登录，统一放在账号管理中。
3. 绑定已启用的账号，选择「核验身份」。核验模式不连下游，填写公开用户名后可在运行中心的采集执行详情查看带负号的会话 ID。切换到五种写入模式之一后填写 ID，公开会话建议同时保留用户名，连接一个独立的「最终实体存储」，按正式行动运行。核验不会新增授权或改变授权范围。
4. 撤销现有账号使用授权可阻断后续取值。已取得会话的任务需停止并断开客户端。需要使会话失效时，由持有人在 Telegram 设备管理中终止对应会话。

**首次验收与操作边界**

- 手动蓝图「Telegram 官方频道 · 采集入库测试」的首次历史回补限制为 5 条、60 秒。写入 ES 的 `message` 别名指向 `message_v1`，其中 1 条会话资料和 5 条消息分别以 `record_type=conversation` 和 `record_type=message` 存储。消息序号为 456–460，包含图片、视频和链接，发送者均为频道。没有生成个人资料和群成员关系。
- MongoDB 的 `message_accounts` 保存核验身份及运行租约，`message_sources` 绑定会话来源，`message_sync` 保存分范围进度、待确认页及回执。本次 6 份回执齐全，租约已释放。再次运行同一范围会从 456 之前继续读取。若只想获取新消息，另建「增量追新」节点，选择「延续历史基线」。该基线来自勾选「回补全部可见历史」后成功入库的首批上界，指定时间窗的历史任务不提供此基线。
- 「可见成员」和「刷新资料」使用独立模式。用户写入 `external_users`，成员关系写入 `conversation_members`。仅保存显式可见的关系。指定用户刷新只匹配可见名单，超级群和频道只核对本轮成员预算内的名单。无公开用户名时仅在最近 100 个可见对话内按带符号 ID 解析。登录成功不能保证名单完整。
- 最初使用离线数据检查历史分页、追新、回复、成员与回执重放。二进制归档进展见第 1.6 节。跨页回复根、名单轮次及复查的交付范围见第 1.7 节。

### 1.4 检索与双端详情发布记录（2026-12-20）

| 范围 | 发布与验收结果 |
|---|---|
| 已部署 | 仅更新 CSI API 和前端。沿用原有索引、SDK、采集器与组件运行环境。保留前端和 API 回退版本。18 个生产制品核验通过，行动退出审计无阻断，服务就绪 |
| 正式数据 | 复用第 1.3 节的公开频道测试数据。检索得到 1 个频道、5 条消息，其中图片 2 条、视频 2 条、链接 1 条。定位第 458 条，限制 3 条时返回 457–459，继续向前读到 456，向后读到 460。未发起新采集、下载附件或拉取成员 |
| 浏览器 | 桌面 1440×960 和手机视口 375×812、390×844 验证了检索、跳转、定位和主要交互。覆盖标注弹窗、会话内搜索、分析、媒体跳转、未扫描名单及回复面板。频道样本不含真实多人回复链 |
| 本地测试 | 检索、权限、证据、标注等后端专项及回归共 68 项通过，前端共 336 项通过，生产构建通过。见[消息服务与隔离库测试](../csi-back/tests/service/test_message_detail.py)和[检索页面测试](../csi-front/tests/search-post.test.mjs)。同秒排序、循环回复、跨群引用、成员关系和标注增删改查使用合成数据或隔离库 |
| 当时未验收 | 真实多人群、受限名单、增量追新、文件下载及大规模性能。保留来源绑定、游标和回执，后续进度见第 1.5 节 |

可复核[统一检索](http://192.168.31.51/search)、[频道详情](http://192.168.31.51/details/message/telegram/-1001005640892)和[第 458 条消息](http://192.168.31.51/details/message/telegram/-1001005640892?anchor=0313051d7b3e2549b10c9266832d8a5f)。测试消息尚无明确的 NSFW 判定，开启安全模式后可能不可见。

### 1.5 TG-1 开始前的文件库基线（2026-12-26）

| 核对对象 | 已有证据 | 验收边界 |
|---|---|---|
| 生产库只读汇总 | 1 个来源、1 个官方频道测试蓝图、0 个定时计划。仅有 1 个 `history` 范围，提交 1 页、6 个分项回执、无待确认页。游标为 `low=0, high=460, before=456, done=false` | 不重置进度。重新跑原历史任务将读取更早消息，不能用于补齐 456～460 的文件 |
| 文件引用 | 6 条消息类来源记录对应 6 个同步头。当前有效引用中，消息图片 2 个、视频 2 个、频道头像 1 个，均为 `metadata_only`，关联文件数为 0 | 统计单位是引用位置。链接消息没有可归档附件。只有描述的位置不计作游离文件 |
| 用户与成员 | `external_users` 和 `conversation_members` 中 Telegram 记录均为 0。没有增量或名单扫描进度 | 频道署名不能生成虚构用户。需另用受控群验证用户、名单和多人回复 |
| 搜索发布 | `685a4bc` 移除了独立快捷筛选。前端 354 项回归通过，线上桌面 1440 宽、手机 390 宽按类型检索 Telegram，分别命中 1 个频道、5 条消息 | 默认范围仍含两种角色。未验证真实群聊及已归档附件 |
| 专项离线复核 | 采集器 16 项、消息写入 4 项、后端消息详情与文件提取 49 项，共 69 项通过 | 该次未执行需要独立 MongoDB 实例的成员与标注集成用例。测试数包含通用文件测试，不能作为全套 Telegram 验收结果 |

以上为补采前的基线。后续核对计数、版本、进度和脱敏原因，验收记录中不复制账号字段、正文或成员名单。

<a id="tg-12-acceptance"></a>

### 1.6 TG-1、TG-2 上线与验收（2026-12-26）

**范围**　只使用已有的 `@telegram` 来源。保留原历史蓝图，新增两条无上下游的手动蓝图，分别用于[消息附件](http://192.168.31.51/action/blueprints/68025c39be3bd82909f503f2e44679a9/edit)和[频道头像](http://192.168.31.51/action/blueprints/e931f0c9138f0a6660bba120a0f2a33a/edit)。两条均已从预演切换为正式补采，没有配置计划。重复执行会检查已有文件，首次尝试新范围请先勾选「仅预演范围，不下载」。

| 原始位置 | 类型 | 已核验字节 | 结果 |
|---|---|---:|---|
| 456 | MP4 | 3,402,765 | 已归档，可分段播放 |
| 457 | JPEG | 173,089 | 已归档，已有私有缩略图 |
| 458 | JPEG | 166,311 | 已归档，已有私有缩略图 |
| 459 | MP4 | 5,697,716 | 已归档，可分段播放 |
| 460 | 纯链接 | 0 | 未领取任务，无文件 |
| 频道头像 | JPEG | 14,213 | 已归档，已有私有缩略图 |

- **上线与回归**　审核、执行共用 `2.20.1-3`。18 份生产制品仅变更 `collector_telegram`，源码比对、合成样例试跑、发布、环境锁、绑定、文件能力及完整清单审计通过。重复启动后节点 ID、端口和旧蓝图不变。使用现有账号授权与代理。
- **回归测试**　使用构建后的 SDK wheel，Windows 下 203 项通过，另 1 项仅适用于 Linux 的原生输出捕获测试已在发布镜像的断网容器中单独通过。采集器 46 项、组件运行器 17 项、后端文件与账号等专项 146 项、前端 354 项通过。后端专项使用本机独立 MongoDB。各组包含通用回归。
- **真实范围通过**　2 次预演均为 0 字节。首次执行按 4 个附件和 1 个头像分开归档，共 9,454,094 字节。两轮重复执行共 4 次行动，新增下载均为 0。累计 8 次行动均完成，无未释放租约。连续两次限定 6 个来源的增量复扫均为 6 条未变、5 处匹配。专用前缀列举、逐对象回读与全量引用对账均为 5 个可用原件、5 条关联，未登记和无归属均为 0。匿名列举及逐对象匿名读取均返回 403。
- **业务数据核对**　对照补采前后 ES 6 条记录、索引映射、来源绑定、原蓝图、`message_sync` 全文及引用组摘要，结果一致。消息内容、回复、顺序、历史回执和游标无变化，没有新增用户、成员或其他同步范围。
- **交互验收**　在桌面浏览器和移动触控模拟中检查 1440×900、1024×768、390×844、360×800。头像和图片可打开，视频可播放与拖动。媒体栏保留纯链接，文件详情可跳回原消息或会话。关闭预览保留阅读位置，页面未请求 Telegram。预览和下载原件与文件主档的 SHA-256 逐一匹配，旧业务版本与安全模式均不能读取受限内容。
- **隔离验收与边界**　用模拟会话、独立数据库和测试存储验证超限、撤权、旧票据、来源变更、中断、重试和损坏隔离。语音、音频、普通文件、双页 PDF 首页和组内切换使用隔离样本，未向真实频道或生产库追加样本。未实测其他群、成员头像、长期周期补采或真机浏览器。

**运维入口**　[运行中心](http://192.168.31.51/action/runtime)查看 `outputs.telegram` 的候选、既有、归档、排除、待复核、下载字节、重试和逐位置结果。文件运维使用 [file_catalog](../csi-back/scripts/file_catalog.py) 的 `check-private` 核对 Telegram 专用前缀，`--max-bytes` 控制完整回读预算。每日对账在开关开启时包含该域。派生预览用 `derive --prefix files-private/telegram/` 单独试算并核对计划指纹。关闭 `FILES_TELEGRAM_MEDIA` 可停止新写入，保留原件、有效引用和受控读取。

<a id="tg-34-acceptance"></a>

### 1.7 TG-3、TG-4 上线与验收（2026-12-26）

**授权范围**　[测试超级群](http://192.168.31.51/details/message/telegram/-1001300925476) `@qunzudaquan`，仅限当次最近 10 条消息及最多 5 名可见成员。使用 CSI 已授权账号，未加群、发信、展开关联会话、下载附件或头像。未创建或启用线上计划。

| 手动行动 | 现场结果 | 解释与操作边界 |
|---|---|---|
| [核验目标](http://192.168.31.51/action/d52c8bca8fdc2766f1644cd791280e52) | 确认带符号 ID `-1001300925476` | 后续三次行动均核对同一目标，核验本身不写消息 |
| [回补最近十条](http://192.168.31.51/action/6ea4f45cb5d1deb581862fdb1f7037e1) | ES 写入 1 份群资料、10 条消息，MongoDB 写入 9 份发言账号资料，20/20 分项已确认 | `high=519608, before=519377, done=false`。这 10 个 ID 不连续。**重新执行此历史蓝图将向 519377 之前翻页，超出本次授权** |
| [核对可见成员](http://192.168.31.51/action/6f509cc04bd4bba83657ec5810ce68d7) | 预算 5 人。当前账号无法查看名单，覆盖状态为 `restricted`，只确认了 1/1 份会话资料 | 在权限检查处停止，未请求参与者分页，未写成员关系。名单人数未统计，不能填 0 或用发言人数代替 |
| [复查原十条](http://192.168.31.51/action/49d65fc0561a9fde843f6d5c0e110e70) | 同一组 10 个 ID 均有返回，`checked=10, gaps=0`，20/20 分项已确认 | [复查蓝图](http://192.168.31.51/action/blueprints/3a84f0b3a87039487810de66d9d1aa3a/edit)只选原 ID，单轮 10 条、90 秒。最终仍为 10 条消息、9 份用户资料，历史进度未变 |

- **部署与兼容**　升级 API、执行与审核环境、前端及两份变化的制品。新版本均完成源码核对和离线试跑，18 份生产制品、绑定与文件能力通过检查。ES 保留原别名和数据，仅为迁移线索补充两个关键词字段。官方频道 456～460、会话、文件引用与原进度对照无变化。
- **运行结果**　4 次手动行动共 7 次组件执行成功，无待确认页或占用租约。3 条测试队列均已回收。[运行中心](http://192.168.31.51/action/runtime)按分项显示回执，复查条数另列。上述 20 项包含会话和用户资料。
- **验收结果**　后端相关回归 302 项，采集器 53 项，存储 21 项，运行器 17 项，前端 355 项通过。SDK 在 Windows 通过 203 项，平台专属的跳过项在 Linux 单独验证通过。正式站点以浏览器 1440×900、1024×768、390×844、360×800 复核会话、发言账号筛选、名单受限、运行进度、复查蓝图和上述四条行动记录，移动端使用触控模拟。
- **仍待补验**　本群没有可读取的成员名单，这 10 条消息也没有可用于验证多级回复的链。真实可见名单、跨群角色和多级回复需另有获准样本。头像和计划调度按本次要求只用隔离样本验证，见[第 9.3 节](#tg-3)及[第 9.4 节](#tg-4)。本次依据仓库字段定义核对，Trilium 需重新登录，线上笔记未复核或改动。

<a id="tg-56-acceptance"></a>

### 1.8 TG-5、TG-6 上线与验收（2026-12-27，服务器当地时间）

**范围**　上线消息的全局入口、修订历史开关、复杂媒体展示和稳定分页。生产环境继续关闭修订保存。只在 CSI 读取上两批已经入库的频道与超级群，未连接 Telegram、扩充授权、重跑蓝图或启用计划。用户决定暂缓新增真实群测试，第 1.7 节中来源受限的项目仍保留该结论。

- **部署**　主功能提交 `c78b2ac`，手机端平台筛选摘要和排序修正提交 `7db715d`。[API](../csi-back/app/api/v1/endpoints/message.py) 和独立分析进程使用同一已验镜像 `44595acfd4e5`，部署前核对 435 个基线文件，部署后核对 437 个发布文件。沿用服务器现用配置。调度、告警、审核与执行进程无需切换。18 份生产制品、绑定、文件能力清单及 `action_exit_audit --require-ready` 均通过。前端发布前逐项核对 181 个文件，保留旧资源并原子切换入口。
- **数据核对**　上线前后 17 条 ES 记录、映射、2 个来源、4 份同步状态、专用节点、7 个蓝图、17 个文件引用组头和 6 条当前引用的联合摘要一致。无待确认页，无活跃消息账号租约，生产修订数为 0。未迁移或清空历史消息，未改变现有账号权限。长稳结束后再次核对，上述摘要仍一致，阅读窗口和修订记录均为 0。观察期间 API 与分析进程均未重启，API 日志未发现 5xx。
- **线上读取**　[平台详情](http://192.168.31.51/details/platform/bf2e7cd5242f4e5cba3130cb6b325563)和[首页](http://192.168.31.51/)均显示 1 个群、1 个频道、15 条消息。发布时旧三类精确计数 881,650，内容总量 881,665，[全角色检索](http://192.168.31.51/search?platform=Telegram)另计 2 份会话资料。按每页 5 条读完 4 页，17 个 UUID 无重复。按同一日期过滤，旧三类 316 条与消息 10 条合计 326 条。旧接口的大范围查询保留 ES 原有计数下限 10,000，不用它代替精确计数。
- **浏览器**　在 1440、1024、390、360 像素宽度验证首页、平台、[群组和频道](http://192.168.31.51/search?platform=Telegram&role=conversation)、[消息](http://192.168.31.51/search?platform=Telegram&role=message)、命中锚点、历史关闭和返回列表。手机用触控模拟，核对平台按类型筛选后摘要为「消息」，关联情报排序与桌面一致。验证最近访问只缓存通用标题，按当前授权重新读会话名并回到所选消息。合成样本另验公开范围、置顶、话题、相册、标注和撤权。
- **恢复准备**　服务器独立发布目录保留上版入口、源码、原镜像引用、配置、绑定及限定范围快照。断网演练按旧版、新版、退回旧版、再次新版顺序实际启动 API 并交换静态入口。四轮原有检索均能命中 100,000 条，历史路由只在新版可用。未在生产回滚或操作生产任务。详见[横向兼容](#tg-5)和[规模与生命周期](#tg-6)。

## 2. 当前实现与改造位置

### 2.1 版本与兼容范围

| 项目 | 本次基线 | 后续约束 |
|---|---|---|
| 运行环境和 SDK | [运行镜像与 wheel](../csi-component-runtime/.env.example) `2.20.1-4`，SDK 包 `2.20.1`，核对 [wheel 摘要](../csi-component-runtime/sdk.sha256) | 审核与执行共用镜像。[独立依赖](../csi-component-runtime/telegram-requirements.txt)锁定 Telethon 1.46.0，仅 Telegram 子进程加载 |
| 消息链路 | [Telegram 采集器](../csi-collectors/telegram/manifest.json) `1.0.3`、内置节点 `telegram.collect` `1.0.0`、[最终实体存储](../base_components/data_verify_storage/manifest.json) `1.0.13` | 节点版本、站点版本、消息协议版本分别管理。沿用已有 ID、`message_v1` 和 `csi.messaging.v1` |
| 通用媒体链路 | [HTML 静态分析器](../base_components/html_analyze/manifest.json) `1.0.13` 只分析正文。[媒体资源处理器](../base_components/media_processor/manifest.json) `1.0.12` 处理正文媒体、封面和附件 | [文件库发布记录](unified-file-management-development-plan.md#production)中的 `shadow` 和 `*` 只覆盖通过制品、环境与拓扑核验的链路。Telegram 由专用节点单独校验文件能力和写入开关 |

### 2.2 实现位置与后续约束

| 位置 | 已实现 | 下一步 |
|---|---|---|
| [账号运行校验](../csi-back/app/service/action/account/runtime.py) · [告警源](../csi-back/app/service/action/account/alerts.py) | 手动凭据、站点授权、运行身份、异常反馈、冷却及告警恢复 | 仅在有明确平台证据时扩展状态映射 |
| [专用节点](../csi-back/app/service/action/telegram.py) · [编译器](../csi-back/app/service/action/compiler.py) · [表单](../csi-front/src/components/action/nodes/TelegramFields.vue) | 七种模式、单一目标、独立预算、冻结参数及双端表单 | 保留节点 ID、原端口、启用状态与原有蓝图 |
| [采集器](../csi-collectors/telegram/collector.py) · [采集上下文](../base_components_sdk/csi_base_component_sdk/collector/context.py) | 核验、历史、追新、名单、刷新、文件补采及复查 | 新范围先离线验证，再按授权单独启用 |
| [批次服务](../csi-back/app/service/action/messaging.py) · [消息消费者](../base_components/data_verify_storage/message_store.py) · [同步进度](../csi-back/app/service/action/message_progress.py) | 分项确认、名单轮次、独立复查、有界回复根修复、撤回防重放 | 只在整页确认后追加回执统计。按范围保留最近 30 批，保留原有续跑协议 |
| [SDK 文件能力](../base_components_sdk/csi_base_component_sdk/files.py) · [文件协议](../csi-back/app/service/files/protocol.py) · [编译时授权](../csi-back/app/service/files/graph.py) | 普通文件登记协议的实体范围为 article、forum、post。Telegram 按已冻结站点、模式和运行次数授权 | 继续禁止通用采集节点取得补采权限 |
| [来源提取](../csi-back/app/service/files/extract.py) · [目录](../csi-back/app/service/files/catalog.py) · [读取](../csi-back/app/service/files/reader.py) | 消息、会话头像及有同群来源的用户头像可受控归档与读取 | 继续隔离外部用户头像和普通文件查询 |
| [消息服务](../csi-back/app/service/message.py) · [详情页](../csi-front/src/views/details/MessageDetail.vue) · [全局索引](../csi-back/app/schemas/constants.py) | 双端消息流、媒体、用户、名单、讨论和人工处置，通用 `ALL_INDEX` 仍是三类内容 | 全局入口按当前来源授权逐项接入，见[第 8 节](#tg-scope) |
| [阅读快照](../csi-back/app/service/message_window.py) · [修订记录](../csi-back/app/service/message_history.py) | 短期分页、状态失效、当前版本核对和可选的历史保存 | 旧客户端不传快照仍可读。历史只按指定会话与正保留期启用 |

发布依赖见[行动运行方案](action-runtime-refactor.md)和[权限方案](permission-system-refactor.md)。此处记录仓库及上次发布基线，实际派发以届时生效的制品、绑定、环境锁和冻结快照为准。

## 3. 数据流与职责

```mermaid
flowchart LR
  A[Telegram 专用节点] --> C[采集器与 Telethon]
  C <-->|MTProto| T[Telegram]
  C <-->|凭据、状态、消息批次| S[基础组件 SDK]
  S <--> B[CSI 后端]
  B --> D[(账号、来源、进度、用户及成员)]
  C -->|SDK Reference| V[最终实体存储]
  V -->|分项回执| S
  V --> E[(ES message)]
  E --> R[来源扫描与对账]
  D --> R
  R --> F[(统一文件库)]
  C -.->|补采时调用 ctx.media| S
  S -.->|一次性句柄与受限字节流| B
  B -.->|私有写入与回读| O[(私有对象存储)]
  B -.->|复核当前版本后关联| F
  E --> Q[授权检索与详情]
  D --> Q
  F --> Q
  Q --> P[PC 与移动消息流]
```

实线为原有消息链路，虚线为 TG-1、TG-2 已上线的媒体补采链路。消息采集和文件补采分次执行，使用同一专用节点的不同模式。普通消息采集仍直连独立的最终实体存储。补采只处理已入库来源，独立确认文件，不向消息队列重复投递。只有采集器连接 Telegram，其他组件和页面不接触用户会话。

### 3.1 业务记录

前四类记录的主键已落地。下表规定长期保留的归属关系，后文标明实际覆盖范围。归档状态和文件 ID 存在文件库，避免在 ES 业务文档里再维护一份。

| 数据 | 存储与唯一键 | 规则 |
|---|---|---|
| 会话资料 | ES 逻辑索引 `message`，`source_id=telegram:conversation:{conversation_id}` | `entity_type=message`、`record_type=conversation`。每个会话至多一条当前资料，不创建 conversation 实体或虚拟消息 |
| 聊天消息 | 同一索引，`source_id=telegram:{conversation_id}:{message_id}` | `record_type=message`。无正文、无公开链接、只有文件、表情或系统事件均可入库，实际消息必须有可靠 ID |
| 外部用户 | MongoDB `external_users`，唯一键 `(platform,user_id)` | `entity_type=user`，与登录账号 auth_users、采集授权账号隔离。source_id 为 telegram:user:{user_id}，uuid 沿用用户笔记 |
| 成员关系 | MongoDB `conversation_members`，唯一键 `(platform,conversation_id,user_id)` | 辅助集合，不注册新实体。与用户、会话资料允许乱序到达，不复制头像、简介和全量 ID 数组 |
| 文件及引用 | MongoDB `files`、`file_references`、`file_sync_heads` | 扫描可登记描述并按已验证回执恢复文件关联。文件库以当前有效引用组解析业务位置，归档绑定规则见第 5.4 节 |
| 会话内用户资料依据 | MongoDB `message_user_sources`，按 `(platform,conversation_id,user_id)` 匹配 | 记录名单或指定刷新核实的字段和来源绑定。只有发言证据时从可见消息取快照，不跨群拼接受限资料 |
| 本地撤回 | MongoDB `message_withdrawals`，按消息 UUID 去重 | 记录会话、操作人和时间，清除待重放的对应正文，与 ES 删除标记共同阻止旧记录恢复 |
| 同步与修复 | 消息用 `message_accounts / message_sources / message_sync`，文件任务复用 `file_jobs` | 分别持有账号租约、来源、业务进度及文件任务。文件失败不回退消息页，不新增业务实体 |
| 分页快照 | MongoDB `message_windows` 的随机句柄与 ES PIT | 存用户、授权和条件摘要、ES 快照标识、至多 200 个页位置及过期时间，不缓存消息正文。120 秒滑动过期 |
| 修订历史 | MongoDB `message_history`，按消息 UUID、来源绑定、旧时钟及内容版本、新时钟及摘要生成唯一键 | 保留期和会话范围均须明确，只保存经确认的实质替换前版本。只读取未过期且已确认的记录，预备记录不可读。历史不参与全文检索 |

- 平台展示名统一 Telegram，固定代码 telegram。两类 ES 文档均以 UTF-8 的 `md5("message:" + source_id)` 生成 uuid，作为 ES _id。外部用户按 `md5("user:" + platform_key + ":" + user_id)`。MD5 仅用于匹配已有标识规则。Telegram 原生数值 ID 对外使用十进制字符串。会话以 [Telethon 标记 ID](https://docs.telethon.dev/en/stable/concepts/chats-vs-channels.html) 为准，先识别 PeerChat 或 PeerChannel，再用 `utils.get_peer_id` 转换一次。数值 456 对应普通群 `-456`，超级群或广播频道 `-1000000000456`。后两者按 megagroup、broadcast 等标志区分。用户 ID 保留正值。前端不拼接、不转浮点数。
- **普通群固定一个采集账号。** [消息编号作用域](https://docs.telethon.dev/en/v2/concepts/messages.html#message-identifiers)在普通群随账号变化，在超级群和频道由会话共享。普通群首次绑定时记录持有账号的稳定 Telegram 用户 ID，校验通过才沿用现有 source_id。换账号时禁止自动续写或复用游标，需单独规划隔离迁移。超级群和频道首版也只设一个活动来源，切换时重新验权并重建同步进度，业务键保持稳定。普通群升级后保留旧标识，按迁移事件建立受控跳转。
- 仅当会话资料确实不存在、已绑定来源可读且有可见消息时，详情使用最近可见消息中的最小快照，标记 `profile_pending`，由后续获准采集补齐。资料已隐藏或已撤回时不降级。列表按会话去重，发言与回复只统计消息。
- 会话资料包括名称、类型、公开链接与用户名、可见性、认证标记、简介、平台人数、头像、话题和置顶来源键。`refresh` 可选 `refresh_pins` 核对至多 10 个置顶键，只有确认列表完整时才替换旧列表。管理人员可对已入库的可见置顶消息确认公告。`message_sources.announcement` 记录 UUID 和内容摘要，取消置顶或内容变化后不再按原公告展示。`linked_conversation_id` 及新增的 `migrated_from_conversation_id`、`migrated_to_conversation_id` 只展示已获准的关联会话，不自动跟进采集。创建时间未知则留空。
- 以 [Message](https://core.telegram.org/constructor/message) 的 `peer_id` 确定所在会话，`from_id` 区分个人、机器人、群或频道。按可见证据填 sender_type、sender_id、sender_name、sender_username。频道帖缺 from_id 时仅在频道发布身份明确时使用频道。`post_author` 只填 sender_signature，`via_bot_id` 记录代发机器人，`fwd_from` 记录转发来源。匿名管理员、署名和未解析用户名不生成个人档案。
- `id` 映射 message_id 和数值 sequence，`date` 保存为 UTC 发布时间，`edit_date` 用于版本判断。[回复头](https://core.telegram.org/constructor/messageReplyHeader) 的 reply_to_msg_id 配合 reply_to_peer_id 或当前会话构成 reply_to.source_id，reply_to_top_id 是话题或讨论线索。reply_to.source_id 只指向直接回复对象。thread_id、reply_root_id、quote、forward_origin 互相独立。仅确认无父时根为自身，缺父、循环、越权或未知时不猜测。实际写入后沿直接引用反向补算，每批最多扩展 16 层、2000 条。展示时仍核验从当前消息到根的路径。跨会话引用不得改变本条归属和排序。
- 文本、说明、链接、提及、行内自定义表情转成有序 content_blocks，按 [UTF-16 偏移](https://core.telegram.org/api/entities) 解析。图片、视频、音乐、语音、视频留言、文件、动画、贴纸保留类型和 media_id。按 DocumentAttribute 区分同属文档的语音、视频和贴纸。grouped_id 映射为 media_group_id，TG-6 按会话与 media_group_id 聚合展示相册，每条消息仍可定位。投票、联系人、位置、服务及未知类型提供安全摘要。reactions 使用对象数组，未知量保留空值。

**展示边界**　[消息投影](../csi-back/app/service/message.py)只向有权用户下发媒体类型、用途、文件名、MIME、大小和媒体版本标识。转发与机器人代发使用状态标签，话题、回复只解析同一可见会话内的目标。相册按会话和相册编号分组，逐条保留原消息锚点。视频留言、动图和贴纸使用受控附件预览。不支持的类型显示可读占位。自定义表情按 UTF-16 位置展示原文，不从 Telegram 自动加载外部表情。

### 3.2 映射、更新与资料合并

以下为持续有效的写入要求。现有 [ES 合并逻辑](../base_components/data_verify_storage/message_store.py)已实现严格映射、双时钟、冲突标记和已删除记录保护。[用户与关系合并](../csi-back/app/service/action/messaging.py)已使用字段子集、观察时间和乐观锁。TG-3 负责资料来源和成员轮次，TG-4 负责复查与明确撤回，TG-6 负责历史和保留期。

1. 保留 `message_v1` 和读写别名 `message`。发布前检查同名物理索引冲突，禁止依赖自动建索引。按角色校验必填、互斥字段和嵌套对象。显式定义 keyword 标识及枚举、long 顺序与计数、boolean 状态、date 时间、text 正文，名称和文件名带 keyword 子字段。原始内容不索引，未知平台扩展不动态展开。content_blocks 主要用于展示，按需仅存源数据。`media_resources` 已按 nested 映射，同一附件的多条件查询应在同一个 nested 子句内完成。跨旧索引查询逐字段验证 `field_caps`，避免对纯 keyword 强加 .keyword。
2. 消息按内容、互动、媒体、人工字段分区合并。以实际编辑或发布时间防止旧正文覆盖，首选平台事件版本，时点相同且内容冲突时记录冲突，不能比较时不覆盖。使用 ES 条件更新和冲突重读，禁用整文覆盖。content_hash 基于有序正文块和稳定附件标识的规范化 SHA-256，排除下载地址、统计、昵称和采集时间。启用历史的会话在 `prepare` 暂存旧版本，`commit` 核实 ES 落库时钟与摘要再开放读取。统计、文件归档、重复投递与冲突版本不生成修订。编辑后旧文件归档回调需核对 media_id 与内容版本。重点标记和人工评分不由爬虫重置。
3. 外部用户只写入经核实的字段子集，先合并再算 profile_hash。稀疏快照缺字段不清空，可靠的明确删除才清空。first_seen_at 取最早观察，last_seen_at 取最近观察，last_active_at 仅取有证据的实际行为时间。默认不采联系方式、生日、性别、在线状态和凭据。用户跨群共用稳定标识，展示受限资料须保留来源授权依据，无依据只展示当前会话可见快照。
4. 成员记录保留 role、status、joined_at、left_at、first_seen_at、last_seen_at、crawled_at。以有时间依据的成员事件或快照更新，内部同步状态保存最近有效事件时间和去重键。重新加入清除离开时间，重设角色和加入时间。有限名单缺席不代表退群。本轮视图只统计该轮有效的 `active` 关系，历史关系另列。已有 `(platform,conversation_id,status,user_id)` 索引。历史发言不证明当前在群。
5. 消息缺号、访问失败和账号退群均不推断删除。管理员可在 CSI 按版本明确撤回一条消息。ES 仅留标识、状态等必要字段，清空相关标注的选区原文与待重放正文，撤销公告和当前文件引用，使旧票据失效。操作不修改 Telegram，保留可能仍有其他有效引用的私有对象。撤回还会增加来源的 `visibility_revision`、使旧阅读窗口失效并清除该消息修订。历史到期只删除旧版本。游离文件的物理处置沿用文件库规则。

## 4. Telegram 平台、采集器与专用行动节点

**职责划分**　平台、账号、授权和反馈沿用现有实现。Telegram 差异集中在采集器、专用节点和消息数据处理。CSI 只处理本系统的状态及数据，目标解析、历史分页、身份核实、名单和附件均由采集器执行。

### 4.1 注册与发布

- 平台初始化复用 PlatformModel 和平台创建校验，名称 Telegram，URL `https://telegram.org/`，类型 message，spider_name 为 telegram，分类沿用现有字典。按名称和规范化 URL 预检，已有同一平台则复用，冲突列清单后处理。沿用 [generate_id](../csi-back/app/utils/id_lib.py) 和原平台 ID，不手写另一种哈希。sections 不枚举群组。更新平台管理的筛选、创建、编辑和移动端选项。
- 沿用现有注册方式。站点清单 `id=telegram`，制品 `collector_telegram`，与平台 `spider_name=telegram` 精确匹配。平台模型目前没有对该字段设唯一约束，发布前检查有效平台匹配数为 1，缺失或重名时指出冲突。不同环境不硬编码平台数据库 ID，也无需新建注册表。
- 使用 [feedback_site](../csi-back/app/service/action/account/service.py) 的直接采集路径。`providers` 注册、托管 `identity_id` 或托管会话密文会使该路径不可用。三项凭据均放在账号组，业务侧核实的 Telegram 用户 ID 独立保存在同步状态中。停用采集器时关闭新派发并停止在途任务，不自动清空平台凭据。
- 保留[双文件站点包](../csi-collectors/telegram)和[包外合成样例](../csi-collectors/samples/telegram.json)。沿用上传、源码比对、静态校验、离线试跑、版本发布流程。审核运行时不取真实凭据、不连接外网，按相同的转换逻辑处理合成响应。
- 采用清单协议 `1.4`，首个使用者为 Python 消息站点，主输出 `{"type":"message","schema_version":"1.0"}`，关联记录走第 5.2 节封装。保留 `capabilities=["default"]`，令 `crawler_type="default"`，用独立的 `telegram_mode` 选择业务模式。现有清单仅支持 default 和 keyword，直接把 history 等设为能力会被拒绝。显式约定新协议对 `domains` 的校验，MTProto 数据中心连接不能靠网页域名列表约束。原 1.0–1.3 契约不变。
- 审核和执行使用同一[组件运行镜像](../csi-component-runtime/Dockerfile)，通过 `/opt/csi/telegram-libs` 隔离 Telegram 依赖。沿用第 2.1 节已锁定版本。若确需新增依赖，先按项目规则确认，再完成隔离构建和第 10 节的环境锁对比。
- [采集入口](../base_components_sdk/csi_base_component_sdk/collector/main.py) 在站点线程调用同步 `collect(ctx)`。保留入口，每批在该线程内用同一个事件循环执行连接、核验、读取和断开。可按有界页将异步结果交给同步生成器，不逐请求创建事件循环。仅在联网分支初始化客户端。显式设连接与调用超时、限制重连和自动睡眠，轮询首版关闭主动更新接收。取消、失败及生成器关闭时在 `finally` 断开。
- MTProto 不经过 `ctx.get/post_json`。在执行器中按现有出口要求显式配置 [Telethon 代理](https://docs.telethon.dev/en/stable/basic/signing-in.html)，验证目标数据中心、媒体数据中心、超时和断网行为。HTTP 网页可达不足以证明 MTProto 可用。连接测试失败时报告具体原因，不自动改走直连。

### 4.2 节点落地

**独立节点，复用执行器。** 已由 [sync_telegram_node](../csi-back/app/service/action/telegram.py) 注册内置节点 `telegram.collect`，类型 `crawler`，执行驱动 `component.run`。使用独立参数和端口，沿用内部 COLLECTOR_COMPONENT_ID 和 ComponentRun。专用节点身份从节点定义及冻结计划读取。调度与重试仍由 CSI 管理。账号模块只响应授权操作，不自行创建行动。

| 改造位置 | 现有约束与升级要求 |
|---|---|
| [节点定义](../csi-back/app/models/action/node.py)、[资源接口](../csi-back/app/api/v1/endpoints/action/resource.py)、[编译器](../csi-back/app/service/action/compiler.py) | 提供幂等注册与版本迁移脚本，保留历史 definition_id。专用节点只冻结 telegram 一项及版本、摘要、依赖环境和能力。通用节点从目录、平台选择器和模板校验排除该项。资源接口按节点身份单列展示和统计，避免前缀归并 |
| [站点选择](../csi-back/app/service/component/catalog.py)、[派发](../csi-back/app/service/node_executors/component.py)、[本地领取](../csi-back/app/api/v1/endpoints/action/local.py) | 绑定输入后重新核验资源、允许的目标和固定站点。专用分支不接收任意 platforms、headers、cookies 或 URL。运行、重试、克隆和恢复都校验冻结身份，已撤销的授权始终阻断 |
| [SDK 初始化](../csi-back/app/api/v1/endpoints/action/sdk.py)、[运行服务](../csi-component-runtime/component_runtime/runtime.py)、[审核](../csi-component-runtime/component_runtime/review.py) | 保留现有组件 ID、单站点发布快照、账号授权、心跳、取消、Reference 关流和制品核验。扩展消息样例和输出校验，逐项核对专用节点、派发、重试及恢复传参 |
| PC 和移动蓝图 | 现有 [GenericNode](../csi-front/src/components/action/nodes/GenericNode.vue) 与[移动字段表单](../csi-front/src/components/action/mobile/MobileBlueprintNodeFields.vue)复用 Telegram 表单。[运行中心](../csi-front/src/views/action/RuntimeCenter.vue)已有核验、请求和采集统计。扩展时 PC 分组预览范围和预算，移动端分步选择会话、内容与预算，提交前显示预计输出 |

#### 已上线的表单与端口契约

| 输入 | 规则 |
|---|---|
| 固定运行参数 | 服务端写入 `platforms=["telegram"]`、`crawler_type="default"`。配置、冻结快照和最终输入必须一致。离线审核沿用审核运行标志，不允许业务参数伪造离线状态 |
| account_id | 通过现有账号选择器取一个可用账号。冻结账号引用及授权、凭据版本，不在蓝图中保存字段值，不自动换号 |
| account_target / account_operation | 固定为 `telegram` / `use_credentials`。过滤掉仅有 `report_status` 的选项，离线样例不绑定真人账号 |
| telegram_mode | `verify` 核实当前普通用户和可选公开目标，`history` 回补，`incremental` 追新，`recheck` 复查已入库消息，`members` 刷新可见名单，`refresh` 更新会话或指定已知用户，`media_backfill` 补采指定范围的附件或头像。一轮一种模式 |
| conversation_id | 除 verify 外，要求一个已确认的带符号十进制字符串。通过专用参数传入，目标按会话拆分。必要时附已知公开用户名作解析提示。不得覆盖账号目标或使用邀请链接自动入群 |
| 时间与起点 | history 必填起止时间或显式选择全部获准可见历史，采用 UTC 左闭右开区间。incremental 选择衔接已建基线或明确从现在开始。缺少基线时禁止静默跳过历史 |
| 范围 | 默认附带最小会话和可见发送者信息。`members` 通过 `member_filter=all / admins` 选择可见名单或管理员。`refresh` 最多指定 50 个 `user_ids`，未指定时刷新会话，可选 `refresh_pins` 核对多条置顶。历史和追新只采集附件元数据 |
| 预算与恢复 | `max_messages` 为 1–500，默认 500。`max_members` 为 1–200，默认 200。`max_runtime_seconds` 为 10–300 秒，默认 60 秒。进度由系统保存，不接受手填游标。独立补采的预算、重试及范围见下表 |
| 输出 | 只允许正式行动，禁止上游输入和蓝图调试。`verify` 和 `media_backfill` 不连接下游，其余五种写入模式必须且只能直连一个独立的最终实体存储节点。不能在中间串接现有媒体处理器、任意导出或模型节点。站点审核使用独立离线样例 |

#### 媒体补采和旧消息复查（已上线）

| 模式 | 目标与范围 | 输出与进度 |
|---|---|---|
| TG-1～TG-3 `media_backfill` 媒体补采 | 每次一个已绑定会话。手动按明确消息 ID 列表或 UTC 时间窗选取当前引用，周期执行按下文限定范围，还可单选会话头像或有同群来源依据的用户头像。允许按类型、角色和失败原因缩小范围 | **无上下游**，只通过 SDK 领取和确认文件任务。使用账号租约，不发业务页，不调消息 `stage / prepare / commit`，不推进 `message_sync`。任务与重试进度归 `file_jobs` |
| TG-4 `recheck` 消息复查 | 每次一个会话，选择已入库的消息 ID、明确时间窗或最近 N 条之一。独立预算，不自动扩大到整群 | 仍直连独立最终实体存储。复用消息分项协议，在独立复查范围内记录进度。不得覆盖历史、追新、名单或补采进度 |

首批下载统一走补采模式。历史和追新的媒体部分继续只产出描述。运维可先手动执行补采，后续为同一会话配置独立的周期补采，按新发现的引用和到期重试选取，避免漏掉刚回补的旧消息。周期模式须明确选择，设置会话、起始范围、批次预算和结束条件，复用现有行动计划。文件库扫描只发现位置，不登录平台或派发行动。

| 媒体表单项 | 默认值与校验 |
|---|---|
| 下载开关与类型 | 老蓝图默认为关。新建补采显式启用并勾选类型。附件和头像分开选，纯链接不入队。无有效范围、选项为空或超出授权时拒绝执行 |
| 选择与去重 | 默认只选 `metadata_only`，可选择到期的可重试失败。跳过已核验且版本一致的文件。缺失或损坏进入修复，不提供强制覆盖原键的开关 |
| 单文件、总量、数量 | `media_file_mb` 默认 20，范围 1～64 MiB。`media_total_mb` 默认 50，范围 1～256 MiB。`media_limit` 默认 5，范围 1～20 个位置。按实际读取字节计入预算，重试同样计入。未知大小也需逐块限额。配置不得突破服务端配额 |
| 并发、重试、时长 | 初始并发 1、每项最多追加重试 1 次，复用 10～300 秒运行预算，预留断开与提交时间。超时或总量耗尽时保留待处理位置，下一轮继续，不记成平台拒绝 |

`media_enabled` 需显式开启，`media_dry_run` 默认为真。`media_ids` 接受最多 100 个正整数字符串。它与起止时间、`media_avatar`、`media_user_ids` 四选一。用户头像最多指定 20 个用户 ID，下载前重验当前成员可见性和头像 ID。`media_periodic` 默认关闭，周期执行要求完整时间窗。`media_types` 为必选项，头像限图片。`media_retry` 可附加到期的网络、引用或存储失败，`media_reasons` 限定重试原因，`media_retries` 控制单项追加重试 0 或 1 次。

**复查参数**　`recheck_ids`（最多 500 个正整数 ID 字符串）、`recheck_recent`（最近 1～5000 条）、`start_time` 与 `end_time`（UTC 左闭右开）三选一。只查当前绑定会话已入库且未撤回的消息，禁止隐式全量。单轮上限由 `max_messages` 和运行时长共同控制。按时间窗或最近条数复查时，选中的集合可能随入库变化。固定测试范围要用指定 ID。

**执行契约**　[批次运行器](../base_components_sdk/csi_base_component_sdk/messaging.py)与[队列校验](../base_components_sdk/csi_base_component_sdk/collector/main.py)分开处理身份核验、文件补采和五种入库模式。后端按冻结范围分配候选 ID，采集器经 SDK 取得候选，每次向平台核对至多 100 个。旧蓝图保留启用状态、端口、历史快照及默认值。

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
3. **核验身份。** 用 `StringSession` 构造 [TelegramClient](https://docs.telethon.dev/en/stable/modules/client.html)，显式 `connect()`、`is_user_authorized()`、`get_me()`，拒绝机器人。禁止在工作进程中调用交互式 `start()` 或自动登录。初次核验建议由持有人执行，在已有运行查看权限内只展示脱敏结果。采集器通过 SDK 将实测用户 ID 和凭据版本记入该账号的同步状态，后续每批比对。重复 verify 不得覆盖已记录的不同身份。身份不同则中止，不推进进度或覆盖用户。
4. **解析目标。** [Telethon 实体解析](https://docs.telethon.dev/en/stable/concepts/entities.html) 可能需要账号特有的访问参数。不能假定从字符串恢复后按裸 ID 即可读取私有频道。按当前账号从可见对话或已知公开用户名解析，复核规范 ID 和类型后读取。限定解析预算，不持久化无关对话列表，不跨账号重用访问参数。找不到时单独报告目标不可解析。
5. **同一账号串行。** 现有 [exchange_batch](../csi-back/app/service/action/messaging.py) 在 `open` 时对 `message_accounts` 原子领取 480 秒租约，覆盖 420 秒的运行超时上限。`close` 按本轮运行身份释放，异常退出保留到期缓冲。身份核验和来源绑定复用现有账号使用权。不要将同一会话复制到多个档案并行使用。
6. **退出与轮换。** 每页检查取消及预算，在业务页暂存时复核授权，停止新读取后关闭连接。正常结束只断开，保留已授权会话。发生会话变更或失效时由持有人替换凭据并重新核验，首版不增加自动回写明文会话的接口。

### 4.5 历史回补、追新与可靠恢复

进度和待确认页存于 MongoDB `message_sync`。范围摘要包括协议、CSI 账号、会话和模式，按模式追加历史时间窗、名单范围、指定用户及置顶刷新选项，或指定复查 ID、最近条数及复查时间窗，排除行动 ID 和单轮预算。`message_accounts` 记录实测用户身份，`message_sources` 校验会话来源。凭据轮换后重新发起行动，只有核实同一身份、目标和范围才允许接续。提交时点见第 5.2 节。

| 阶段 | 读取和提交规则 |
|---|---|
| 建立起点 | 全部可见历史的首批取得上界 H，**整页入库确认后**才允许 `incremental_start=baseline` 使用该 H。空会话确认后用 0。指定时间窗的历史任务不提供共享基线。也可显式选 `now`，首次只记录当时的最新边界，不回填旧消息。历史与增量分开配置，先完成首批再启用追新，同账号串行 |
| 回补历史 | [采集器](../csi-collectors/telegram/collector.py)调用 `get_messages` 从新到旧读取。首批含 H，后续 `offset_id=before` 排除上一批最小已接收 ID。起止时间再次本地校验，同秒按数值 ID 分页。到达下界或正常耗尽标记“本范围可见历史已读完”，另记最早可见时间和已知限制。空响应异常、超时和权限拒绝不能视作正常耗尽 |
| 增量追新 | 固定已完成边界 L 与本轮最新可见 H₂。用 `min_id=L` 读取大于 L 的记录，首批含 H₂，后续保持上界并倒序翻页。新到的更大 ID 留给下一轮。整段 `(L,H₂]` 处理完才将已完成边界推进到 H₂，预算耗尽仅保存区间和页内进度。拒绝用首批最大 ID 直接越过中间积压 |
| 复查与缺口 | [复查窗口](../csi-back/app/service/action/message_progress.py)按范围独立保存 `round / high / before / checked / gaps / done`。只推进已核对的连续前缀，超预算下次接续，完成后再执行会另起一轮。按编辑时间、摘要和观察时间合并正文、媒体及互动。平台未返回的已选 ID 记缺口，编号不连续不等于缺口。两种情况均不判删除 |
| 断点与回执 | 每个范围维护一个已提交游标和一页 `pending`。先持久保存裁剪载荷、页键、版本、候选边界和分项回执。所有分项确认后原子更新游标，不能用已读取数量替代已入库数量。重启优先重放缺项，无需重新请求已持久页。运行中心分别显示已接收、已入库、待处理、上次成功和当前原因。等待达到 600 秒标为长期未确认。同范围最近回执来自其他行动时单独提示 |

**断点示例**　历史起点 106，第一页拿到 106、105、104，持久保存后下页以 104 为排他边界。期间收到 107～112。若增量本轮只能保存 112、111、110，下一轮继续取 `106 < id < 110`。109～107 确认后才将 L 更新为 112。新增的 113 留待下一区间。即便历史还在补 103 及以前的记录，两条进度也互不覆盖。

**实时事件作为后续增强。** 追新复用已有的行动计划机制，当前测试群和频道均未启用计划。未来如需低延迟，在采集器侧评估长连接和 [Telegram 更新机制](https://core.telegram.org/api/updates)，验证与分页任务的互斥和差量恢复。更新事件进度与业务回执分开，不在后端或调度进程启用 Telegram 客户端。仅能明确归属的删除事件才触发删除。

### 4.6 成员名单与用户资料

- **普通群**读取 full_chat.participants 中明确列出的关系，以 participant.user_id 匹配 users。返回受限构造或仅能看到自身时标明范围。**超级群和频道**先读取 can_view_participants、participants_hidden 等能力信号，按已获准范围使用 [iter_participants](https://docs.telethon.dev/en/stable/modules/client.html#telethon.client.chats.ChatMethods.iter_participants) 或显式 `channels.getParticipants` 分页。隐藏名单、需要管理员权限或没有访问权时保留原因。禁止利用搜索拆分、账号轮换等方式试图补齐不可见名单。
- **分页与变化**　按 `member_filter=all / admins` 分别保存 `message_sync` 进度。按原始参与者条数推进 `offset`，成员关系的 `scans.all` 和 `scans.admins` 各自记录最近观察的 `cursor.scan`。同一用户的重叠记录只计一次。距上次确认不足 6 小时且权限未变时允许续读，超时、名单受限或重复无进展时重新起轮。普通群名单版本变化时从头读取。两种名单互不覆盖。
- **证据与合并**　仅明确的参与者对象形成关系，按构造区分群主、管理员、普通成员、受限及已离开，禁言不等于退群。角色或时间未知留空。消息页附带 users 需先按实际发送者和获准成员筛选。优先批量复用已有资料，指定刷新只解析同一会话可验证的用户，遇到最小化 User、注销账号或无可用 Peer 时保留已知信息和缺失原因。禁止遍历号码、猜测 ID 或为每条消息额外请求完整用户。
- **覆盖度**　按会话和名单范围保存 `not_requested / running / partial / restricted / complete / failed`、最近一次观察时间、原因和本轮唯一可见人数。关系行保存内部最近观察轮次，更新以成员关系和观察轮次为准，上一轮汇总与本轮进度分开显示。只有来源明确给出完整名单才用 complete。分页结束、与平台人数碰巧相同都不足以证明完整。失败不冲掉上次成功快照，缺席不改退群状态。按观察轮次区分本轮可见和过去已确认，计数不累加历次名单。

### 4.7 异常与调度

- 收到 [FloodWaitError](https://docs.telethon.dev/en/stable/concepts/errors.html) 时通过 SDK 上报等待秒数，保存最近安全进度、断开并结束本轮。后端按现有机制保留较晚的等待截止时间。调度可跳过冷却节点，已经结束的行动由下轮计划或显式续跑恢复。`ctx.get_credentials()` 遇可重试等待会循环检查取消，执行前应先排查冷却，避免长时间占用执行槽。MTProto 调用的频率、计数和重试由采集器控制，现有 SDK 的 HTTP 统计不覆盖它们。
- 账号异常、目标受限、存储失败分开处理。在页边界或开始下载前通过 `ctx.raise_if_cancelled()` 检查取消，并在 SDK 批次操作中复核任务与授权，暂停时不取新页，取消或撤权时停止新请求并断开。已取得的凭据不能远程收回，必要时终止 Telegram 设备会话。账号停用不等于删除已入库数据，展示与清理由第 8 节的权限和保留策略决定。

### 4.8 平台异常、SDK 反馈与告警恢复

**统一走现有上报接口。** 采集器识别平台事实，由 SDK 生成事件编号和时间，调用 [report_account_status](../csi-back/app/service/action/account/runtime.py)。后端按运行身份和顺序去重，应用[状态更新](../csi-back/app/service/action/account/scheduler.py)，由[账号告警源](../csi-back/app/service/action/account/alerts.py)处理观测和恢复。相同事实只报一次，不能同时生成第二条账号告警。

**现有映射**　[采集器](../csi-collectors/telegram/collector.py)对明确的会话失效、账号停用、限流、[账号冻结](https://core.telegram.org/api/auth)、[人工验证要求](https://core.telegram.org/method/invokeWithReCaptcha)和固定代理连接故障使用以下通用反馈。仅单群受限、普通超时和未知错误不推断站点整体失效。`denied` 保留为通用契约，本次采集器没有以单群拒绝触发它。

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
- **故障定位**　[运行中心](../csi-front/src/views/action/RuntimeCenter.vue)按同步范围显示异常、待确认时长、最近成功时间及当前回执。超过 10 分钟仍有分项待确认时检查存储节点和原页回执，保留原始进度，只重放缺项。不可恢复时保留现场供人工定位。每个同步范围的 `receipt_samples` 随进度原子追加最近 30 次确认，显示条数、分项数、未返回、被抑制、受限及待确认耗时，重放不重复计入。旧进度不补造样本。附件按第 5.4 节单独恢复。

### 5.3 逐组件适配矩阵（含后续目标）

| 组件 | 变更或显式兼容策略 | 必测 |
|---|---|---|
| [data_verify_storage](../base_components/data_verify_storage) | 保留现有严格映射、分项校验、局部合并与回执。普通消息不等待媒体，独立补采不调用此组件 | 同批混合、无 URL、纯贴纸、同 ID 不同群、局部失败、重投与人工字段保留 |
| [media_processor](../base_components/media_processor/processor.py) | 继续统一处理 HTTP 正文媒体、封面、附件，明确拒绝消息协议。复用摘要、大小限制和登记逻辑时放在 SDK 或文件库，不要求该组件登录 Telegram | 普通三类数据结果不变，消息无法误入，旧配置和制品可用 |
| [html_analyze](../base_components/html_analyze/main.py) | 只分析正文，Telegram 图不连接此组件。消息文本不作为 HTML 解析 | 带尖括号文本、JSON、空正文、旧 HTML 净化 |
| [content_embedding](../base_components/content_embedding/main.py) | 在取正文和调用模型前检查实体、来源及策略。Telegram 默认禁用，其他获准消息仅对非空可用正文处理。禁止将策略跳过伪装为已向量化 | 空文本、会话和成员不外发，重跑不反复排队，旧站点不变 |
| [data_storage](../base_components/data_storage/main.py) | 通用读写沿用现有行为。Mongo 普通 insert 与 ES 全文覆盖不能代替专用合并。限制对受保护索引、集合、别名及导出的直接访问 | 过滤别名、通配符、未授权队列及导出绕行。通用三类内容读写回归 |
| [conditions_constructor](../base_components/conditions_constructor) | 在节点选项及使用条件的查询端增加消息角色、会话、发送者、时间和类型白名单，不把用户条件直接拼成任意查询 | 多条件组合、旧条件序列化、非法字段拦截 |
| [str_list_constructor](../base_components/str_list_constructor) | 复用字符串列表传递目标和已知 ID，业务校验交给节点。保留负号、长 ID 和字符串精度 | 去空、去重、模板绑定、大整数、跨授权目标 |
| [snapshot](../base_components/snapshot) 及原生节点 | snapshot 目录不在当前七个带 manifest 的组件内。消息不生成网页快照。调试输出只显示脱敏计数，实体分析节点先做策略校验 | 不发布额外组件，不把下载链接或消息送入网页还原、调试或模型 |

<a id="archive"></a>

### 5.4 私有媒体归档与独立回执（消息、会话头像和会话内用户头像）

**边界**　沿用[文件管理方案](unified-file-management-development-plan.md)的文件主档、引用、同步头、作业和受控读取。新模式从已提交的业务记录开始。只从活动引用组生成候选，扫描落后时先对指定来源做有界提取。待确认消息页不能用作下载依据。重放消息页不重放文件请求。

#### 来源与版本

| 来源 | 复用的业务定位 | 关联校验 |
|---|---|---|
| 实际消息 | `owner_type=message`、消息 UUID、`attachments`、`media_resources`、原位置如 `[0]`、`role=attachment` | 核对来源会话、消息 ID、`media_id` 和类型。每个相册成员独立定位，纯链接无附件时跳过 |
| 会话头像 | `owner_type=message`、会话资料 UUID、`attachments`、`media_resources`、原位置、`role=avatar` | 只匹配当前会话头像 ID。单独选择头像，消息日期范围不隐式包含头像 |
| 外部用户头像 | `owner_type=user`、[来源适配器](../csi-back/app/service/files/sources.py)编码的原记录主键、`profile`、`avatar` | 核对 Telegram 用户 ID、当前头像及可见会话依据。保留既有 MongoDB 主键编码，不能把 Telegram 用户 ID 当文件主键。无来源依据不下发 |

- **业务版本**　`data_version=1` 表示结构版本。现有 ES 严格映射有 `content_hash`、`content_clock`、`observation_clock`，没有文件方案示意的 `content_version`。TG-1 从已持久化记录的 `content_hash + content_clock` 派生消息版本校验值，不要求向 ES 添加同义字段。头像用稳定归属、角色和当前头像 ID 派生。互动数、最近采集时间和文件状态不作为媒体变更依据。缺少足够版本证据时先复查，禁止用固定值兜底。
- **引用版本**　沿用[来源层](../csi-back/app/service/files/extract.py)的 `owner_version` 和 `file_sync_heads.set_id`。二者分别表示来源层版本和当前引用组，不能拿业务版本直接代替。将所需时钟及摘要加入服务端只读投影，保持现有来源层摘要规则。若页面传版本，统一[消息投影](../csi-back/app/service/message.py)、[业务位置解析](../csi-back/app/service/files/reading.py)和[前端解析](../csi-front/src/composables/useManagedFiles.js)的校验值，兼容未传版本的旧页面。无论客户端是否传版本，提交和读取都重查权威来源。
- **幂等范围**　以来源绑定、归属键、业务版本、层、字段、位置、角色和 `media_id` 定位一个逻辑任务。冻结当时的引用组和来源指纹，执行尝试与上传新键另记。按同一逻辑键重试只允许一条有效关联。相同字节可以对应多个来源，读取始终逐条鉴权。首批不跨账号或授权范围复用私有文件。
- **竞争处理**　上传前和提交时分别核对来源。编辑、更换、移除或撤权后，旧回执不能替换新引用。仅改正文且附件仍相同时，由新版本复核身份和摘要后复用已验证对象。版本冲突未解决前停止绑定。部分响应缺失头像或附件时不清空旧值，有明确移除依据时才撤下引用。

#### 组件接口与存储策略

1. 在[节点编译](../csi-back/app/service/action/telegram.py)、[文件能力冻结与续签](../csi-back/app/service/files/graph.py)、[SDK 初始化](../csi-back/app/api/v1/endpoints/action/sdk.py)和[客户端](../base_components_sdk/csi_base_component_sdk/backend_client.py)同步增加受限补采能力。校验 `telegram.collect`、实际冻结站点 `collector_telegram`、制品摘要、环境、账号与来源、模式及运行尝试。通用采集器共用组件 ID，仅匹配组件 ID 不足以放行。新旧能力协商失败时，普通消息仍可入库，显式补采在联网前报告不可用。
2. 复用 `csi.files.v1`、请求键和[登记框架](../csi-back/app/service/files/ingest.py)。[补采服务](../csi-back/app/service/files/telegram_media.py)为 `files/candidates`、`files/resolve`、`files/upload`、`files/register`、`files/status`、`files/receipts` 提供受限分支。预演只授权候选和回执。正式写入还要求 `FILES_TELEGRAM_MEDIA=true`，且文件能力清单中的 `telegram_media` 与站点摘要一致。消息和普通文件的两套 `prepare / commit` 均不接受补采回执。
3. 补采沿用 `open → identity → close` 的账号互斥和身份核验。为仅文件模式分离租约逻辑，在创建 `message_sync` 范围之前分支。补采必须已有对应的 `message_sources`，不能顺便绑定新会话。SDK 按冻结范围返回任务句柄、必要定位和预算，不接受站点提交任意来源、目标桶或对象键。关闭、超时及撤权停止后续领取。
4. 在[存储策略](../csi-back/app/service/files/policy.py)和[私有写入与读取](../csi-back/app/service/files/storage.py)支持 `collected_private` 域，复用现有私有桶，独立前缀为 `files-private/telegram/`。同步调整 `object_args`、目录登记、读取、派生、盘点和对账的允许范围。保留个人上传归属及配额规则，禁止回退到旧公开桶。不能直接沿用仅支持旧桶前缀的普通媒体写入。
5. SDK 获取短时、单对象的写入能力，按文件意图向指定私有位置上传。按当前 RustFS 兼容模式，数据库独占意图、随机分配新键、写前查空、写后核对大小并完整回读 SHA-256。存储端不提供原子首次创建保证。遇到已有键、授权异常或完整性不符时停止，禁止覆盖。重试先查原意图和回执。SDK 用句柄和上传编号向 CSI 的文件接口单次流式传输字节，服务端仅写入已分配的新键。控制请求传递句柄、实际大小、摘要和固定状态。不得将二进制、凭据、存储签名、原始 RPC、`access_hash` 或 `file_reference` 放入消息、任务日志或 Reference。
6. 文件侧完成核验后登记 `files`，按当前引用组、指纹和位置条件更新 `file_references`。以可复核的上传意图和归档回执关联对象定位与 `file_id`，不把下载 URL 写回 ES。引用仍需通过[当前层检查](../csi-back/app/service/files/sources.py)和[对象定位检查](../csi-back/app/service/files/reader.py)。确认引用可解析后才记归档成功。提取与归档结果分开管理，不能只修改页面或临时填入 `file_id`。

**复扫要求**　现有[目录构建](../csi-back/app/service/files/catalog.py)按存储位置匹配对象，只有 `media_id` 时无法从 URL 重建文件绑定。登记提交、扫描重建和读取时共用[来源与回执校验](../csi-back/app/service/files/telegram_links.py)。已确认的私有定位和校验依据随有效引用持久保存，不依赖有到期时间的临时任务。重建引用组时先复核旧绑定，再整体切换同步头。并发发现同步头或源版本变化时放弃旧写入，重读后再判断。不得让先启动的扫描用旧描述覆盖稍后完成的归档。

#### 状态、失败恢复与存量补采

沿用[文件归档状态](../csi-back/app/schemas/files.py)。任务的执行状态和失败原因存在文件作业内，文件本体的可用性与引用的归档状态分别查询。

| 场景 | 状态及恢复动作 |
|---|---|
| 尚未选中或仅保存描述 | `metadata_only`。没有文件实体，不算缺失对象，也不标记游离 |
| 已领取或预算用尽 | 领取后标为 `pending`，在文件作业中记录租约和断点。未开始项保留原状态和资格。预算耗尽可续跑，不能静默丢弃 |
| 引用过期、原件变更、无权或超限 | 临时引用失效时仅由采集器按原身份限次重读并核对同一附件。已过期记 `expired`，无权、受保护或限时内容记 `restricted`，超限或来源已变记 `skipped` 并区分原因。旧版本结果不能改写新版本 |
| 网络异常或摘要不符 | `failed` 并区分是否可重试。完整性异常隔离对象，禁止预览。等待、取消、账号失效遵循第 4.7～4.8 节 |
| 已上传但确认响应丢失 | 先按请求键查询回执及对象。已核验则继续登记或关联，未核验保持不可见。已确认的重复请求返回相同结果，禁止盲目重复下载 |
| 已完成归档 | `archived` 且 `file_id` 可按当前引用解析。若对象后续缺失或损坏，停止读取，进入核对和修复 |
| 复扫、换版或撤回 | [增量扫描](../csi-back/app/service/files/periodic.py)和[对账](../csi-back/app/service/files/migration.py)按来源版本和回执恢复有效绑定。同一版本重扫不退回仅元数据，旧组失效后不得继续可读。无主私有对象独立列入维护统计，不进入通用游离文件浏览，不自动物理删除 |

**首批存量步骤**　先只读列出测试频道当前有效位置、角色、类型、版本及历史游标。按消息 456～460 和频道头像分别预演，合计应识别 4 个附件和 1 个头像，排除纯链接。确认目标仍可见且允许下载后分批执行。核对文件完整性、有效引用、反向定位及权限。再重跑相同范围、做一次增量复扫和一次完整对账，比较补采前后的正文、回复、排序、历史回执及游标。不得清索引、重新回补历史或批量重写旧链接。

## 6. 后端接口与检索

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

命中结果中，`uuid` 代表该条会话资料或消息，`conversation_id` 为带符号的字符串。前端使用消息自身的 `uuid` 作定位锚点。会话名称在 `title`，类型在 `section`，摘要在 `clean_content`，另有 `author_name`、`sender_type`、`member_count`、`message_type` 等。未知的 NSFW 和 AIGC 判定保留空值。传 `conversation_visibility=public` 或 `private` 时，只在有可见会话资料支持的范围中筛选，不推断资料缺失的会话。话题和置顶使用会话内接口。

### 6.2 会话详情与消息流

[路由](../csi-back/app/api/v1/endpoints/message.py)复用[消息服务](../csi-back/app/service/message.py)做范围校验、字段裁剪和查询。下表中 `{cid}` 为带符号的会话 ID，`telegram` 为现有平台路径。

| 方法与路径 | 已上线行为 |
|---|---|
| `GET /message/conversations/telegram/{cid}` | 可见资料、置顶摘要、人工确认的公告、获准关联会话、消息与发送者统计。仅缺少物理资料时可返回 `profile_pending` 快照，此时禁用依赖正式资料的操作 |
| `GET /message/conversations/telegram/{cid}/stream` | 默认最近 50 条，`limit` 为 1–100。定位或翻页传 `anchor / before / after` 之一，可用消息 UUID 或本会话消息来源键。可传 `keyword / sender / message_type / start / end / media`，时间左闭右开。`topic` 传同一会话可见话题消息的 UUID，返回话题起点和相关消息。`pinned=true` 仅保留当前可见资料中已核实的置顶。可传 `snapshot`。返回 `items / anchor_uuid / has_older / has_newer` |
| `GET /message/detail/{uuid}` | 返回 `uuid / conversation_id / record_type`，供通用引用解析链接 |
| `GET /message/{uuid}/replies` | 含当前消息的上游链最多 16 条，直接回复按 `page` 每页 40 条。按根取至多 200 条讨论候选并复核路径。返回 `root_uuid / chain / replies / discussion / incomplete / reason / truncated`，隐藏、跨群或缺失统一提示不可用 |
| `GET /message/conversations/telegram/{cid}/members` | `scope=all` 普通名单或 `admins` 管理员，`period=current` 本轮或 `history` 历史关系（默认）。支持 `role / keyword / page`，按姓名、用户名或完整 ID 查找，每页 40 条。返回覆盖度、原因、最近成功轮次、最近完成轮次的汇总与历史关系总量。人数未知时返回空值 |
| `GET /message/conversations/telegram/{cid}/users/{uid}` | [资料服务](../csi-back/app/service/message_people.py)只使用同群可验证字段和可见发送者快照。可读头像另用 `GET /message/conversations/telegram/{cid}/users/{uid}/avatar` 取私有缩略图 |
| `PUT /message/{uuid}/decision` | [本地管理](../csi-back/app/service/message_moderation.py)要求 `operation:content:message:update`。传入 `action`（`announce`、`unannounce` 或 `withdraw`）、`message_id` 和所见版本 `version`（优先编辑时间，其次发布时间）。公告只针对已入库的置顶消息，撤回仅影响 CSI |
| `PUT /message/{uuid}/highlight` | 按 UUID 设置会话或消息的重点标记，使用现有重点目标更新权限 |
| `GET /message/{uuid}/history` | 要求时间线读取和当前消息来源权限。返回 `enabled / retention_days / items / more`，每页 20 条。无媒体权时省略附件描述。关闭时返回空列表和关闭状态 |
| `POST /message/snapshots/close?snapshot={句柄}` | 仅创建者可提前回收，结束读取时释放窗口。只返回操作结果 |

**定位与分页。** 消息流按 `publish_at / sequence / source_id` 升序展示。首次倒序读取，锚点向两侧读取并补足剩余位置。翻页使用当前窗口首条或末条的 UUID，服务端在同一过滤范围中重新核验边界，再用三项排序值执行 `search_after`。从筛选结果定位时移除原过滤条件，恢复相邻发言。边界不可见时提示不可用，可重新查看最新记录。

**阅读快照**　混合搜索和消息流可在首屏传 `snapshot=start`，后续传响应中的不透明句柄。按创建者、查询条件、来源绑定、授权版本、安全模式及媒体权限重新核对，默认有效期 120 秒，每人同时最多 32 个。快照固定命中顺序，回读当前可见正文。正文改变时不复用旧高亮，撤回或权限失效时拒绝续读。混合检索可在前 10,000 条内直接跳页，更深位置按已有页标记连续翻页。会话流使用三项排序和快照内的分片次序。过期错误为 `snapshot_expired`，客户端重新检索或按可见锚点恢复。

**边界**　兼容旧客户端的无快照调用不保证并发写入时跨页一致。名单按用户 ID 排序分页。历史视图展示已观察的关系，不提供任意时刻的名单还原。媒体列表调用 `stream?media=true`，其中可包含纯链接，不能用返回条数推算文件数。

### 6.3 文件、用户与上下文接口增量

已上线接口与后续范围分列如下，参数以第 6.2 节和当前 DTO 为准。

| 阶段 | 复用入口 | 行为与后续要求 |
|---|---|---|
| TG-1、TG-2 | [文件库 API](../csi-back/app/api/v1/endpoints/files.py) 的 `POST /files/references/owners`、`POST /files/references/{ref_id}/access`、`GET /files/{file_id}/references` | 按消息 UUID 批量解析当前页位置，按用途签发短时访问。支持缩略图、音视频 Range、下载、反向定位。无媒体权不返回文件名或访问入口，无预览或下载权不发相应用途票据。所有读接口只查 CSI |
| TG-3 | 会话、成员与群内搜索 | [资料抽屉](../csi-front/src/components/message/MessagePerson.vue)区分发言快照和已观察关系，支持查看该用户发言。头像通过群内接口读取，普通文件查询不开放全部外部用户 |
| TG-4 | `stream`、`replies` 和运行中心 | 侧栏和移动面板提供讨论根、上下文和话题定位。运行中心区分各同步范围的回执、复查缺口及反馈失败 |
| TG-5、TG-6 | 搜索、统计、标注、证据、修订历史和列表 | 话题、置顶、可见性及短期快照已接入。聊天时间线按发布时间排列，消息修订独立查询。详情与历史重复核验来源及操作权限 |

## 7. 前端设计与实现

账号与节点沿用[凭据管理](../csi-front/src/components/platform/CredentialManager.vue)、[目标授权](../csi-front/src/components/action/accounts/AccountOperations.vue)和[账号选择器](../csi-front/src/components/action/accounts/AccountBindingSelector.vue)。详情页只读取 CSI 中已入库的数据。

### 7.1 搜索到详情的路径

- [统一检索](../csi-front/src/views/Search.vue)的桌面「高级筛选 → 实体类型」和手机「筛选 → 实体类型」共用文章、论坛、贴文、群组与频道、消息五项。后两项仅有权用户可见，可与其他类型多选。未勾选时搜索全部获准类型，应用筛选回第一页。保留结果区本页汇总，不恢复独立快捷栏。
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
- 中间的[只读消息流](../csi-front/src/components/message/MessageStream.vue)按日期分隔，支持关键词、发送者、日期和消息类型、可见置顶和话题筛选。点击可见的父消息预览、媒体条目或标注可定位原消息。
- [右侧面板](../csi-front/src/components/message/MessagePanels.vue)提供基本信息、分析、媒体、成员、回复链和修订历史。分析展示可见消息的时间范围、类型分布、回复比例及发言账号数，频道署名不算个人账号。未调用模型。成员与媒体按权限加载，区分平台人数与已观察关系。

### 7.3 移动端

全屏展示只读消息流。顶部可返回、点会话名称或资料按钮打开会话信息、展开会话内搜索。底部工具栏按权限提供标注、分析、媒体、成员和回复链，使用 `MobileSheet` 抽屉。长按消息或点更多打开操作菜单，可复制正文、添加标注、查看回复链、查看修订历史、筛选该发送者、加入证据链或打开可用的公开原链接。

**已接入的文件入口**　[消息流](../csi-front/src/components/message/MessageStream.vue)、[会话媒体](../csi-front/src/components/message/MessagePanels.vue)与频道头像通过 [useManagedFiles](../csi-front/src/composables/useManagedFiles.js) 批量解析 UUID、位置和版本。气泡懒加载图片，点击后由 [MessageMediaViewer](../csi-front/src/components/message/MessageMediaViewer.vue) 复用统一预览组件。列表可按媒体类型和已加载记录的归档状态筛选，点文字回到对应消息。缺少预览能力时展示文件信息和可用操作。

### 7.4 双端交互

| 功能 | PC | 手机 |
|---|---|---|
| 附件预览 | 气泡内懒加载缩略图，点开大图、播放器或文档预览。侧栏按类型及归档状态筛选，可跳原消息 | 点图片全屏查看，左右切换同组媒体。音频播放可控，文件操作收进底部菜单，返回保持当前消息与阅读位置 |
| 用户与成员 | 点头像进入会话内资料抽屉，保留「查看此人发言」。成员列表分别显示观察轮次、角色、覆盖范围及受限原因 | 点头像开启资料底部面板，可直接筛选发言。返回先关闭面板，再恢复原消息流 |
| 回复与上下文 | 右侧独立展示讨论串，中间始终按时间排序。保留引用、定位、返回命中和追到最新 | 长按显示消息操作，点引用跳转，提供返回原位置的单手操作。补页或媒体加载后不强制滚到底部 |
| 降级和标注 | 失败显示可解释状态，标注绑定具体附件位置和版本，替换后提示旧标注失效 | 无权限时隐藏不可用操作。过期、超限、加载失败保留可读消息和返回入口，禁止点击预览触发 Telegram 下载 |
| 历史与回执 | 选中气泡后从右栏查看真实修订，关闭时显示原因。运行中心可展开逐批确认表 | 由消息操作菜单打开修订面板，按页查看更多。运行中心将最近回执放在可横向操作的卡片中 |

<a id="tg-scope"></a>

## 8. 横向兼容、权限与治理

**已上线边界**

- 内容读取、成员、媒体分别使用 `operation:content:message:read`、`operation:content:message-members:read`、`operation:content:message-media:read`。检索另需 `operation:search:entity:execute`。系统用户按已绑定来源查询，普通用户限定在本人持有或获 `telegram / use_credentials` 授权的采集账号关联的 `message_sources` 会话。仍须满足安全模式和操作权限。没有增加一套独立的账号使用授权。
- [标注](../csi-back/app/api/v1/endpoints/annotation.py)使用会话 UUID 作为 `entity_uuid`，`meta.message_uuid` 定位消息。文字选区校验 UTF-16 偏移并绑定 `content_version`。附件标注另验媒体权限、槽位与 `media_version`。版本失效时隐藏旧选文，提示失效。消息重点标记使用第 6.2 节的专用接口。
- [证据引用](../csi-back/app/service/evidence.py)绑定 UUID、内容版本并按当前权限复核。会话与消息按角色跳转，旧版本不冒充当前正文。平台、总览、最近访问、全局重点均按来源权限读取，适配范围见[第 9.5 节](#tg-5)。不扩大通用 `ALL_INDEX`，消息不进入向量、模型分析或通用导出。
- 文件访问同时经过[文件权限与来源复核](../csi-back/app/service/files/reader.py)及[票据验证](../csi-back/app/service/files/content.py)。消息媒体权限、文件库读取、预览和下载是不同判断。只有当前授权交集内的文件才可返回。消息、会话和用户头像使用 `collected_private`。用户头像还需同群来源、当前版本、成员与媒体权限、文件库读取和预览权。安全模式下不提供用户头像。

**修订保存策略**　[`MESSAGE_HISTORY_DAYS`、`MESSAGE_HISTORY_CHATS`](../csi-back/.env.example) 由后端读取。生产默认 0 天、会话范围为空。仅当确需保存并明确授权时，配置 1～3,650 天及逗号分隔的带符号负数会话 ID，按现有方式重新部署 API。启用时拒绝通配符、空范围及无效 ID。不追溯生成旧版本。未命中范围、关闭或超期的版本不可查询。读取同时校验来源绑定、安全模式和当前保留期。缩短期限即限制读取，物理清理按记录的 `expires_at` 由 MongoDB TTL 完成。历史仅包含旧正文、时间、类型和已裁剪的附件描述，不保存原文件、下载地址、媒体访问参数或派生预览。

**模块边界与运维检查**　逐项验收结论见[第 9.5 节](#tg-5)和[第 9.6 节](#tg-6)。

| 模块 | 接入要求 |
|---|---|
| 权限注册 | 同步 [permissions.yml](../csi-back/app/core/permissions.yml)、[route_permissions.yml](../csi-back/app/core/route_permissions.yml)、[前端权限常量](../csi-front/src/utils/permissions.js) 和路由守卫。沿用现有凭据管理、账号使用和站点授权。消息、成员、媒体读取及行动执行范围独立检查。新增进度和回执接口以组件身份校验，不能用普通用户令牌替代 |
| 访问范围 | 复用账号来源及现有操作权限，不新增账号使用授权。单会话按统一授权域管理，首版每个会话仅允许一个活动采集身份，来源切换执行第 3.1 节的身份约束。若存在互相隔离的授权域，拒绝混写，另行规划隔离索引。服务端以当前授权和本次操作权限取交集。搜索还要具有搜索执行权限。搜索命中、聚合、数量、详情、头像、引用、成员、文件和批量接口统一过滤。会话缺少资料时仍由授权表判断。撤权使游标、媒体票据和缓存失效 |
| 安全模式 | 复用 [safe_mode.py](../csi-back/app/core/safe_mode.py)。安全模式下仅 nsfw 明确为 false 的记录可见，不能为了展示将未知批量置为 false。无自动判定能力时提供授权人工审核入口或显示未判定。引用片段、相册、置顶、原文和回复链逐项复核，避免从可见消息还原被隐藏内容 |
| 平台与总览 | 更新 [PlatformList.vue](../csi-front/src/views/platform/PlatformList.vue)、PC 与移动平台详情、[overview.py](../csi-back/app/service/overview.py) 及最新内容链接。将实际消息计入内容量，群和频道单独计数。按发送时间汇总，不用群创建时间替代消息时间。用户和群成员不进入内容计数 |
| 重点标记、标注和记录 | 保留消息专用标记接口和对象级校验，核对全局重点列表、筛选与详情跳转。文本标注绑定具体内容版本，编辑后提示失效。更新 [最近访问](../csi-front/src/utils/recentVisitPolicy.js) 和 [目标跳转](../csi-front/src/components/target/targetContent.js) |
| 时间线和证据 | [通用时间线](../csi-back/app/api/v1/endpoints/timeline.py)保留原范围，聊天顺序、消息修订和已观察的成员关系历史分别查询。消息保存关闭时明确提示。人工证据引用按权限绑定 UUID、内容版本和定位链接，沿用[证据类型](../csi-back/app/schemas/evidence.py)与可见性检查。来源撤销后停止预览与引用传播 |
| Studio、Agent、告警 | 审计 [Studio](../csi-back/app/api/v1/endpoints/studio.py)、[分析访问控制](../csi-back/app/service/analyst/access.py)、原生 entity.content_analysis、报告、Wiki、证据预览、告警和自动任务。允许授权人工检索和定位。涉及模型的工具、后台匹配、导出和跨系统通知默认排除 Telegram 来源，不能只靠前端隐藏或单个节点开关。账号告警仅使用第 4.8 节的脱敏状态，不向模型或外部渠道传递内容 |
| 运维与审计 | 监控每个账号的登录状态、授权版本、限流截止时间、逐目标最近成功时间、历史与增量积压、名单覆盖度、最老待处理时间、分项失败、媒体失败、权限变化、载荷清理和版本摘要。日志使用运行标识和原因码，禁止输出会话串、租约令牌、应用密钥、登录挑战、验证码、密码、原始响应、消息正文、手机号和名单。存储、临时目录、队列和备份按敏感级别加密隔离，密钥分开管理 |

新增错误按 [状态码规范](状态码编码规范与迁移对照.md) 分配，禁止复用其他模块含义。认证、占用及冷却复用账号模块的错误。平台侧至少区分目标身份冲突、缺少授权、成员受限、历史进度冲突、访问不可用、游标过期、媒体超限、功能未启用。调度和诊断可见具体可操作原因，普通查看者不得据错误探知其他会话存在。

<a id="roadmap"></a>

## 9. 分阶段交付与验收

**原计划对照**　P0～P2 的公开频道接入、节点与消费者已跑通。P3 历史与指定复查已在真实范围验证，追新和恢复完成隔离验证。P4 的用户、成员、头像和会话资料能力已上线。P5 已支持双端搜索与详情。P6 的跨模块适配、可选修订历史和稳定分页已上线。历史启用、规模测试及故障注入均限隔离环境。

| 批次 | 阶段 | 当前状态 | 交付结果 |
|---|---|---|---|
| 第一批 | [TG-1 文件接入](#tg-1) | 已上线，归档、恢复与对账通过 | 离线可重复验证的私有文件归档和修复 |
| 第一批 | [TG-2 媒体与双端展示](#tg-2) | 已上线，官方频道与隔离样本通过 | 限定会话可补采、可预览、可反查、可撤权 |
| 第二批 | [TG-3 会话、用户与成员](#tg-3) | 已上线，真实名单受限，可见名单与头像通过隔离验证 | 会话内资料、可见依据、分轮名单及覆盖原因 |
| 第二批 | [TG-4 持续同步](#tg-4) | 已上线，实测指定 ID 复查，调度恢复与多级回复通过隔离验证 | 区分历史、追新、复查及文件补采，按回执续跑 |
| 第三批 | [TG-5 横向兼容](#tg-5) | 已上线，线上既有数据与隔离权限矩阵通过 | 统一各入口统计、跳转、版本引用和授权检查 |
| 第三批 | [TG-6 历史与规模验证](#tg-6) | 已上线，生产修订保存关闭。生命周期、百万消息、故障恢复及回退已在隔离环境验证 | 复杂媒体、可选修订、稳定分页与回执。隔离运行超过 24 小时，2,967 条消息全量对账通过 |

**验收规则**　每阶段分开记录“离线通过”“隔离环境通过”“真实范围通过”“来源受限”“未执行”“失败”。仅当该阶段所有必测项都有符合预期的证据，才能宣布对应范围完成。受限测试通过只能证明降级正确，不能替代成功下载或可见名单的正向测试。真实目标尚不可用时继续合成测试，但保留真实验收待办。各批均须满足第 10 节发布条件。 同一用例涉及多个阶段时按当期交付范围拆分断言，例如 T03 的普通文件预览在 TG-2 验收，复杂表情和相册在 TG-6 验收。

<a id="tg-1"></a>

### 9.1 TG-1　接入 SDK 和私有文件库

**前提**　使用合成消息、隔离索引、测试私有存储和模拟会话。无需登录真实 Telegram。先验证第 5.4 节的登记和恢复，再开放实际下载。

| 交付项 | 验收操作与通过标准 |
|---|---|
| 增加补采模式、参数校验、节点迁移和 SDK 文件能力 | 用旧蓝图、普通采集器、离线审核、错误站点和过期尝试分别运行。旧蓝图输出与升级前相同，未获能力的任务取得写入凭证数为 0。新模式无队列且可正常结束，原四种写入模式仍只允许独立存储下游 |
| 实现候选筛选、任务租约、私有意图、流式上传、完整核验和独立回执 | 使用两个会话的相同消息编号、同一文件多位置、头像、纯链接、空附件。只关联相应会话和位置，纯链接产生 0 个文件。重复三次后有效关联数、已核验对象数稳定，匿名列举和读取均被拒绝 |
| 处理乱序、损坏和进程中断 | 分别在上传后、登记后、引用确认前中断，模拟响应丢失、摘要不符和附件替换。重启后可查回执并续跑，旧回调错误绑定数为 0，隔离对象不可预览，未完成文件不阻塞消息回执 |
| 增量扫描、对账、失败记录和旧数据兼容 | 连续复扫两次并对账，再模拟扫描与归档交错、临时任务到期后重建引用，已归档且版本未变的引用不降级，缺失、游离、未归档三类计数不混淆。对比消息摘要、业务键、回复、排序、游标、最近回执和待确认页，补采前后一致 |

**交付证据**　新旧模式契约测试、私有存储条件与回读结果、任务重试记录、复扫差异和旧三类文件登记回归。关联错位、覆盖旧键、越权访问或消息进度被改写任一出现，停止进入 TG-2。

<a id="tg-2"></a>

### 9.2 TG-2　实际媒体下载和双端预览

**前提**　TG-1 隔离验证通过。在线只使用允许下载的指定目标，先核验账号与来源，再执行第 5.4 节的存量步骤。若官方频道样本不可用，使用获准的合成测试频道完成正向验证，原样本另记原因。

| 交付项 | 验收操作与通过标准 |
|---|---|
| 在采集器内按原身份获取图片、视频、音频、语音、普通文件和会话头像 | 对第 1.5 节的 5 个位置逐项列出结果。未变化且允许下载的每个位置都有已核验文件，其他位置有明确原因，链接消息仍无文件。不得把 5 个位置强行计成 5 个不同对象。缺少的媒体类型另用测试样本覆盖 |
| 实现下载预算、取消、限流、错误分类和重试 | 分别模拟单文件超限、总量耗尽、未知长度、临时引用失效、删除、保护、代理中断和冷却。无超预算归档或自动直连，停止后未完成项可追踪，已成功消息可阅读，重跑跳过有效文件 |
| 接入消息流、会话头像、侧栏、统一预览及文件详情 | PC 和手机分别验证图片缩略图、音视频播放及拖动、语音、普通文件下载、PDF 首页、文件库反查到原消息。非支持格式有明确降级。关闭预览后回到原阅读位置。打开页面或播放文件触发的 Telegram 请求数为 0 |
| 验证访问控制、派生预览和双向关联 | 分别撤销来源、媒体、预览及下载权限，复用旧链接和票据，检验列表、缩略图、Range 和下载均按当前用途重新授权。安全模式隐藏未知记录，退出安全模式后仍需原权限。归档文件在复扫和重试后仍可定位 |

**交付证据**　按冻结的候选位置核对数量。候选总数应等于新归档、已验证复用、跳过、受限、过期、失败和待续跑位置数之和。每个位置只计最终结果，重试次数单列。附复扫前后对照、双端预览与撤权结果。TG-1 和 TG-2 均通过后才考虑开启独立周期补采。

本批验收结果与未覆盖范围见[第 1.6 节](#tg-12-acceptance)。后续升级保留[补采协议与权限测试](../csi-back/tests/service/test_telegram_media.py)、[账号与冻结测试](../csi-back/tests/service/test_collection_account.py)、[采集器回归](../csi-collectors/test_telegram.py)和 [SDK 文件通道测试](../base_components_sdk/tests/test_files.py)。

<a id="tg-3"></a>

### 9.3 TG-3　完善群组、频道、用户与成员

**交付范围**　已上线。真实群内资料和名单受限结果见[第 1.7 节](#tg-34-acceptance)。普通群、可见名单、跨群角色、头像及资料合并使用隔离样本。可见名单的真实正向验收仍需获准样本。

| 验收项 | 验收操作与通过标准 |
|---|---|
| 完善群简介、可证实的公告、头像、多条置顶、关联讨论群及迁移线索 | 先读部分资料，再读完整资料，再读部分资料。每个会话始终只有一份当前资料，未提供的字段不清空。置顶、关联和迁移只指向获准目标。只有消息时，可读来源能使用最小快照进入并安排资料补建，隐藏资料不得借此恢复 |
| 扩展稀疏资料合并、头像归档与会话内用户抽屉 | 让同一用户分别在两群担任不同角色，改名、换头像、刷新指定用户后再重放旧资料。只有 1 份用户档案和 2 条关系，角色各自正确，旧头像不覆盖新头像。频道署名和匿名身份不生成个人档案 |
| 保存可见依据与名单轮次，区分普通名单和管理员范围 | 用小预算跨页插入重叠人员，暂停后续跑，再单独刷新管理员。按轮次去重，管理员结果不覆盖普通名单。本轮唯一人数、历史观察人数、平台总数和发言人数独立展示。未知为未统计，不能填 0 |
| 处理受限、角色变化和重新加入，支持按姓名、ID、角色查询 | 隐藏名单、拒绝访问或分页重复均有明确状态，失败不清空上次成功结果。缺席不推断退群，有明确离开与重入证据时更新状态。无成员权不返回名单和受限头像，仍能按内容权限阅读消息 |

**隔离证据**　[资料及轮次测试](../csi-back/tests/service/test_telegram_sync.py)中，同一合成用户在两群分别为管理员和普通成员，只生成 1 份主档、2 条关系。普通名单 `r1` 两页 `[1,2]` 和 `[2,3]` 共 3 人，管理员 `r2` 的 `[2]` 共 1 人。再模拟隐藏名单，上次完成的 3 人汇总仍在，未扫描目标保持未知。[头像测试](../csi-back/tests/service/test_telegram_media.py)在隔离环境验收补采、重扫、读取和权限边界。全局用户检索和独立用户详情不在本批。

<a id="tg-4"></a>

### 9.4 TG-4　验证持续同步，补齐旧消息复查与回复链

**交付范围**　已上线。手动历史及指定 ID 复查使用第 1.7 节的同一组消息。定时派发、暂停、停止、恢复及跨群同号消息均使用隔离样本。未对线上测试群、频道和已有计划启用调度。

| 验收项 | 验收操作与通过标准 |
|---|---|
| 实测历史与追新交错、预算切页和进度恢复 | 重现第 4.5 节的 106～113 示例。确认 110～112 入库后仍保留 106 的完成边界，107～109 齐全后才推进到 112，113 留到下一轮。分别覆盖空群、时间窗、缺号、同秒和首次从现在开始。无漏采、重复业务键或越界推进 |
| 新增窗口与指定 ID 复查、互动刷新、明确撤回 | 修改旧消息正文、更换附件、只更新浏览量、模拟缺号，再重投旧数据。复查能发现窗口内变化，旧正文和旧文件不能覆盖最新状态，人工标记保留。无权或缺号不判删除，明确撤回后原文和文件停止展示，重放不复活 |
| 补齐回复根、缺失父消息修复、讨论串和话题定位 | 两个会话都有 106。群 A 的 106 带文件并回复 104，104 回复 102，103 是 104 在时间上的前一条。先写子后补父，再按文件名检索 A 的 106、回跳 104 和 102、返回原检索位置。顺序始终正确，根可补全，跨群、循环、撤权和未知父项均安全中断 |
| 完善调度、反馈、积压与长期未确认分项的定位 | 同账号并发最多 1 个客户端。模拟失联、凭据轮换、拒绝、限流、代理异常、消息回执丢失和文件失败。冷却跨重启有效，重放缺项不重复访问平台。运行中心区分已接收、已入库、待处理、最后成功时间及原因。账号告警按事实去重并可恢复 |

**隔离证据**　[调度与回执测试](../csi-back/tests/service/test_collection_account.py)模拟四次到期派发。首轮确认 112～110，完成边界仍为 106。次轮 109～107 仅确认两项即暂停，已停行动不能再提交。新行动只重放缺失的 107，整页确认后边界升至 112。第四轮再收到 113。同一触发时刻重复检查不会重复派发。

隔离 ES 与 MongoDB 使用两群同号消息。先到的子消息在补齐父消息后可追溯 `106 → 104 → 102`，按文件名命中 106，再定位 104 时，前一条仍为 103。确认公告、本地撤回、清除受影响引用及重放防恢复已验，另一群同号消息仍可见。[进度测试](../csi-back/tests/service/test_telegram_sync.py)另覆盖复查范围冲突、未返回不判删及超时分项。本次未开展真实长期增量运行，长连接实时事件不在本阶段范围内。

<a id="tg-5"></a>

### 9.5 TG-5　补齐全局入口和权限一致性

**前提**　使用可见与不可见会话混合数据，同一测试集保留文章、论坛、贴文。按第 8 节核对每个入口。

| 交付项 | 验收操作与通过标准 |
|---|---|
| 平台详情、总览、趋势和最新情报 | 对有权用户，样本的内容量增加 5 条消息，频道数增加 1，链接计作消息，头像、用户、关系和会话资料不增加内容量。对无来源权用户增量为 0。不得直接扩大 `ALL_INDEX` 使未适配模块读到消息 |
| 全局重点、最近访问、标注、证据和跳转 | 重点列表可区分会话与消息，最近访问按会话去重并恢复最后锚点。消息、附件标注和证据指向相应位置与版本，替换后提示失效。撤权后旧入口不展示缓存摘要 |
| 搜索与条件构造器、通用导出和分析隔离 | 桌面与手机验证不勾选时的默认范围、角色多选、混合过滤、模板、页码、返回恢复及权限变化。旧三类、旧模板、仅反馈采集器和 X 凭据路径回归通过。未授权模型、向量、导出、调试和外部通知中出现的 Telegram 内容为 0 |

**TG-5 验收记录**　[隔离集成用例](../csi-back/tests/message_acceptance.py)使用 5 条消息、1 份频道资料及旧三类数据。以下增量相对于同一数据集只查旧三类的结果。统计中的会话数与内容量分开。

| 场景 | 内容量、检索及访问结果 | 结论 |
|---|---|---|
| 系统用户、具有消息权和来源使用权的用户 | 可见 5 条消息，频道数增加 1，双角色检索 6 条。平台和总览一致，趋势按实际发送时间统计 | 支持 |
| 有搜索权、无消息读取权 | 前端省略两种消息角色。直接请求受限读取接口被拒绝，旧三类检索仍可用 | 限用 |
| 有消息读取权、无当前来源授权 | 消息和会话增量均为 0。原有授权撤销或版本变化后，旧游标和深链接不能续读受限数据 | 限用 |
| 可看消息，无成员或媒体权 | 可见消息仍为 5 条。成员和媒体分别验证。按测试附件名检索无命中，加媒体权后命中 1 条 | 限用 |
| 有来源、媒体及文件预览权，无下载权 | 可请求当前可预览版本，原件下载另验权限。权限、引用或内容版本变化后旧票据不能继续使用 | 限用 |
| 安全模式 | 5 条中只有明确可见的 3 条计入正文和消息流。两条置顶中仅 1 条可见。未知判定不放行 | 限用 |
| 人工证据、标注、全局重点和最近访问 | 支持按角色定位。证据只保存对象及版本指针，正文和附件变化后提示失效。最近访问按会话去重，重新验权后恢复锚点 | 支持 |
| 模型、向量、融合、通用导出及自动外发 | 消息不加入通用 `ALL_INDEX`。模型证据工具与 Wiki 不展开消息引用。消息条件与向量、融合组合显式拒绝，账号告警仅沿用脱敏状态 | 关闭 |

权限矩阵还覆盖[文件与票据](../csi-back/tests/service/test_telegram_media.py)、[证据链](../csi-back/tests/api/test_evidence_integration.py)和[分析工具](../csi-back/tests/analyst/test_evidence_tools_integration.py)。线上仅使用预设管理员复验现存内容，撤权与安全模式用隔离样本，没有改写真实权限。

**兼容性回归**　后端常规及本地集成用例通过 1,972 项，排除依赖独立环境的分析验收目录和证据预览套件。在隔离镜像另跑 5 项 HTTP 与证据工具集成、3 项消息集成。额外将消息索引解析为未创建的名称，带快照及无快照时均能检索三类旧样本，消息结果为 0。前端 360 项通过并完成生产构建。采集器 53 项、存储 21 项、运行器 17 项通过。SDK 在 Windows 通过 203 项，跳过的文件描述符捕获已在相同 Linux 运行镜像与其他 4 项日志测试一并通过。

<a id="tg-6"></a>

### 9.6 TG-6　历史、复杂媒体和规模验收

**前提**　前五阶段关键一致性和权限检查通过。历史保存先明确适用范围与保留期，性能验证只用合成数据。未启用的能力必须有关闭状态和回归证据，不能登记为已交付。

| 交付项 | 验收操作与通过标准 |
|---|---|
| 消息实质版本与生命周期 | 依次执行正文编辑、附件替换、重复投递、统计变更、补采和明确删除。只对有依据的实质变化幂等追加版本。关闭历史时不返回虚构时间线。到期或撤回后检查正文、历史、引用、派生、缓存及待重放项 |
| 相册、视频留言、动图、贴纸、自定义表情和话题 | 同群同相册聚合，不同群同编号不混合，单条消息仍可定位。组合表情和 UTF-16 选区正确，未知格式保留可读占位，无主动脚本、外部资源自动加载或错位标注 |
| 稳定分页与规模测试 | 以第 9.7 节的合成数据和性能目标验收。分页中并发插入与编辑，同一快照内不遗漏、不重复。快照到期可重新定位，撤权后无法续读。连续翻页检查消息窗口、内存和快照回收 |
| 长期运行与发布演练 | 建议至少 24 小时受控运行，注入一次执行器重启和一次存储故障。恢复后核对积压可消化、租约可释放、无永久待确认页和重复活跃引用。按第 10 节实际演练一次回退及重新上线 |

**TG-6 验收记录**

1. **修订生命周期**　隔离库指定单个会话和 7 天保留期，验证编辑、附件替换、失败重放、统计变化、隐藏未确认记录、撤权、到期及本地撤回。另在临时库打开 1 天策略，人为设置到期样本并等待 MongoDB 真正清除，关闭保存后 TTL 仍生效。当前记录及尚未到期样本保留。未将这些开关写入生产环境。
2. **复杂展示**　四种屏宽使用合成消息验证相册内定位、话题与筛选回跳、引用、历史面板、表情及未知类型降级。原文含 HTML 时按文本展示，不加载内容携带的外部资源。真实媒体范围仍以第 1.6 节为准。
3. **回退及故障恢复**　断网隔离集群仅对长稳样本索引短暂拒绝写入。前 87 条已确认，第 88 条失败，恢复写入并重启消费者后从第 88 条继续。另一次在 2 条消息已入 ES、提交确认前重启临时执行器容器。同版 SDK 和存储组件从后端重新领取 4 个分项，最终 2 条消息、2 份用户资料、1 次进度推进、1 份批次统计、0 份待确认、0 个占用租约。使用真实 MongoDB、ES、批次服务和执行器子进程，派发、平台与队列确认采用隔离替代。文件回执和唯一活跃引用由独立的归档与并发重放用例验证。
4. **连续运行与最终对账**　2026-12-26 23:07:32 至 12-27 23:50:38（UTC+8），首末两次成功回读相隔 24 小时 43 分 6 秒。恢复写入后，消费者进程从第 88 条续跑，连续运行 24 小时 6 秒并正常退出。每 30 秒生成一条合成消息，使用实际采集器转换和存储组件写入隔离 ES，模拟 SDK 回执。没有连接 Telegram 或启动生产计划。

   共 2,967 条消息，另重复提交 297 次。每轮写入后回读并核对计数，最终按序号聚合，1～2,967 各出现一次，缺失和重复均为 0。最大回读间隔 36 秒，单轮处理 P95 为 1.597 秒，消费者峰值常驻内存 81,008 KiB。除第 3 项的预设存储故障外，未观察到其他异常。隔离检索上下文归零，已清理 5 个临时容器。验收目录保留 `soak-final.log` 和 `soak-final.json`，分别记录逐轮结果及最终序号分布。

实时长连接、账号交互登录、全局用户画像及消息模型分析不随本次发布开启。

<a id="cases"></a>

### 9.7 回归用例与验收记录

沿用原用例编号，T16～T22 归入[采集账号方案第 7 节](collection-account-development-plan.md)。以下是验收目标。第 1 节列出已获得的证据，未记录的场景均待验证。

| 阶段 | 重点用例 | 补充验证依据 |
|---|---|---|
| TG-1 | T03、T05～T07、T23～T25、T27、T32 | 文件意图、版本冲突、复扫和私有对象故障矩阵见第 5.4 节 |
| TG-2 | T03、T07、T10、T15、T23、T31 | 逐位置对账和双端实际播放见第 9.2 节 |
| TG-3 | T02、T04、T07、T13、T14、T26、T31 | 可见与受限名单、跨群头像授权 |
| TG-4 | T01、T02、T05、T06、T11、T12、T14、T24～T32 | 追新、复查、异常恢复与账号 T16～T22 联测 |
| TG-5 | T07～T10、T27 | 全局入口和旧三类数据回归 |
| TG-6 | T01～T03、T05、T07～T10、T15、T33 | 版本、性能、长稳和发布回滚 |

| 编号 | 输入或操作 | 验收标准 |
|---|---|---|
| T01 | 群 A 含 101–106，101 和 102 同秒，106 带文件并回复 104，104 回复 102，另有 105 回复 103。频道 B 也有 106 | A 有 1 条资料和 6 条消息。两条 106 不冲突。104 前一条是 103，点击引用跳 102。按根可还原两条讨论链 |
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

**验收阈值**　用可复现的合成数据建立基线，至少 100 个会话、100 万条消息，其中一个会话 10 万条。记录机器配置、分片、并发、缓存状态及样本规模。预热后 10 并发下，关键词搜索 P95 ≤ 1 秒，50 条首屏和锚点上下文 P95 ≤ 800 毫秒，排除附件下载。连续翻页 100 次检查 DOM、内存和 PIT 回收。

**规模实测**　[造数脚本](../csi-back/tests/message_scale.py)与[压测入口](../csi-back/tests/message_benchmark.py)仅限无外网的专用集群。运行前准备独立的 `message_v1` 空索引与 `message` 写别名，沿用存储组件的严格映射。检查集群 ID、专用哨兵及测试库，显式设置 `CSI_TEST_MESSAGE_CLUSTER`，禁止使用业务实例。造数 100 个会话、100 万条消息，最大会话 10 万条，含同秒消息、重复裸 ID、回复及 5 万个嵌套媒体项。ES 显示的底层文档数包含嵌套项。

- **运行条件**　Xeon E5-2680 v4 2.40 GHz、32 逻辑核、约 62 GiB 内存。隔离 ES 8.19.8，1 主分片、0 副本，限 4 核、5 GiB，JVM 堆 1,800 MiB。MongoDB 8.2.2。后端容器限 4 核、1,200 MiB。每项先 10 并发各预热 2 次，再各测 15 次。计入申请快照和服务层读操作，不含客户端网络、HTTP、关闭快照与附件传输。
- **测量结果**　每类 150 次，合计 450 次请求，0 次错误。关键词每页 5 项，每次命中 4,000 条。首屏与锚点各取 50 条。

| 场景 | P50（毫秒） | P95（毫秒） | 最慢（毫秒） | P95 目标（毫秒） |
|---|---:|---:|---:|---:|
| 关键词 | 190.6 | 238.5 | 275.6 | ≤ 1,000 |
| 会话首屏 | 250.3 | 291.3 | 332.7 | ≤ 800 |
| 锚点上下文 | 277.6 | 337.9 | 384.4 | ≤ 800 |

- **服务端**　测量进程峰值常驻内存 170 MiB。预热前及三个场景后 ES 堆采样依次为 889、1,293、747、645 MiB。连续翻 100 页时在第 0、10、25、50、75、100 页采样，依次为 645、697、769、889、1,009、1,129 MiB。包括首屏共校验 5,050 条，顺序连续。活跃检索上下文从 1 回到 0。另在同一 10 万条会话按每页 100 条连续检索 205 页，20,500 个 UUID 不重复，页标记上限 200，关闭后残留 0。
- **浏览器**　桌面和手机分别用合成响应连续向前补 100 页，每次 50 条，最多挂载 300 条。相同采样点强制垃圾回收后，桌面 JS 堆为 15.0、19.0、19.1、19.2、19.3、19.3 MiB，手机为 13.7、17.7、17.9、18.0、18.1、18.0 MiB。窗口满后 DOM 节点稳定在 12,946 和 12,580，定位最大偏移分别为 0.19 和 0.47 像素。模拟过期后均按锚点恢复。

**建议记录格式**　每条用例记录阶段、用例号、环境、提交与制品版本、合成或获准的目标代号、前置数据量、操作、期望、实测、差异、结论、证据位置和复测时间。对照异常场景时同时保存游标和有效引用数量的前后值。只保留脱敏标识、摘要和计数。

**可复用的测试入口**　[采集器](../csi-collectors/test_telegram.py)、[分项入库](../base_components/data_verify_storage/tests/test_message_store.py)、[消息服务](../csi-back/tests/service/test_message_detail.py)、[文件提取](../csi-back/tests/service/test_file_extraction.py)、[来源撤权](../csi-back/tests/service/test_file_catalog.py)、[文件协议](../csi-back/tests/service/test_file_ingest.py)和[搜索页](../csi-front/tests/search-post.test.mjs)。[媒体归档](../csi-back/tests/service/test_telegram_media.py)、[进度、撤回和恢复](../csi-back/tests/service/test_telegram_sync.py)及[隔离集成](../csi-back/tests/message_acceptance.py)覆盖新增路径。真实文件归档见第 1.6 节，不能用模拟地址替代。

**测试位置**　各 Python 工程用自身 `.venv`，运行时使用匹配锁定版本的共享虚拟环境。在 `csi-back` 的 `.venv` 内扩展[采集账号专项测试](../csi-back/tests/service/test_collection_account.py)，验证凭据分组、平台匹配和反馈。采集器侧模拟会话恢复、分页、限流、断线及存储故障，常规 CI 不访问 Telegram，不使用真实会话。SDK 覆盖新旧 manifest、协议与队列结束信号。采集器在 csi-collectors 增加冻结样例测试。基础组件在各自 tests 补回归。运行时扩展 [test_runtime.py](../csi-component-runtime/component_runtime/test_runtime.py)，后端重点扩展 [编译](../csi-back/tests/service/test_action_compiler.py)、[本机派发](../csi-back/tests/service/test_component_local.py)、[检索](../csi-back/tests/service/test_service_search.py)、[权限](../csi-back/tests/core/test_permissions.py) 和 [安全模式](../csi-back/tests/api/test_safe_mode.py)。前端执行 `npm test`、`npm run build` 及上述双端浏览器验收。开发联调使用专用测试资源、队列及临时索引。正式环境仅在范围确定后执行小批灰度。

<a id="release"></a>

## 10. 发布、回滚与完成条件

### 10.1 发布顺序

1. **核对发布清单。** [打包器](../csi-component-runtime/component_runtime/package_release.py) 打包 19 份制品，包括 7 个基础组件、10 个通用站点、1 个专用站点和 1 个示例。[运行预检](../csi-component-runtime/component_runtime/runtime.py)与[后端审计](../csi-back/scripts/action_exit_audit.py)核验 18 个生产制品。以现网生效清单为基线，排除无关站点升级。
2. **验证兼容性。** 比对 SDK 包版本、wheel 构建号与摘要、通用依赖环境锁、独立 Telegram 依赖、文件能力清单、活动绑定和旧冻结快照。不得以同一版本号替换已审核的制品。对确实变化的制品升级、核对源码、离线试跑、复核绑定和回退版本。共享 SDK 变动需对全量制品做兼容检查。
3. **先发布可兼容的读取与消费端。** 保存当前配置、节点定义、制品、镜像、绑定、文件清单、索引映射和必要数据备份。先部署兼容旧协议的后端、文件作业、存储消费者和读取能力，补采默认关闭。确认 ES 严格映射和旧待确认页仍可用，再发布匹配的 SDK、采集器、节点迁移及双端页面。对比迁移前后节点 ID、旧端口和蓝图，重复迁移无额外变更。
4. **按批开放。** 第一步只核验元数据、候选预演与旧流程。第二步在明确范围内启用 TG-1、TG-2 的私有写入和读取。第三步用测试群验证 TG-3、TG-4，最后开放符合权限条件的 TG-5、TG-6 功能。各批分别控制文件写入、读取、复查与定时任务。原计划和原账号授权不随升级改变。
5. **每批验收。** 检查服务就绪、执行器心跳、运行与文件能力清单，按实际生效的完整制品执行 `check-deployment` 和 `action_exit_audit --require-ready`，涉及文件能力时一并核对 `--file-profile`。再执行第 9 节对应的业务验收，保存旧三类采集、媒体替换、文件登记、查询、权限和回执对照。

### 10.2 停止条件与回退

| 触发条件 | 当批处置 | 恢复依据 |
|---|---|---|
| 越权、对象错绑、摘要不一致或存在旧键覆盖风险 | 立即停止相关下载与写入，关闭受影响的私有读取和票据，隔离可疑对象。暂停有风险的复扫写入 | 复验来源、对象摘要、当前版本与引用组，撤权及重放测试通过后小批恢复 |
| 文件故障或预览异常，消息链路正常 | 停止补采调度和新领取，回到仅描述展示。保留已核验对象、意图、失败记录和原头像。禁止降级为公开 URL | 重新核验文件能力、读取、复扫及对账。恢复时从未确认任务开始 |
| 消息错序、漏页、错误推进、来源冲突或旧制品不兼容 | 停止受影响的派发和在途连接，保留 `message_sync.pending`、最近回执、来源、租约和诊断记录。按匹配版本恢复采集器、SDK、执行及审核镜像、节点定义、消费端和 API | 对照前一版本及最后安全边界，复核幂等重放、增量边界、全量制品和旧工作流。禁止手工跳过缺项或清空游标 |
| 仅页面交互异常 | 切回已验证的上一版前端入口，保持旧静态资源和兼容 API | 复核搜索、旧链接、会话权限、消息锚点及 PC 与手机主要路径 |

回退前确认旧版本能识别现存数据。旧文件任务若无法保留新私有引用，应暂停相应维护范围，保留兼容读取和回执恢复程序。不得回滚到首次接入 Telegram 之前的制品组合，不因功能回退删除消息、账号凭据、授权、文件或已冻结行动。

### 10.3 完成定义

每批交付对应版本的字段与 SDK 契约、兼容测试、真实范围或受限记录、双端验收结果、监控指标及回退证据。涉及字段变更时核对 Trilium 定义并同步文档。完成后更新第 1 节的证据和第 9 节的阶段状态，列明仍未开放的功能和操作边界。公开频道小样本、离线模拟、服务就绪检查分别记录，不互相替代。
