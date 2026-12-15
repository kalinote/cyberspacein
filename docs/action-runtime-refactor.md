# CSI 行动调度、组件执行与采集器重构计划

基线日期为 2026-12-15，计划版本为 1.4。P2 独立调度已完成代码和本地回归，待隔离环境重启演练与上线验收，交接见第 11 节。Crawlab 仍是唯一注册的平台，实装 CSI SDK 2.7.0，本地测试使用 2.8.0。部署源码一致性及实际派发和取消联调仍待核实。

## 1. 后续开发从这里开始

本文件记录长期目标、设计取舍和验收条件。恢复上下文时先读本节、阶段表和末尾交接记录，再检查当前源码、工作区未提交改动及项目协作规则。若实现与文档不符，先记录差异和依据。只有通过验收的工作才能标记完成。

### 已确定的需求

1. 用户继续按原方式选择蓝图、配置参数、手动或定时启动、查看进度和日志、暂停、恢复、停止和重新执行。迁移按组件灰度开展，保留历史数据和旧蓝图。
2. CSI 自主管理调度、组件、代码版本与执行过程，逐步退出 Crawlab。业务 API 与后台调度可以独立启动和重启。
3. 首期只支持单机。基础组件共用一套与后端分离的执行环境，每次执行使用独立进程。暂不建设分布式 Worker、节点注册、集群选路和弹性扩容。
4. 采集开发能力随现有组件 SDK 一起发布。新采集器按站点独立管理，无需 Scrapy。旧站点逐个迁移，无需同步重写。
5. 平台支持管理和上传组件、采集器，后续支持 AI 生成、样本测试、审核、发布和回滚。新增站点无需修改后端代码或重新发布整个采集工程。

### 首版设计决定

以下是针对上述需求选定的默认实现，可在取得新证据后调整。涉及现有用户行为的变更须先确认，并在本文记录原因。

| 编号 | 决定 | 取舍 |
|---|---|---|
| D1 | 一个 SDK wheel，内部划分通用组件和采集器模块 | 一个版本、一个命令、一个安装步骤。站点代码独立发布 |
| D2 | 一个独立调度进程和一个本机执行服务，沿用现有数据库、缓存与消息设施 | 调度进程可复用后端代码和环境，只有执行服务加载组件代码 |
| D3 | 本地持久卷保存不可变代码包，MongoDB 保存元数据和运行状态 | 单机可直接备份和恢复，暂不增加对象存储或新任务队列 |
| D4 | 执行服务使用独立低权限系统账户和共享 `.venv`，每次组件运行启动子进程 | 组件间共享依赖，只运行受信任的已审核代码。虚拟环境不能隔离恶意代码 |
| D5 | 一个现有采集节点对应一次组件运行，内部按站点加载独立采集器 | 保留多选体验、结果聚合与单一输出流所有者。首期不为每站增加调度任务 |
| D6 | 简单站点优先声明式规则，复杂站点用固定 Python 接口 | 两种实现共用同一个清单、输出协议、测试和发布流程 |

此前讨论的分布式 Worker、每站一个 ComponentRun、独立采集 SDK 发行包均不进入首版。仅在单机容量、站点故障隔离或依赖冲突有实测依据时重新评估。

## 2. 当前实现与迁移边界

| 入口 | 基线行为与需要处理的边界 |
|---|---|
| [蓝图编译器](../csi-back/app/service/action/compiler.py)、[行动服务](../csi-back/app/service/action/service.py) | 保留执行计划快照、同步屏障和流式就绪规则、子行动、调试、Reference 队列、进度及终态聚合。按职责渐进抽离，保留原服务公开入口 |
| [调度进程](../csi-back/app/scheduler/__main__.py)、[计划服务](../csi-back/app/service/action/schedule.py) | 保留到期扫描、心跳、触发去重、错过和重叠策略。P2 统一领取待启动行动，接管行动后台循环 |
| [行动 API](../csi-back/app/api/v1/endpoints/action/instance.py)、[应用启动](../csi-back/app/main.py) | 手动启动和重试持久化启动请求，API 保留同步控制、查询及 SDK 回调 |
| [节点执行器](../csi-back/app/service/node_executors/component.py)、[组件服务](../csi-back/app/service/component/service.py)、[资源接口](../csi-back/app/api/v1/endpoints/action/resource.py) | Crawlab 提供组件目录、远程启动、停止和部分统计。行动停止、超时等路径也会直接调用取消服务 |
| [组件运行模型](../csi-back/app/models/action/component_run.py)、[SDK 接口](../csi-back/app/api/v1/endpoints/action/sdk.py) | 已有运行 ID、attempt、派发引用、心跳、租约、取消标志、结果和日志。复用现有唯一索引和状态机，避免重复建立业务任务表 |
| [打包配置](../base_components_sdk/setup.py)、[Runner](../base_components_sdk/csi_base_component_sdk/runner.py) | 默认启动命令为 `csi-component run main:run`，Runner 负责生命周期和关闭输出流。Crawlab 的临时结果提交与导入需改为可选 |
| [采集入口](../csi_crawler/main.py)、[站点基类](../csi_crawler/csi_crawlers/spiders/base.py)、[输出管道](../csi_crawler/csi_crawlers/pipelines.py) | 多个 Spider 共用一个组件运行。需覆盖请求回调、上下页参数传递、XPath、表单、资源配置、数据序列化和多队列发送确认 |

基线核对发现 SDK 源码版本和打包配置均为 2.7.0，本地 dist 另有 3.0.0 wheel。不能据文件名推断线上版本，P0 需核对实际安装版本、构建来源和摘要。当前工作区的 `csi_crawler/` 在主仓库状态中显示为未跟踪，迁移前确认其版本来源和备份，不自动纳入提交。

## 3. 目标运行结构

```text
用户操作 → CSI API → 持久化行动及启动请求
                         ↓
          单机调度进程（复用 app.scheduler）
          计划触发 → 行动编排 → 就绪节点 → ComponentRun
                         ↓                 ↓
                  原生节点、子行动    按冻结的平台派发
                                      ├─ Crawlab（过渡）
                                      └─ 本机执行服务 → 独立组件子进程
                                                           ↓
                              现有 SDK → 心跳、日志、结果、Reference
```

### 3.1 职责和持久化

- API 负责鉴权、校验、持久化和查询。手动启动与重试在返回行动 ID 前写入可恢复的启动意图。可沿用行动记录上的待启动字段，通过条件更新领取。明确区分普通行动、子行动和调试入口，不能把所有 READY 实例无条件拉起。
- 调度进程承接计划扫描、启动恢复、节点就绪补偿、超时、事件消费与清理。调度循环分开执行，耗时操作不得阻塞计划扫描。迁移每项循环时切换唯一负责人，避免 API 与调度进程同时处理。启动、恢复和取消都要能安全重复调用。
- 保留 NodeExecutor 的 start、reconcile、cancel。普通组件通过统一执行平台接口提交、查询和取消。Crawlab 和本机执行服务各自实现接口。组件目录与执行平台分离。
- 本机执行服务通过仅本机可访问且经过认证的管理接口领取任务、查询取消请求、报告进程状态。子进程仅获得本次运行需要的 SDK 授权和资源，禁止继承后端数据库管理员凭据。API 和调度进程不得导入上传的业务模块。
- MongoDB 保留权威状态，Redis 沿用现有协调及心跳，RabbitMQ 保留现有数据流语义。首期用持久记录和周期扫描恢复任务，避免依赖仅存于内存的队列。

### 3.2 运行状态与失败处理

1. 蓝图使用稳定组件 ID。行动初始化时解析并冻结组件版本、包摘要、执行平台、运行环境版本和所选采集器版本。定时计划每次触发时解析，重放优先沿用原快照。旧记录缺失平台字段时按旧 Crawlab 路径读取，禁止偷偷改用最新版。
2. 复用 ComponentRun，按需增加执行平台、制品引用、环境版本、内部阶段、开始领取时间和进程标识。用户已有的状态枚举及 API 保持兼容。一次领取使用运行 ID 和执行代次校验，排队时不提前消耗短期启动凭据。
3. 本机执行服务按优先级和入队时间取任务，受全局并发上限约束。启动前再次检查暂停、停止和取消标志。排队、准备和实际运行分开计时，行动总超时仍遵守原规则。
4. 组件通过 SDK 回传业务结果，执行服务上报进程退出情况。进程退出码为零不能单独判定业务成功。对重复结果、迟到回调、进程退出与结果回传先后顺序做幂等处理，已确认终态不得被覆盖。
5. 停止先阻止新派发，再通知运行组件退出。宽限期后由执行服务回收对应进程树并确认结束。重启后核对运行 ID、进程身份与心跳，不能仅靠 PID 判断。无法确认远端是否已接单或原进程是否仍存活时进入待核查状态，禁止直接跨平台重派。
6. 首版不开放通用自动重试。需要区分用户重放整个行动、组件新尝试和采集器内部请求重试。写入型组件在具备业务幂等保障前不得自动重跑。

## 4. 基础组件从代码到运行

### 4.1 代码与版本

仓库内的 [base_components](../base_components) 继续作为内置组件开发源。发布时将源码按与平台上传相同的协议打包导入。运行只读取发布制品，避免工作区编辑影响在途任务。首版不要求每个组件制作 wheel。

```text
<CSI_DATA>/                         位于后端源码、静态目录和虚拟环境之外
  staging/<upload_id>/              待校验的上传文件
  artifacts/<sha256>/package.zip    不可变原包
  releases/<sha256>/                校验后展开的只读代码
  runs/<component_run_id>/          本次运行的可写临时目录
  environments/<revision>/          共享环境的依赖锁定记录和构建信息
```

目录名由服务端生成。实际路径由部署配置指定。发布账户可写制品目录，执行账户只读已发布代码，运行临时文件按保留策略清理。一起备份元数据、制品及环境构建记录，恢复时验证摘要。历史快照仍引用的版本不得直接清除。

| 数据对象 | 最少需要记录的内容 |
|---|---|
| 组件定义 | 稳定 ID、名称、类型、启停状态、当前发布版本、旧 Crawlab ID 映射 |
| 组件版本 | 组件 ID、版本号、清单、摘要、制品位置、兼容环境、审核状态、发布人及时间。同一 ID 与版本不得覆盖 |
| 运行环境 | 环境修订号、Python 和 SDK 版本、锁定依赖、外部运行资源、构建及验证结果 |
| 运行快照 | 组件及采集器版本列表、环境版本、平台和执行引用。敏感资源只保存授权引用 |

采集器作为类型为 collector 的组件资产复用注册和发布流程。旧组件先导入目录映射，Crawlab 列表不等同于可运行源码，必须核对入口、源文件和依赖后才能切换。

### 4.2 上传、发布与回滚

1. 管理员导入内置组件，或上传含 `manifest.json` 与入口代码的 ZIP。已有组件默认沿用 `main:run`，允许打包辅助模块和测试样本。清单只能声明受支持的入口，不能提供任意启动命令、安装脚本或宿主路径。
2. 暂存并限制压缩包大小、解压总量及文件数。拒绝越界路径、符号链接、重复路径和敏感配置文件。校验清单、版本唯一性、摘要、入口及兼容性。静态校验期间不导入或执行上传代码。
3. 展示版本差异、依赖变化、使用该组件的蓝图和样本测试结果。代码需先通过信任审核，方可进入共享环境测试。未经审核的上传代码和 AI 代码不得在共享环境自动试跑。
4. 测试使用样本、测试凭据及独立输出，禁止写生产队列或业务库。审核发布后原子切换当前版本指针。回滚切回旧版本，只影响此后创建的行动。禁用阻止新选择，已运行任务按冻结版本处理。
5. 本机服务核对摘要和环境，使用共享环境中的固定 SDK 入口，以参数数组启动独立进程。只读代码与可写工作目录分开，需适配 Runner 当前从工作目录加载模块的逻辑。旧入口先验兼容，切勿用字符串拼接执行上传命令。

### 4.3 共享环境的边界

- 单独部署组件执行环境，禁止复用 `csi-back/.venv`。所有自研平台组件共用一套生效的依赖版本，组件进程不共享 Python 内存。Crawlab 迁移期维持原环境。
- 组件可声明依赖约束，无权在启动时安装或升级依赖。发布前比对锁定清单。冲突时阻止该版本发布，现有组件继续运行。必须新增依赖时遵守项目规则，安装前先取得确认。
- 环境变更在维护窗口统一构建、验证再切换，保留旧环境恢复能力。覆盖 Elasticsearch 版本约束、Playwright 浏览器资源等实际差异。重放目标环境不可用时明确提示，不得静默替换。
- 独立账户、只读代码与最小授权用于降低风险。同一账户下的进程不能作为不可信代码的安全隔离边界。若需开放外部任意代码自动执行，须先引入经过验证的独立沙箱，再放开相应权限。

## 5. 一个 wheel 与最小采集器协议

### 5.1 SDK 发布

继续发布 `csi-base-component-sdk`，保留现有导入路径、`csi_reference_protocol` 和 `csi-component` 命令。在包内新增 `csi_base_component_sdk.collector` 子包，随同一 wheel 构建、升级和回滚。一个 wheel 指 CSI 自有 SDK 发行包统一，第三方依赖仍由共享环境锁定管理。

通用层负责认证、配置、日志、心跳、取消、进度、结果与 Reference 生命周期。采集层负责受控 HTTP 请求、解析辅助、分页上限、限速、站点资源注入、输出校验与统计。采集专用依赖延迟加载，普通组件无需导入 Scrapy 或浏览器库。迁移期 Crawlab 临时结果上报可选，旧平台验证通过后再移除强制导入和依赖。

### 5.2 每站最小结构

首版标准只有一个清单和一个实现文件。规则型为 `manifest.json + rules.json`，代码型为 `manifest.json + collector.py`。样本、测试和扩展 Schema 可选，平台同时保存脱敏样本作为发布验收依据。版本号、协议版本和数据类型版本分别管理。

以下为拟定的代码型清单示例，字段名在 P4 通过契约测试后冻结。

```json
{
  "spec_version": "1.0",
  "id": "example_news",
  "name": "示例新闻",
  "version": "1.0.0",
  "type": "collector",
  "runtime": "python",
  "domains": ["example.com"],
  "capabilities": ["default", "keyword"],
  "output": {"type": "article", "schema_version": "1.0"}
}
```

- 代码型固定入口为 `collector.py` 中的 `collect(ctx)`，首版采用同步迭代器逐条产出字典。统一采集组件的 `main:run` 负责调用和发布。采集器无需编写 CLI、数据库连接、认证、队列或日志传输逻辑。
- 规则型由平台解释受限字段，覆盖列表、详情、字段提取、下一页和停止条件。禁止执行规则内任意 Python 表达式。先用一个真实站点验证代码接口，再实现规则子集，避免同时维护两套运行时。
- 输入兼容 `platforms`、`crawler_type`、栏目、关键词、页数、时间范围和 `resources_config`。继续保留旧平台标识和 `default/keyword` 枚举。平台根据清单过滤能力，公共字段复用统一表单，站点扩展通过可选 Schema 声明。
- 平台控制允许访问的目标、重定向、请求速率、超时、取消和资源授权。只向站点提供对应的请求能力，清单和 AI 样本中不得携带真实凭据。
- 输出先沿用现有文章、论坛记录和回复字段，以真实下游解析和入库测试为准。逐步增加来源标识、原始记录 ID、时间和去重键，避免强制替换现有消息结构。消息投递 ID 与跨运行的业务去重键分开。

### 5.3 多站点与 Scrapy 迁移

1. 维持一个采集节点多选站点。统一采集组件按快照加载各站独立版本，记录站点耗时、条数、失败原因和进度。站点代码可独立发布，首版仍共用本次组件进程，进程级故障会影响整组。
2. 旧逻辑以至少一个 Spider 正常结束作为成功条件，正常结束不一定有数据。Item 发布出错会导致整个组件失败。普通组件聚合存在失败后取消同节点其他组件的行为，因此不得直接把站点映射成多个普通组件运行。
3. 统一 Runner 独占输出流关闭权。站点只产出数据，全部站点结束且各目标队列确认后才能正常关闭。异常沿用 ABORT 语义。流式模式允许边采边消费，不得改成结束后统一发送。
4. 按站点对照栏目、搜索、分页、详情、时间过滤、请求上下文、媒体、评论关联、空结果和异常样本。优先选择已具备可重复样本的简单文章站点，再迁移复杂论坛。不要假设删除 Scrapy 导入后旧代码就能运行。
5. 过渡期以整次采集运行为切换单位。若所选站点全部具备新实现则可灰度使用新入口。混选时仅在旧入口完整支持所有选项时整体退回旧版，否则在启动前明确提示不兼容并阻止静默漏采。旧蓝图在迁移覆盖前保持原路由。

## 6. 用户交互和管理边界

| 使用者 | 入口及关键行为 |
|---|---|
| 业务用户 | 保留行动部署、蓝图、调度计划、历史、详情和资源配置入口。继续多选站点，详情可展开站点进度。无需选择平台、机器或依赖环境 |
| 运行管理员 | 调度中心查看排队、运行、异常、调度心跳、本机执行服务健康、并发和执行日志。任务可回到原行动，区分等待上游、等待容量、启动失败与失联 |
| 组件维护者 | 组件管理提供上传、校验、测试、发布、停用、版本差异、使用关系和回滚。采集器视图增加站点能力、样本预览和字段校验 |
| AI 创建流程 | 授权站点及需求 → 脱敏样本 → 选择规则或代码模板 → 静态校验 → 信任审核 → 样本试跑 → 人工确认发布。AI 生成与手动上传共用发布链路 |

当前 [任务管理](../csi-front/src/views/action/TaskManagement.vue) 和 [组件任务管理](../csi-front/src/views/action/ComponentTaskManagement.vue) 涉及完整行动计划及执行记录。保留原路由与权限，先解释清楚“计划、行动、组件运行”三个概念，再逐步调整导航。停用计划、停止当前行动与禁用组件是不同操作，确认提示应说明影响范围。

PC 端以筛选、任务时间线、版本对比和样本检查为主。移动端单独设计异常优先的首页、任务卡片、底部详情面板和确认操作，支持触控查看样本、审阅版本和追踪发布状态。两端分别验收权限、加载、空状态、错误恢复和高风险操作确认。

## 7. 实施顺序与验收

阶段进度见第 8 节。按可回退的小改动实施，先核查影响，再修改代码。避免为拆目录而一次性重写整个行动服务。

| 阶段 | 交付范围 | 进入下一阶段前必须验证 |
|---|---|---|
| P0 兼容性基线 | 盘点线上版本、组件 ID、命令、环境、旧蓝图和站点样本。记录已有测试结果，补缺失的行为测试 | 可复现手动、定时、重放、控制、流式及多站点成功和失败路径。明确哪些组件尚无可用源码 |
| P1 执行平台边界 | 提取 Crawlab 适配器，统一派发、查询和取消，新增兼容读取和平台快照，解开 SDK 强制依赖 | 默认仍走 Crawlab。未安装 Crawlab SDK 的本地通用组件可启动，旧平台上报不受影响。超时、停止均路由到正确平台 |
| P2 独立调度 | 复用现有调度入口，持久化启动意图，逐项迁移 API 后台循环和运行恢复 | 手动与定时启动均能在进程重启后恢复。停用旧循环前后无双派发、漏启动或丢队列。监控能区分 API 与调度故障 |
| P3 单机执行闭环 | 本地制品、组件目录、共享执行环境、受信任包导入、本机执行服务、管理接口及最小监控 | 先用 str_list_constructor 验证发布、运行、停止、日志、重启和回滚，再逐个迁移普通组件。原蓝图无需编辑 |
| P4 采集器协议 | 同 wheel 子包、固定代码接口、站点清单、兼容采集入口、样本测试及首个站点 | 普通组件与新采集器共用 SDK。新站点无需 Scrapy 即可运行。输出通过原下游，混选、取消、空结果和异常策略可回归 |
| P5 管理界面与迁移 | PC 和移动端调度中心、上传、版本、审核、测试、回滚、规则采集器，逐步迁移剩余站点和组件 | 从平台新增站点无需修改后端。可定位失败版本并回退。所有原有站点能力有样本和下游对照 |
| P6 AI 与旧平台退出 | AI 生成接入同一发布链路。分别核对 Crawlab 与 Scrapy 退出条件 | 生成结果须经验证和审核。两项退出独立验收，均不以 AI 功能完成作为下线前提 |

### 必测回归场景

- 行动控制：暂停后阻止后续派发，保留当前组件和引用队列。恢复继续原行动。停止阻止后续节点，超时能收敛。重试按原快照生成新行动，保留已有适用范围。
- 计划和编排：时区、错过与重叠策略、触发去重、旧计划屏障回退、流式提前消费、子行动、调试及父子队列桥接。
- 崩溃窗口：创建后未启动、领取后未拉起、已拉起未收到响应、结果先于退出、取消与完成并发、迟到心跳、重复回调、执行服务重启。核对实际启动次数和业务输出条数。
- 制品和环境：同版本覆盖、非法压缩包、缺依赖、依赖冲突、缺浏览器资源、历史版本缺失、在途升级和回滚。旧版本与当前任务均不被覆盖。
- 采集：单站、混选、部分失败、全部失败、零条正常结束、消息部分投递失败、下游提前消费及结束信号顺序。影子验证只用隔离输出，避免重复写入生产数据。

现有测试可从 [行动调度](../csi-back/tests/service/test_action_schedule.py)、[工作流](../csi-back/tests/service/test_action_workflow.py)、[行动控制](../csi-back/tests/service/test_action_control.py)、[超时](../csi-back/tests/service/test_action_timeout.py)、[流式调度](../csi-back/tests/service/test_action_streaming_scheduler.py)、[SDK 测试](../base_components_sdk/tests) 和 [前端测试](../csi-front/tests) 开始。Python 测试使用项目的 `.venv`，P0 实测范围及复测方式见第 9 节。

### 回滚与退出

- 切换前保留上个可用版本、环境和组件路由。发现重复运行、数据缺失、提前关闭队列或业务语义变化时，暂停该组件新派发，核查在途运行，再将新行动切回已验证路径。禁止把同一运行同时派给两个平台。
- 调度进程回滚先停止新负责人并核对未完成记录，再恢复原循环。迁移字段先增后删，旧数据读取兼容期内不做不可逆清理。
- Crawlab 退出要求组件目录、制品、统计、执行、取消和历史重放均有可验证替代路径，无在途旧任务且回退演练通过。缺失历史制品时先记录受影响范围并确认处置，最后再移除凭据和 SDK 兼容逻辑。
- Scrapy 退出要求存量站点和混选场景迁移完成，旧快照有明确重放路径。可先将旧 Scrapy 工程整体放到自研平台验证，避免两项迁移相互阻塞。若共享依赖不兼容则保留原平台直至站点迁移完成。

## 8. 开发交接与决策记录

每次阶段推进后更新此处。至少记录日期、完成范围、关联提交或文件、已执行测试及结果、剩余风险、回滚入口和下一步。变更 D1 至 D6 时保留旧决定、变更原因、影响和确认记录。不要根据阶段标题推断已经实现。

| 日期 | 进展与证据 | 下一步 |
|---|---|---|
| 2026-12-15 | 完成需求整理和静态源码核对，仅新增本文。未修改运行逻辑，未验证线上部署 | P0 核实 SDK 版本差异、采集工程来源、现网组件映射与依赖，建立兼容性测试基线 |
| 2026-12-15 | P0 在主仓库 cf711c0、采集仓库 1ca8a59 基础上新增 10 个测试场景，合计 459 通过、1 跳过。仅改测试和本文，无需运行回滚 | 见 9.4。可先做 P1 兼容适配器，执行机证据补齐前保留原部署与 SDK |
| 2026-12-15 | P1 实现执行平台适配、快照及 SDK 2.8.0 可选依赖。480 通过、1 跳过。只读验证历史任务查询，未部署、未派发或取消真实任务 | 见 10.3。P2 先区分手动及定时启动意图，保留子行动和调试入口的独立约束 |
| 2026-12-15 | 用户确认 Crawlab 运行 CSI SDK 2.7.0。8 个基础组件已共用本地测试环境，清理 5 个旧组件环境。入口加载、依赖检查和 31 项组件测试通过 | 本次本地调整无需部署。P2 范围不变 |
| 2026-12-15 | P2 将启动领取与行动后台循环集中到现有调度进程。572 通过、1 跳过，未部署 | 见 11.3。先验证重启恢复和回滚，再推进 P3 单机执行 |

## 9. P0 兼容性基线（2026-12-15）

### 9.1 配置环境快照

按后端当前配置只读查询 Crawlab 组件目录和 MongoDB 的行动相关集合。结果只代表该环境的本次快照，不据此认定为生产环境。未触发行动、修改数据库、启停计划或拉取账号凭据到文档。蓝图数按当前图中直接引用该组件的未删除蓝图去重，运行数按 ComponentRun 统计，包含不同终态。

| Crawlab 组件 | 组件 ID | 本地候选源码 | 蓝图数 | 运行数 |
|---|---|---|---:|---:|
| 字符串列表构造器 | `694628946d9534925bd9f6ff` | [str_list_constructor](../base_components/str_list_constructor/main.py) | 8 | 80 |
| CSI基本通用采集器 | `694251b96d9534925bd9f6f3` | [csi_crawler](../csi_crawler/main.py) | 8 | 49 |
| 实体验证存储 | `69665f9d6d9534925bd9f910` | [data_verify_storage](../base_components/data_verify_storage/main.py) | 7 | 26 |
| HTML静态分析 | `6968a5786d9534925bd9f933` | [html_analyze](../base_components/html_analyze/main.py) | 6 | 24 |
| 媒体处理器 | `6ad1bbe797db74d4c4ba24d3` | [media_processor](../base_components/media_processor/main.py) | 1 | 7 |
| 数据存储 | `694a1a3c6d9534925bd9f70c` | [data_storage](../base_components/data_storage/main.py) | 3 | 0 |
| 条件构造器 | `694bff966d9534925bd9f711` | [conditions_constructor](../base_components/conditions_constructor/main.py) | 0 | 0 |
| 嵌入词向量生成 | `69770a796d9534925bd9fa49` | [content_embedding](../base_components/content_embedding/main.py) | 0 | 0 |

- 8 个目录项均有按职责匹配的本地入口，尚无执行机代码摘要可验证逐字一致性。[snapshot](../base_components/snapshot/main.py) 仅见于本地，未匹配 Crawlab 目录。已删除测试节点引用的 `comp_001`、`comp_002` 无目录项或已确认源码，未被当前蓝图引用，不导入正式组件目录。
- 18 个节点定义中 16 个未删除。12 个定义关联目录中的组件（含 1 个已删除定义），均配置 `csi-component` 和 `["main:run"]`。执行器补入 `run`、API 地址、运行 ID 和一次性授权。Crawlab 媒体处理器默认命令为 `run`，其余 7 个为 `csi-component`。迁移时以 CSI 冻结配置和实际派发请求为准，不能复制平台默认命令。
- 11 个未删除蓝图全部能找到所引用的节点定义。9 个未提供有效默认调度模式，另外各 1 个明确使用 barrier、streaming。2 个定时计划都未启用。55 个实例中手动 49、定时 6。执行计划 v2 无模式 22 个，v3 屏障 15 个、流式 18 个。保留 v2 屏障回退。186 条组件运行的最大 attempt 为 1。
- 蓝图组合可用于选择回归样本。6 个使用列表构造、采集、验证存储和 HTML 分析，1 个将其中的 HTML 分析换为媒体处理，1 个只含列表构造和采集，3 个只关联数据存储。此处仅统计组件集合，不推断节点顺序。复测使用脱敏样本，不重放真实写入。

### 9.2 代码、SDK 与依赖

- 采集工程是独立 Git 仓库。基线分支 main 和本地 origin/main 引用均指向 `1ca8a59ae42679d2d4d768aca55acf64417bfda3`，新增测试前工作区干净。主仓库不会自动包含该仓库中的测试，保存变更时分别处理。源码共 10 个站点标识，分别为 anwangxia、bearblog、huanqiu_news、ifeng_news、javbus、nytimes_cn_news、sdm_bbs、thepaper、twitter、wforum。P0 离线页面样本覆盖 Bearblog 列表与详情、Twitter 贴文与媒体。其余站点尚未逐站验证，P4/P5 迁移前补样本。
- SDK 源码最近涉及提交 `fa514e81`，声明 2.7.0。与 dist 中同版本 wheel 的 10 个 Python 文件逐一比较，文件集合和语法树一致。SHA-256 为 `d9d9ae387c0d43a00192509625624ab1daca264e33b952f3321e9a5437f21079`。只核对代码，不证明构建机或部署来源。
- 本地另有 3.0.0 wheel，SHA-256 为 `590b28fdaa1fe49da4e44c1f616e86e6b5aaa819db947fdbe057c1b4ec7c2dca`。元数据未声明 crawlab-sdk，存在新增模块及实现差异。来源未核实，未安装，不能据此判定 P1 已实现。
- 本地 Python 3.13.11。content_embedding、data_storage、html_analyze、str_list_constructor 的本地环境记录为从源码目录安装 SDK 2.6.0，snapshot 为 2.6.0 wheel。五者均有 crawlab-sdk 0.7.0。media_processor 要求 SDK 至少 2.7.0，不能直接复用上述旧环境作为共享环境。采集环境具备 Scrapy 2.17.0，缺少安装态 CSI SDK。
- data_storage 本地 Elasticsearch 客户端为 8.19.3，声明范围为 8.x。data_verify_storage 固定 8.19.2。共享环境可优先测试 8.19.2，本次验证存储测试借用的是 8.19.3。snapshot 还需 Playwright 浏览器资源。HTML 与媒体处理依赖 boto3。未安装、升级或锁定任何新依赖。

### 9.3 测试证据与复测方式

| 测试范围 | 结果 | 基线行为 |
|---|---:|---|
| 后端行动、组件、Reference、信号与行动告警来源 | 266 通过 | 手动启动、定时触发、快照重放、暂停恢复停止、超时、子行动、流式与屏障、派发 |
| SDK | 118 通过，1 跳过 | 正常 EOS、失败 ABORT、消息确认、日志与结果。Windows 跳过仅 Linux/Crawlab 启用的文件描述符捕获 |
| 前端行动相关 Node 测试 | 36 通过 | 行动操作、状态与移动端契约。未做浏览器端到端验证 |
| 采集工程 | 8 通过 | 原有 2 项加 6 项新测试，使用本地响应、模拟信号和消息客户端 |
| 媒体处理、实体验证存储 | 19 + 12 通过 | 本地服务、模拟存储和消息处理。额外用模拟上下文核对字符串列表构造器返回值，不计入总数 |

新增 [派发请求测试](../csi-back/tests/service/test_service_component.py) 1 项、[未取得派发权测试](../csi-back/tests/service/test_action_timeout.py) 3 组，锁定命令、参数顺序、优先级和避免重复提交。[采集测试](../csi_crawler/tests/test_collector_contract.py) 覆盖多站点正常零条、部分失败、全部失败、Item 错误覆盖站点成功、部分队列确认失败及 Bearblog 分页与正文。上述三个测试文件通过 Ruff 检查。

从主仓库根目录用 PowerShell 复测。SDK 环境缺 pytest，采集环境缺 SDK，以下仅为这两组测试补充模块搜索路径。基础组件统一使用第 9.4 节的共享环境，不再借用其他组件的依赖目录。

```powershell
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [Console]::OutputEncoding
$oldCI = $env:CI
$root = Get-Location
try {
    Set-Location "$root/csi-back"
    $env:CI = 'true'
    $files = Get-ChildItem tests/api,tests/service -File | Where-Object Name -Match '^test_(action|service_action|component|reference|subflow|service_component|debug_output|entity_content_analysis|studio|native_node|runtime_event)'
    .venv/Scripts/python.exe -m pytest -p no:cacheprovider -q --tb=short @($files.FullName) tests/service/component_signal tests/service/alert/test_action_source.py tests/core/test_permissions.py
    $env:CI = $oldCI
    Set-Location "$root/csi-front"
    node --test --test-reporter=spec @((Get-ChildItem tests/*action*.mjs).FullName)
    Set-Location "$root/base_components_sdk"
    $tempRoot = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
    .venv/Scripts/python.exe -c "import sys;sys.path.append('../csi-back/.venv/Lib/site-packages');import pytest;sys.exit(pytest.main(['-q','-rs','-p','no:cacheprovider','tests','--basetemp',sys.argv[1]]))" $tempRoot
    Set-Location "$root/csi_crawler"
    .venv/Scripts/python.exe -c "import sys;sys.path.extend(['../base_components_sdk','../base_components_sdk/.venv/Lib/site-packages']);import unittest;unittest.main(module=None,argv=['unittest','discover','-s','tests'])"
    foreach ($component in 'media_processor','data_verify_storage') {
        Set-Location "$root/base_components/$component"
        ../.venv/Scripts/python.exe -m unittest discover -s tests
    }
} finally {
    $env:CI = $oldCI
    Set-Location $root
}
```

### 9.4 执行机版本与本地测试环境

8 个基础组件共用 `base_components/.venv`，保留后端、SDK 开发及采集工程各自的环境。使用组件目录作为工作目录，避免多个 `main.py` 相互覆盖。共享环境采用 Python 3.13.11、CSI SDK 2.8.0 基础包及 Elasticsearch 客户端 8.19.2。原有 5 个组件级虚拟环境已移除。此处只统一开发测试环境，P3 的执行服务、制品和权限隔离仍需单独实现。

在仓库根目录复建时，先准备与[共享依赖清单](../base_components/requirements.txt)版本匹配的本地 wheel。下列命令仅在需要复建时使用。SDK 版本升级时同步更新依赖清单和 wheel 路径。

```powershell
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [Console]::OutputEncoding
if (-not (Test-Path base_components/.venv)) {
    base_components_sdk/.venv/Scripts/python.exe -m venv base_components/.venv
}
base_components/.venv/Scripts/python.exe -m pip install -r base_components/requirements.txt base_components_sdk/dist/csi_base_component_sdk-2.8.0-py3-none-any.whl
base_components/.venv/Scripts/python.exe -m pip check
```

项目负责人确认 Crawlab 实装的 CSI 组件 SDK 为 2.7.0。第 9.2 节的 2.6.0 是 P0 盘点时本地独立测试环境的历史记录。开发者仅在需要测试组件时更新这些环境，版本差异不代表线上组件运行不同版本。后续测试可按需更新本地组件 SDK，无需同步升级 Crawlab。部署包摘要及执行机 Python、Crawlab SDK、Scrapy 等信息仍以实际部署记录为准。

本轮只验证本地逻辑和配置环境的只读快照，没有执行生产采集、真实消息投递或远端取消。真正切换组件前还需在隔离环境验证平台接单、启动握手、取消与历史结果一致性。每次开发更新在回复末尾列出需重新部署的模块，无需部署时明确说明。

## 10. P1 执行平台边界（2026-12-15）

### 10.1 已实现的行为

- [平台适配器](../csi-back/app/service/component/backends.py) 定义 ExecutionBackend 的 submit、inspect、cancel。现有目录查询独立于执行协议，暂由 Crawlab 提供。只注册 crawlab。未知平台不会自动转交 Crawlab。
- [蓝图编译器](../csi-back/app/service/action/compiler.py) 在节点执行配置中写入 `component.execution_backends`，按组件 ID 保存平台。[普通节点执行器](../csi-back/app/service/node_executors/component.py) 仅在创建运行时复制该值，已有运行沿用自身记录。缺字段的历史计划、运行按 crawlab 读取，无需批量改写数据库。P1 只冻结平台，组件制品及环境版本仍属 P3。
- [组件服务](../csi-back/app/service/component/service.py) 领取时核对平台、状态和取消标志，沿用原有租约。行动停止、行动超时、组件超时与节点取消按运行平台路由。inspect_component_run 仅返回远端状态，不写业务终态，不增加后台轮询。
- [SDK 初始化](../csi-back/app/api/v1/endpoints/action/sdk.py) 增加 execution_backend。[Runner](../base_components_sdk/csi_base_component_sdk/runner.py) 本地运行不导入 Crawlab，远端仅对 crawlab 或未返回该字段的旧后端尝试附加上报。附加上报异常不会阻断 CSI 结果提交。Crawlab 执行机升级时使用 `csi-base-component-sdk[crawlab]`，普通环境使用基础包。保留旧执行机现有依赖，禁止直接卸载。

### 10.2 验证结果

沿用 9.3 的测试范围。后端 282 通过，SDK 123 通过、1 项 Linux 专用测试跳过，前端 36、采集 8、媒体处理 19、实体验证存储 12 通过，共 480 通过、1 跳过。后端 pytest 可加 `-p no:cacheprovider` 避免本地缓存目录权限警告。修改的 Python 文件通过 Ruff 检查。

新增用例覆盖新旧计划、未知平台、平台不匹配的领取条件、远端任务 ID 格式、停止与两类超时路由、初始化响应、旧后端上报、缺失可选依赖和附加上报异常。媒体处理本地子进程测试已移除对旧 Runner 顶层导入的模拟。

已从独立临时构建目录生成 `base_components_sdk/dist/csi_base_component_sdk-2.8.0-py3-none-any.whl`，SHA-256 为 `75687bca0804bf99aa1894c6bae9b9d3ef74f9dc1119ba33e0832f0715ba9dd4`。检查 wheel 元数据确认 crawlab-sdk 仅在可选依赖组中。使用未安装 Crawlab SDK 的采集虚拟环境、已有 pika 模块和该 wheel 运行 str_list_constructor 的 main:run 本地配置，退出码为 0。没有安装或发布软件包，构建产物受 Git 忽略规则管理。

### 10.3 部署前核查与回滚

1. 只读抽查 Crawlab 目录中的一条历史任务，适配器成功取得状态。配置环境中的 186 条 ComponentRun 均无 platform_task_id，dispatch_ref 仅为本地占位符，无法从这些记录定位具体远程任务。未猜测或回填映射。当前环境实际提交响应的结构尚未通过新派发证实。
2. 适配器兼容单任务对象、单元素数组、task_ids 单元素列表和单个 24 位十六进制 ID。无法确认唯一任务时记录警告，不取批量回执的第一项。切换前在隔离环境用可取消的测试组件记录脱敏回执结构，核对落库 ID、查询状态、取消目标、SDK 回传及平台附加上报。没有可用 ID 时继续依赖原有取消标志和 SDK 心跳，不跨平台重派。
3. 后端和 SDK 可独立回退至原部署版本。旧记录读取兼容，不需要回填或删除字段。回退 SDK 时保留原 Crawlab 依赖。P2 继续使用当前组件服务接口，禁止将后台循环迁移与切换执行平台绑在同一发布中。

## 11. P2 独立调度（2026-12-15）

### 11.1 启动和恢复边界

- 手动启动、重试和定时触发在 Reference 队列预声明成功后，将队列激活与 `start_requested=true` 写入同一条行动记录。工作台正式运行先保存运行记录和审计，再发布启动请求。子行动由父节点完成桥接后启动，调试实例不参与通用领取。
- [计划服务](../csi-back/app/service/action/schedule.py) 轮转取出待启动 ID，每组最多并发启动 8 条。只领取未删除、队列已激活、无父行动的普通独立 READY 实例。兼容缺少新字段且有字符串计划 ID 的旧定时实例，不猜测旧手动实例的启动意图。
- [行动服务](../csi-back/app/service/action/service.py) 用条件更新将 READY 改为 RUNNING 并清除请求，停止也清除请求。竞争失败者不推进节点。进程中断后由节点巡检补偿，只有未进入终态处理、无执行记录且已在 QUEUED 停留超过锁时长（默认 30 秒）的节点可按原时间戳释放。已有执行记录或远程提交结果不明时，不据此重派。
- [调度运行时](../csi-back/app/scheduler/runtime.py) 分开执行计划扫描、行动启动、运行事件、超时与节点恢复、队列维护、父子桥接，并托管实体内容分析与调试输出消费者。计划默认每 10 秒轮询，启动和事件默认每轮结束后等 1 秒。退出时给巡检最多 5 秒收尾，再取消未结束的任务，停止消费者后释放连接。API 仍可通过控制和回调路径推进业务状态。

### 11.2 本地回归

第 9.3 节命令已扩展到 P2 范围。后端 374、SDK 123、前端 36、采集 8、媒体处理 19、实体验证存储 12 项通过，SDK 的 1 项 Linux 专用测试跳过。覆盖并发领取、异常隔离、轮转、过期节点条件释放、工作台审计顺序、循环互不阻塞及消费者退出。进程生命周期测试使用模拟依赖，尚未在真实队列和 Crawlab 上做重启演练。

### 11.3 发布、验收与回滚

1. 同版部署 `csi-back-api` 与单实例 `csi-action-scheduler`。两者共用 MongoDB、Redis、Elasticsearch、RabbitMQ 配置。确认调度进程的 `SERVER_HOST` 和 `SERVER_PORT` 指向执行机能访问的 API。初始化自动创建行动复合索引，需有建索引权限，无需手工回填。前端、SDK、基础组件、采集器和 Crawlab 不变。
2. 在维护窗口暂停新请求和计划触发，等在途任务收尾，核对旧手动 READY 实例。先停旧调度，再停旧 API，启动新版 API 后启动新版调度，避免新旧后台循环重叠。调度离线时新提交的行动会等待领取。
3. 分别检查 API 的 `/health/ready` 和调度容器内的 `python -m app.scheduler healthcheck`。Redis 心跳代表计划扫描成功，不能证明每个消费者都正常。另查启动积压、运行事件、桥接及清理错误日志。
4. 隔离环境中停调度后提交手动和重试请求，重启 API 和调度，核对每条仅启动一次。再模拟定时实例已创建但未领取时重启，按触发键核对去重。覆盖领取前停止、子行动桥接、调试隔离、超时、回调和队列回收，检查任务 ID 和日志，完成第 10.3 节的派发与取消联调。
5. 回滚前暂停新输入，先用新版调度处理完待启动请求或明确停止对应行动。旧调度无法领取新手动请求。停掉两进程后一起恢复旧版本，保留数据和索引，禁止批量重置行动状态。
