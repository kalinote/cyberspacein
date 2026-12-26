# CSI 行动调度、组件执行与采集器重构计划

基线日期为 2026-12-17，计划版本为 1.36。P8 已部署并通过核心业务回归，沿用 CSI 已发布制品和原数据库。当前操作以[第 16 节部署和验收](#16-p1p8-首次手动部署与验收)为准，前期双平台设计、目录、开关和命令仅供查阅。

## 1. 后续开发从这里开始

本文件记录长期目标、设计取舍和验收条件。恢复上下文时先读本节、阶段表和末尾交接记录，再检查当前源码、工作区未提交改动及项目协作规则。若实现与文档不符，先记录差异和依据。只有通过验收的工作才能标记完成。

### P8 上线交接（2026-12-17）

- 后端 API、调度、告警、前端、审核和执行服务均已更新。运行镜像为 2.19.0-2，SDK 为 2.19.0 构建 2。7 个基础组件与 10 个生产采集器沿用原发布摘要和绑定。上线核查无阻断项，启用计划保持 0。
- 本地旧工程已删除。采集器在 `csi-collectors/`，回归测试使用固定样本。旧执行记录仅供查询，不再提供旧平台派发、凭证或回退。经用户授权，已从服务器卸载 Crawlab，删除专用容器、镜像、网络、数据目录及 1Panel 编排登记。旧库 crawlab 及其中 1,292 条结果按要求未备份即删除。共享 MongoDB 和 csi_db 保留，卸载前后均为 74 条行动、225 条组件运行及 17 条发布记录。卸载后 5 个 CSI 容器健康，部署核查无阻断项。
- 普通行动、混合采集、HTML 处理和隔离写入均完成。混合采集时纽约时报中文网曾出现 TLS 连接中断，单站复测 20 条全部成功。测试队列和两份临时索引已清理。可在行动中搜索“P8验收-1217-d82a”。未逐站验证登录态，Bearblog 和向量分析仍按此前决定暂缓。

### 已确定的需求

**2026-12-17 更新，P7 以全量重部署为准。** 保留原数据库，新部署只使用自研平台，不要求安装或启动 Crawlab、Scrapy。旧记录可以查看，不得将无法重放的快照改派给新版本。未迁移任务需明确拦截并报告。在线采集统一使用固定 HTTP 代理 `http://192.168.31.200:7890`，代理不可用时禁止直连，审核试跑继续离线。保留 JSON、JSONL、CSV、XML 文件导出，限制在专用导出目录。保留人工审核和发布流程。此前的分批上线方案只供旧环境追溯。上线验收前不对旧平台、旧库执行删除或清理。

1. 用户继续按原方式选择蓝图、配置参数、手动或定时启动、查看进度和日志、暂停、恢复、停止和重新执行。首次全量部署后统一放行，保留历史数据和旧蓝图。
2. CSI 自主管理调度、组件、代码版本与执行过程，逐步退出 Crawlab。业务 API 与后台调度可以独立启动和重启。
3. 首期只支持单机。基础组件共用一套与后端分离的执行环境，每次执行使用独立进程。暂不建设分布式 Worker、节点注册、集群选路和弹性扩容。
4. 采集开发能力随现有组件 SDK 一起发布。新采集器按站点独立管理，无需 Scrapy。10 个存量站点均有独立版本。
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

## 2. 原始基线与迁移边界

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

以下为 P4 代码型清单示例，当前仅支持文章输出。能力声明必须与站点实现一致。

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
| P7 自研平台全量部署 | 固定代理、离线审核、并发、请求重试、文件导出、旧任务拦截及上线核查 | 关闭旧入口，验证 7 个普通组件、10 个站点和 6 个关键词模式。部署检查与真实业务验收通过后恢复计划 |
| P8 退出旧平台 | 删除旧派发、凭证、回退和命令配置，移除旧工程，采集器迁至 `csi-collectors/` | 核查历史记录、17 个生产版本和真实行动。验收后已按授权卸载旧服务并删除专用数据 |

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

**2026-12-17 P7。** 新部署采用 SDK 2.19.0。旧平台开关默认关闭，历史行动不改写。旧平台任务在启动、恢复、重试、派发和凭证交换处拦截，已禁用的旧平台不能发布。新建行动继续沿用既有组件和站点 ID。站点并行采集、串行确认投递，固定代理和专用导出由统一 SDK 承担。代码仍保留旧部署兼容分支，清理时先确认第 16.8 节验收记录。按用户决定，在旧工程退出之前不更改源码目录 collectors 的名称。

本轮本地验证包括后端全量回归、SDK、桌面及移动端前端回归和生产构建、执行服务真实子进程、回环代理及 TLS 证书校验、10 个站点离线对照、混采下游存储和交付包验收。交付验证用解压后的后端 API、模拟数据库和执行心跳，18 份样本试跑通过，站点对外发送数为零，17 个生产版本经模拟发布。未连接生产站点、实际代理、业务数据库和队列，未构建或启动目标 Linux 容器。

每次阶段推进后更新此处。至少记录日期、完成范围、关联提交或文件、已执行测试及结果、剩余风险、回滚入口和下一步。变更 D1 至 D6 时保留旧决定、变更原因、影响和确认记录。不要根据阶段标题推断已经实现。

| 日期 | 进展与证据 | 下一步 |
|---|---|---|
| 2026-12-15 | 完成需求整理和静态源码核对，仅新增本文。未修改运行逻辑，未验证线上部署 | P0 核实 SDK 版本差异、采集工程来源、现网组件映射与依赖，建立兼容性测试基线 |
| 2026-12-15 | P0 在主仓库 cf711c0、采集仓库 1ca8a59 基础上新增 10 个测试场景，合计 459 通过、1 跳过。仅改测试和本文，无需运行回滚 | 见 9.4。可先做 P1 兼容适配器，执行机证据补齐前保留原部署与 SDK |
| 2026-12-15 | P1 实现执行平台适配、快照及 SDK 2.8.0 可选依赖。480 通过、1 跳过。只读验证历史任务查询，未部署、未派发或取消真实任务 | 见 10.3。P2 先区分手动及定时启动意图，保留子行动和调试入口的独立约束 |
| 2026-12-15 | 用户确认 Crawlab 运行 CSI SDK 2.7.0。8 个基础组件已共用本地测试环境，清理 5 个旧组件环境。入口加载、依赖检查和 31 项组件测试通过 | 本次本地调整无需部署。P2 范围不变 |
| 2026-12-15 | P2 将启动领取与行动后台循环集中到现有调度进程。572 通过、1 跳过，未部署 | 见 11.3。先验证重启恢复和回滚，再推进 P3 单机执行 |
| 2026-12-15 | P3 增加本机制品、执行服务、版本管理接口和状态监控。872 通过、1 跳过，未部署 | 见 12.4。仅用字符串列表构造器做首轮灰度，完成演练后再扩大范围 |
| 2026-12-15 | P4 增加 SDK 2.9.0、独立站点包、运行快照、整组路由和 Bearblog 对照。903 通过、1 跳过 | 见第 13 节。保持生产环境不变，后续 P5 开发管理界面与规则采集器 |
| 2026-12-15 | P5 首批运行中心、审核服务、规则示例和条件构造器。912 通过、1 跳过 | 见第 14 节。未部署，待验证真实环境与剩余站点 |
| 2026-12-15 | P5 双版本发布与回滚联调。复测后端 431、前端 296 通过 | 见第 14.4 节。未连接真实数据库、缓存和消息队列 |
| 2026-12-15 | P5 新增媒体处理、嵌入词向量生成和纽约时报中文网候选包。定向复测 66 项通过 | 见第 14.5 节。正式运行前核对服务绑定，保持原路由 |
| 2026-12-15 | P5 增加一层 Python 子包及剩余 3 个普通组件，定向复测 68 项通过 | 见第 14.6 节。7 个普通组件已通过临时 API 审核试跑，均未发布 |
| 2026-12-15 | P5 新增凤凰网和暗网下的栏目及关键词采集器，定向复测 44 项通过 | 见第 14.7 节。已验证样本和混合路由，未发布 |
| 2026-12-16 | P5 增加世界论坛网、澎湃新闻与 SDK 2.11.0。定向复测 228 项通过，1 项跳过 | 见第 14.8 节。14 个制品通过本地审核试跑，未发布 |
| 2026-12-16 | P5 增加环球网、3DMGAME 论坛与 SDK 2.12.0 | 见第 14.9 节。16 个制品通过本地审核试跑，未发布 |
| 2026-12-16 | P5 增加 Twitter、Javbus 与 SDK 2.13.0，完成原站点离线迁移 | 见第 14.10 节。18 个制品通过本地审核试跑，未发布 |
| 2026-12-16 | P6 首批 AI 生成文章规则，复用上传审核链路 | 见第 15 节。模拟模型与真实审核子进程联调通过，未发布 |
| 2026-12-16 | P6 增加分页规则和离线全量样本对照，SDK 2.14.0 | 见第 15.2 节。18 个 ZIP 本机试跑通过，未发布 |
| 2026-12-16 | P6 增加 JSON 接口 Python 采集器模板 | 见第 15.3 节。通过真实审核子进程离线试跑，未发布 |
| 2026-12-16 | P6 增加 JSON 接口模板全量样本对照，SDK 2.15.0 | 见第 15.4 节。18 个候选 ZIP 通过本机审核试跑，未发布 |
| 2026-12-16 | P6 增加 JSON 列表与 HTML 详情组合模板，SDK 2.16.0 | 见第 15.5 节。18 个候选 ZIP 均已离线试跑，未发布 |
| 2026-12-16 | P6 两种 JSON 模板增加显式分页 | 见第 15.6 节。沿用 SDK 2.16.0，未部署 |
| 2026-12-16 | P6 环球网、凤凰网与澎湃新闻分页验收 | 见第 15.7 节。仅新增离线回归测试和计划记录，未部署 |
| 2026-12-16 | P6 请求预算和分页停止条件 | 见第 15.8 节。仅更新前后端，未部署 |
| 2026-12-16 | P6 站点请求统计，SDK 2.17.0 | 见第 15.9 节。18 个候选 ZIP 已离线试跑，未部署 |
| 2026-12-16 | P6 失败诊断与审核请求统计，SDK 2.18.0 | 见第 15.10 节。18 个候选 ZIP 已离线试跑，未部署 |
| 2026-12-16 | P6 采集器样本调试与失败复测 | 见第 15.11 节。沿用 SDK 2.18.0，未部署 |
| 2026-12-16 | P6 复测样本与诊断对照 | 见第 15.12 节。仅更新前后端，未部署 |
| 2026-12-16 | P6 JSON 列表固定公开查询参数 | 见第 15.13 节。仅更新前后端，未部署 |
| 2026-12-16 | P6 增加 JSON POST、初始游标、联动页码、本机资源目录与两项退出核查 | 见第 15.14～15.16 节。992 项通过，1 项平台限定跳过。未部署，保留旧平台 |
| 2026-12-16 | P1～P6 首次部署手册、共享依赖版本校正和本机部署辅助包 | 见第 16 节。18 个包均重新离线试跑通过，未部署 |
| 2026-12-17 | 审核和执行服务容器化，合并 Compose 并更新辅助包 | 历史方案，已改为独立部署 |
| 2026-12-17 | 组件运行系统从后端分离，更新第 16 节、独立部署包和首次部署辅助包 | 两套 Compose 通过宿主机内网 IP、发布端口和同机目录交接。无需预建共享网络 |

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
    $tempRoot = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
    .venv/Scripts/python.exe -m pytest -p no:cacheprovider --basetemp $tempRoot -q --tb=short @($files.FullName) tests/service/component_signal tests/service/alert/test_action_source.py tests/core/test_permissions.py tests/core/test_config.py tests/core/test_system_config.py tests/api/test_system_config_endpoints.py tests/service/test_system_config_history.py
    $env:CI = $oldCI
    Set-Location "$root/csi-component-runtime"
    ../base_components/.venv/Scripts/python.exe -B -X utf8 -m component_runtime.test_runtime -v
    Set-Location "$root/csi-front"
    node --test --test-reporter=spec tests/*.test.mjs
    Set-Location "$root/base_components_sdk"
    $tempRoot = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
    .venv/Scripts/python.exe -c "import sys;sys.path.append('../csi-back/.venv/Lib/site-packages');import pytest;sys.exit(pytest.main(['-q','-rs','-p','no:cacheprovider','tests','--basetemp',sys.argv[1]]))" $tempRoot
    Set-Location "$root/csi_crawler"
    .venv/Scripts/python.exe -X utf8 -c "import sys,unittest;sys.path.extend(['../base_components_sdk','../base_components/.venv/Lib/site-packages','../base_components/data_verify_storage']);unittest.main(module=None,argv=['unittest','discover','-s','../collectors'])"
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

8 个基础组件共用 `base_components/.venv`，保留后端、SDK 开发及采集工程各自的环境。使用组件目录作为工作目录，避免多个 `main.py` 相互覆盖。共享环境采用 Python 3.13.11、CSI SDK 2.18.0 基础包及 Elasticsearch 客户端 8.19.2。原有 5 个组件级虚拟环境已移除。生产执行服务账户及权限隔离见第 12 节。

在仓库根目录复建时，先准备与[共享依赖清单](../base_components/requirements.txt)版本匹配的本地 wheel。下列命令仅在需要复建时使用。SDK 版本升级时同步更新依赖清单和 wheel 路径。

```powershell
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [Console]::OutputEncoding
if (-not (Test-Path base_components/.venv)) {
    base_components_sdk/.venv/Scripts/python.exe -m venv base_components/.venv
}
base_components/.venv/Scripts/python.exe -m pip install -r base_components/requirements.txt base_components_sdk/dist/csi_base_component_sdk-2.18.0-py3-none-any.whl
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

## 12. P3 单机执行试点（2026-12-15）

### 12.1 当前边界

- 默认 `LOCAL_COMPONENT_CATALOG` 为空，沿用 Crawlab。首个候选包是[字符串列表构造器](../base_components/str_list_constructor/manifest.json)，沿用原组件 ID。新行动在编译前从 MongoDB 的 `local_components` 读取生效版本，冻结平台、组件 ID、版本、制品和环境摘要。重试复用原快照，旧计划仍按 Crawlab 解释。切换对引用该 ID 的所有新行动生效，不需编辑原蓝图。
- [本机适配器](../csi-back/app/service/component/backends.py) 将 ComponentRun 原子更新为 DISPATCHED，以运行 ID 为平台任务 ID。执行服务按优先级和创建时间领取，跳过暂停行动。一次性引导码在领取后签发，执行服务专用凭证不会传给组件。组件使用原 SDK 回调、日志和结果路径，不执行蓝图提供的自定义命令。
- [执行进程](../csi-component-runtime/component_runtime/runtime.py) 每轮结束后等待 0.5 秒，单轮至多新领一个任务，默认并发 2。默认仅连接本机回环 HTTP 地址，Compose 模式通过 SERVER_HOST、SERVER_PORT 和 API_V1_STR 连接宿主机发布的 API。管理轮询同时上报退出、同步取消和刷新 15 秒心跳。未领取且未超时的记录在服务重启后继续等待。已领取但回执丢失、进程异常消失等情况依据原启动期限或心跳租约超时收敛，禁止自动重派。关闭服务会终止在途子进程，应先排空流量。
- P3 使用受信任管理员的离线导入工具和 CSI 管理 API。首版只接收根目录清单、入口及辅助 Python 模块，固定 `main:run`，精确匹配依赖版本。总包及解压内容各限 8 MiB、最多 64 个文件。暂不开放网页上传、不自动安装依赖。管理页面、版本差异与使用关系留到 P5。共享环境只用于审核过的代码，样本模式关闭 SDK 远程回传，不能阻止代码自行访问外部服务。

### 12.2 导入与部署

1. 用发布账户准备源码目录外的数据根目录。保留第 4 节的目录结构，另设 `catalog/catalog.json` 存放候选版本。发布账户可写制品和目录，执行账户只读制品与环境，只允许写 `runs`。生产环境用独立账户构建共享虚拟环境，确认 SDK 2.18.0 和锁定依赖，不沿用后端环境或后端配置文件。环境摘要覆盖 Python 版本、系统、架构和安装包版本，外部资源需单独核验。升级依赖后重启服务，保留原环境用于回滚。
2. 在仓库的 csi-component-runtime 目录按以下 PowerShell 示例操作。Linux 使用共享环境的 `.venv/bin/python` 和实际数据路径。源目录也可换成已审核 ZIP。先审查代码和 check 输出，人工确认摘要后执行 import。试跑使用脱敏样本，只有退出码为 0 才登记试跑通过。

```powershell
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [Console]::OutputEncoding
$python = "../base_components/.venv/Scripts/python.exe"
$cli = @("-X", "utf8", "-m", "component_runtime.runtime", "--root", "G:/CSI-Data/components")
$source = "../base_components/str_list_constructor"
& $python @cli check $source
$approved = Read-Host "请输入已审核的 SHA-256"
& $python @cli import $source --approved-sha256 $approved
if ($LASTEXITCODE -ne 0) { throw "导入失败" }
& $python @cli test 694628946d9534925bd9f6ff 1.1.8 "$source/test_config.json"
if ($LASTEXITCODE -ne 0) { throw "试跑失败" }
& $python @cli list
```

3. 本节为 P3 试点历史记录。现行审核与执行使用[独立 Compose](../csi-component-runtime/docker-compose.yaml)，配置、绑定、权限和启动方式见第 16 节。宿主机单独调试仍可使用回环地址，禁止与容器并行领取。

### 12.3 发布、停用与回滚

以下路径均相对 API 前缀。系统管理员可用，普通账号的 `operation:action:local-component:update` 权限默认关闭。API 初始化同步权限，自动创建任务领取索引，不需手工改写历史数据。

| 接口 | 操作 |
|---|---|
| GET /action/local/status | 节点读取权限。查看开关、在线状态、并发、等待数、环境和当前发布版本 |
| GET /action/local/catalog | 发布权限。查看候选清单、审核、试跑、已发布版本、修订号和审计记录 |
| POST /action/local/publish | 发布权限。请求字段见下文，修订冲突时刷新后再核对 |
| POST /action/local/poll | 专供本机执行进程，检查来源地址和独立 Bearer 凭证 |

字符串列表构造器首次切换提交 `component_id`、`operation="activate"`、`expected_revision=0`、`version="1.1.6"` 及审核通过的 `sha256`。要求执行服务在线且环境匹配。后续操作使用最新修订号。回退本机旧版时用该版本和摘要再次 activate。disable 阻止新行动选择该组件，crawlab 明确将后续新行动切回旧平台。两种操作都保留历史版本。回退系统前先切回旧平台、排空本机任务，再移除覆盖配置。禁止通过删除制品或重置运行记录回退。

### 12.4 验收记录

第 9.3 节已包含本阶段复测命令。后端 414、执行环境 4、前端 292、SDK 123、采集 8、媒体处理 19、实体验证存储 12 项通过。SDK 的 Linux 文件描述符测试在 Windows 跳过。执行测试使用真实共享环境和 SDK 子进程，通过回环模拟接口验证引导码交换、日志、输出、停止及重新创建执行服务后领取新任务。MongoDB、Redis 和发布并发条件使用模拟对象。Compose 覆盖文件已解析，尚未启动 Linux 服务或真实行动。

隔离环境上线前先完成 11.3。用相同蓝图和样本对照两平台的输出、下游和日志，核对运行记录中的制品及环境摘要。分别在领取前、领取后、运行中重启执行服务，核对超时、取消、无重复运行和历史重试。验证切换旧版及切回 Crawlab 后新旧行动各走冻结平台。确认这些行为后再扩大范围，暂不切换依赖 Reference 队列、浏览器或其他外部资源的组件。

## 13. P4 采集器协议和首站试点（2026-12-15）

### 13.1 已落地的接口

1. [采集器子包](../base_components_sdk/csi_base_component_sdk/collector) 与普通组件同属 `csi-base-component-sdk` 2.9.0。已构建并在 `base_components/.venv` 安装本地 wheel，SHA-256 为 `26169e3d710146a4c2efb41641a98ab744512d450ac41cd7c4f31e23f17fc743`。比较源码、wheel 和安装内容一致，pip check 通过。未安装新第三方依赖。HTML 解析按需使用共享环境已有的 beautifulsoup4。字符串列表构造器清单升至 1.0.1，业务代码不变，旧版 1.0.0 仍需原 2.8.0 环境。
2. 站点包仅含 [manifest.json](../csi-collectors/bearblog/manifest.json) 和 [collector.py](../csi-collectors/bearblog/collector.py)。站点 ID 使用小写字母开头的小写字母、数字和下划线，总长不超过 64。原始清单无需提供组件 ID、命令或依赖安装脚本。导入时生成 `collector_<id>` 作为 P3 目录 ID。原采集节点仍使用 `694251b96d9534925bd9f6f3`，执行服务固定调用 `csi_base_component_sdk.collector.main:run`，无需再导入一个主爬虫包。
3. 同步 `collect(ctx)` 逐条产出文章字典。可读 `site`、`mode`、`sections`、`keywords`、`page_limit`、`start_time`、`end_time`。使用 `ctx.get(url)` 取得最终地址和 UTF-8 文本，`ctx.html(url)` 取得最终地址和解析文档。长循环调用 `ctx.raise_if_cancelled()`。首站仅支持 default 模式的发现栏目，保留文章字段与原去重算法。HTML 解析器的序列化可能影响复杂页面的原文和 UUID，扩大灰度前要补充对照样本。
4. 每站最多 100 页、2000 次请求。请求间隔至少 1 秒，连接及读取超时 10 秒，单页上限 4 MiB，最多跟随 3 次重定向。只允许清单域名及子域的 HTTPS 443 请求，逐跳核对域名和实际连接地址。仅主域收到对应站点配置的 headers 与 cookies。接口约束不能隔离恶意 Python，仍需先审核代码。网络、浏览器或第三方资源有特殊要求的站点先保留旧入口。
5. [统一入口](../base_components_sdk/csi_base_component_sdk/collector/main.py) 串行执行所选站点。输出去重后的队列使用同一条消息 ID，全部确认后才计数。正常结束零条允许成功，单站异常记录类型，全部失败、投递异常、取消或超时均中止。外层 Runner 独占 EOS 和 ABORT。保留旧汇总字段，增加每站耗时 `site_seconds`。

### 13.2 选择平台与版本

行动编译时冻结已启用和已停用的站点目录。上游输入就绪后，[组件执行器](../csi-back/app/service/node_executors/component.py) 用 [选择规则](../csi-back/app/service/component/catalog.py) 确定整组平台，把实际使用的版本放入同一条 ComponentRun 的 `collector_releases`。已创建的运行沿用原平台。重试使用历史行动的节点快照。没有目录快照的旧计划仍走原平台。

| 已启用 Bearblog 后的输入 | 派发结果 |
|---|---|
| 仅 bearblog，default 模式 | 本机执行，重复选择同一站点只执行一次 |
| bearblog 和尚未迁移的 thepaper，default 模式 | 旧入口全覆盖，整组使用 Crawlab |
| 已配置代理或旧版文件输出 | 旧入口全覆盖时整组使用 Crawlab，否则阻止派发 |
| 新站点与旧站点无法由同一入口覆盖、选中停用站点或 Bearblog 关键词采集 | 组件派发前明确报错，不拆分、不静默跳过 |

旧入口能力表基于当前采集仓库源码，发布前需核对执行机版本。新站点通过清单声明能力，不需要登记到旧能力表。运行中的网络错误、制品缺失、环境不匹配不触发跨平台重试。

### 13.3 复测与后续发布

在第 12.2 节的 PowerShell 环境中执行以下命令。样本放在制品目录外，按 URL 提供脱敏页面。样本模式拒绝业务输出，缺少页面时不发网络请求。

```powershell
& $python @cli check ../collectors/bearblog
$approved = Read-Host "请输入已审核的 Bearblog 制品 SHA-256"
& $python @cli import ../collectors/bearblog --approved-sha256 $approved
if ($LASTEXITCODE -ne 0) { throw "导入失败" }
& $python @cli test collector_bearblog 1.1.8 ../collectors/samples/bearblog.json
if ($LASTEXITCODE -ne 0) { throw "试跑失败" }
```

发布前完成第 11.3、12.4 节演练。为执行服务单独配置 `CSI_COLLECTOR_RABBITMQ_HOST`、`CSI_COLLECTOR_RABBITMQ_PORT`、`CSI_COLLECTOR_RABBITMQ_USERNAME`、`CSI_COLLECTOR_RABBITMQ_PASSWORD`、`CSI_COLLECTOR_RABBITMQ_VHOST`，使用有权访问相应 Reference 队列的专用账户。仅当采集节点绑定输出时传给采集子进程，配置不完整拒绝启动。先在隔离队列验证流式下游提前消费、终态顺序、部分确认失败和停止，再通过第 12.3 节接口启用 `collector_bearblog` 1.1.6。旧入口已支持的站点可明确切回 Crawlab，其他站点应停用或回滚至可用本机版本。

第 9.3 节命令已包含 P4 对照。后端 426、SDK 139、本机执行 5、前端 292、旧采集 8、Bearblog 新旧对照 2、媒体处理 19、实体验证存储 12 项通过，共 903 项通过，SDK 的 1 项 Linux 专用测试跳过。真实子进程使用本机模拟 API 或离线样本。Bearblog 脱敏样本除采集时间外字段逐项一致，已通过真实下游校验函数。未访问真实站点、写入生产库、投递真实队列或切换运行平台。

## 14. P5 第一批管理功能（2026-12-15）

### 14.1 入口与操作边界

- 从任务管理进入[运行中心](../csi-front/src/views/action/RuntimeCenter.vue) `/action/runtime`。桌面按表格筛选，手机优先查看异常卡片，通过底部面板查看详情。可核对调度和执行心跳、排队、节点日志、错误及运行版本，按权限回到原行动。创建、定时、停止仍沿用原入口。
- [版本与审核](../csi-front/src/views/action/RuntimeLibrary.vue)提供清单差异、引用查询、审核、试跑、启用、停用和回滚。采集器引用按原统一采集节点查询，只表示潜在使用关系。发布权限 `operation:action:local-component:update` 默认关闭，仅向可信管理员授予。上传采集器后仍需配置平台标识和行动输入。
- [管理 API](../csi-back/app/api/v1/endpoints/action/management.py) 只暂存 ZIP。[审核服务](../csi-component-runtime/component_runtime/review.py) 静态校验后展示源码。管理员核对摘要、代码和脱敏样本后提交一次决定。审核服务复核摘要及环境，子进程试跑限时 60 秒，成功后登记候选，最多预览 3 条文章。启用需单独操作，使用版本修订号防止覆盖其他管理员的变更。拒绝或失败后重新上传，试跑中断先检查候选目录，避免重复执行。

### 14.2 本地验证与制品

1. 组件和采集器共用 `csi_base_component_sdk-2.10.0-py3-none-any.whl`，SHA-256 为 `805DFDF0185471CBEB37D4BDCD44053F8D2D558617C4E9FC10404775605FC129`。已安装到本地共享环境，包内 14 个 Python 文件与源码一致，pip check 通过。字符串列表构造器和 Bearblog 清单升至 1.1.0，新增条件构造器 1.0.0，保留原业务代码。
2. [规则示例](../csi-collectors/example_news) 将 manifest.json、rules.json 直接放在 ZIP 根目录，上传后使用[脱敏样本](../csi-collectors/samples/example_news.json)。包和解压内容各限 8 MiB，样本限 1 MiB，仅允许普通值，采集样本禁止绑定输出。规则首版只支持默认文章模式，按 CSS 选择器解析链接、翻页、标题、正文和栏目。示例域名仅供离线测试，暂不支持时间范围。
3. 第 9.3 节回归共 912 通过。后端 429、前端 295、SDK 139、本机运行 8、旧采集 8、Bearblog 对照 2、媒体处理 19、实体验证存储 12。Windows 跳过 1 项 Linux 专用测试。规则示例和条件构造器通过真实子进程试跑。前端构建通过，模拟接口下以 1440 和 390 像素宽度检查运行详情、版本管理、上传和审核提交。

### 14.3 后续部署与验收

1. 当前未部署。先在隔离环境完成第 11～13 节的调度重启、执行服务和真实队列演练。统一更新前端、API、独立调度、共享环境、本机执行服务及候选制品，增设单实例审核服务。保持 Crawlab、其 SDK 2.7.0 和旧 Scrapy 工程可用。
2. 按第 16 节准备目录和权限。API 可写 staging、只读 catalog。审核、执行使用独立的组件 Compose 启动。
3. 审核容器禁止访问网络，只试跑可信代码。验证心跳、拒绝、超时、预览、启用及回滚。保留在审记录及审计依据。
4. 逐站补全脱敏样本、旧版输出及下游对照，再按组件和站点逐步切换。全部验收前保留旧链路。

### 14.4 P5 发布与回滚联调（2026-12-15）

- [发布流程测试](../csi-back/tests/api/test_action_release_flow.py)已包含在第 9.3 节后端命令内。使用临时目录、FastAPI 行动路由、响应中间件和组件共享环境的审核进程。缺少共享环境时会跳过这两项测试，验收时需确认实际执行。
- 以 example_news 构造两个版本，验证审核后不自动发布、重复审核被拒、执行服务离线禁止发布、升级后旧修订失效、回滚至原摘要、停用及历史记录。拒绝审核和离线样本缺页均未写入候选目录。
- 前端构建通过。使用 Chromium 在 1440 与 390 像素宽度将上传、审核、目录和发布请求转给上述测试路由，两个宽度均完成 1.0.0 → 1.1.0 → 1.0.0。手机卡片增加版本与摘要。目录接口返回旧入口已登记站点，未登记站点隐藏切回操作，后端继续校验。
- 本次模拟登录、无关页面请求、MongoDB 发布集合和 Redis 心跳，审核进程按阶段运行一次。下一步在隔离环境验证真实权限、并发条件更新、跨账户目录权限、常驻服务重启和队列消费。不得把离线发布结果作为生产切换依据。

### 14.5 P5 普通组件与第二个站点（2026-12-15）

| 1.0.0 候选包 | 上传 ZIP 根目录文件 | 离线样本与验证范围 |
|---|---|---|
| [媒体处理器](../base_components/media_processor) | manifest.json、main.py、processor.py | 同目录 offline_sample.json 仅使用空媒体列表。另用本机回环服务验证实际下载、哈希和对象写入 |
| [嵌入词向量生成](../base_components/content_embedding) | manifest.json、main.py、embedding.py | 同目录 offline_sample.json 验证空文本透传。另用本机模拟向量服务验证非空文本输出 |
| [纽约时报中文网](../csi-collectors/nytimes_cn_news) | manifest.json、collector.py | [两页样本](../csi-collectors/samples/nytimes_cn_news.json)和[新旧对照](../csi-collectors/test_nytimes_cn_news.py)。默认中国栏目，沿用旧栏目表，只支持默认模式，旧实现未按时间筛选。样本除采集时间外全部字段相同，包含正文、去重键及备用字段。其他 HTML 结构仍可能有序列化差异 |

两个普通组件保留旧业务代码。不得打包 .env、样本和凭据。审核模式拒绝 data_in，不注入服务配置。正式运行时仅在执行账户环境中配置 `CSI_COMPONENT_BINDINGS`，指向仓库和制品目录外的受限 JSON 文件绝对路径。顶层键是上传 ZIP 的完整 SHA-256，值是下列变量的字符串字典。新包需要单独授权，保留在途和可回滚版本的绑定。服务账户共享，仍只运行已审核的可信代码。

- 两个组件均须配置 `RABBITMQ_HOST`、`RABBITMQ_PORT`、`RABBITMQ_USERNAME`、`RABBITMQ_PASSWORD`、`RABBITMQ_VHOST`。目前执行器启动前无法区分下发的输入模式，普通值任务也要求完整配置，避免回落到默认队列账户。
- 媒体处理器还需 `COS_ENDPOINT`、`COS_ACCESS_KEY`、`COS_SECRET_KEY`、`COS_BUCKET`，可选 `COS_REGION`、`COS_BASE_URL` 和 `DOWNLOAD_PROXY`。
- 向量组件还需 `ML_SERVICE_BASE_URL`，可选 `EMBEDDING_CONCURRENCY`。不允许额外环境变量。

启用前按第 12.2 节准备命令变量，在执行账户环境预检。网页发布不检查服务绑定。预检只核对制品、环境和配置格式，仍需隔离队列及专用测试服务联调。

```powershell
& $python @cli check-bindings 6ad1bbe797db74d4c4ba24d3 1.0.8
if ($LASTEXITCODE -ne 0) { throw "媒体处理器绑定检查失败" }
& $python @cli check-bindings 69770a796d9534925bd9fa49 1.0.8
if ($LASTEXITCODE -ne 0) { throw "向量组件绑定检查失败" }
```

本批复测本机运行 9、管理及发布接口和本机组件 22、媒体处理 19、实体验证存储 12、两个站点新旧对照 4 项。未访问真实站点或业务服务。后续优先支持带 Python 子包的受控制品，迁移实体验证存储、HTML 静态分析及数据存储。snapshot 尚无对应目录 ID。原 10 个站点中 Bearblog 和纽约时报中文网已完成样本对照，其余 8 个待迁移，规则示例不计入站点数。

### 14.6 P5 子包与剩余普通组件（2026-12-15）

普通组件清单可选 `packages`，例如 `["validator"]`。只允许一层显式声明的 Python 包，每包须包含 `__init__.py`。归档只包含根目录清单、根目录 Python 文件和声明包内的 Python 文件。旧平铺制品和采集器格式保持不变。打包、审核与执行时核对目录、文件、依赖和摘要。试跑前仍需人工审核全部代码。

本地已生成 `base_components/dist` 下的 7 个组件 ZIP 和 `collectors/dist` 下的两个站点及规则示例 ZIP。dist 由 Git 忽略。使用第 12.2 节的命令变量从源码重建时将输出写入新路径，pack 拒绝覆盖已有文件。以下示例只生成 ZIP，不导入或发布。

```powershell
$out = Join-Path $env:TEMP ([guid]::NewGuid().ToString())
New-Item -ItemType Directory -Path $out | Out-Null
foreach ($name in 'html_analyze','data_verify_storage','data_storage') {
    & $python @cli pack "../base_components/$name" "$out/$name-1.0.8.zip"
    if ($LASTEXITCODE -ne 0) { throw "组件打包失败 $name" }
}
```

本批三个候选版本均为 1.0.0。上传后选择各自目录的 offline_sample.json。执行器按制品摘要加载第 14.5 节所述的五个 RabbitMQ 变量和下列服务绑定。发布前用 `check-bindings` 检查版本，再测试实际连接。

| 组件 | 审核试跑内容 | 正式运行的附加绑定 |
|---|---|---|
| [HTML 静态分析](../base_components/html_analyze) | 加载 analyzer 子包，提取文本并净化 HTML | 1.0.13 起只需队列，媒体处理接在其后 |
| [实体验证存储](../base_components/data_verify_storage) | 加载 validator 子包，使用普通值 documents 数组构造内存消息，执行原校验、分组与确认，模拟 Elasticsearch 批量写入 | ELASTICSEARCH_URL、ELASTICSEARCH_USERNAME、ELASTICSEARCH_PASSWORD。按实际索引设置 ELASTICSEARCH_VECTOR_DIMS |
| [数据存储](../base_components/data_storage) | 使用内存消息和固定临时文件执行原写入、读回、内容比对及批量确认 | 默认仅 RabbitMQ。按需完整配置下列目标组，未配置目标在读写前拒绝 |

- MongoDB 使用 MONGODB_HOST、MONGODB_PORT、MONGODB_USERNAME、MONGODB_PASSWORD、MONGODB_DATABASE。Elasticsearch 使用 ELASTICSEARCH_HOSTS、ELASTICSEARCH_USERNAME、ELASTICSEARCH_PASSWORD。Redis 使用 REDIS_HOST、REDIS_PORT、REDIS_PASSWORD、REDIS_DB。
- 文件模式需预建专用持久化目录，用 CSI_STORAGE_DIRECTORY 指向其绝对路径。使用容器时填 /srv/csi-storage，确保执行账户有写权限。目标名称只允许目录内的相对路径。切换前检查历史蓝图中的绝对路径及既有文件，未完成数据迁移时仍走 Crawlab。
- HTML 的 safe_raw_content 与旧实现一致，可能保留部分内联脚本。展示时不得将其当作可直接执行的可信 HTML。
- 本次复测本机运行 11、管理及发布接口和本机组件 22、媒体处理 19、实体验证存储 12、两个站点新旧对照 4 项。另用临时 API、模拟鉴权和真实审核进程逐一验证 7 个普通组件 ZIP 的源码列表与试跑结果，未触发发布。
- 后续单独更新 csi-component-runtime 目录，重启审核和本机执行服务，再导入候选包。下一批按第 9 节继续剩余 8 个站点的样本和下游对照。真实队列、存储、跨账户权限和故障重启仍待隔离环境验收，保留原平台。

### 14.7 P5 栏目与关键词双模式站点（2026-12-15）

| 候选包 | 支持范围 | 审核样本 |
|---|---|---|
| [凤凰网](../csi-collectors/ifeng_news) 1.0.0 | 默认资讯及原有 10 个栏目、动态信息流翻页、关键词搜索、内嵌 JSON 正文回退 | [ifeng_news.json](../csi-collectors/samples/ifeng_news.json) |
| [暗网下](../csi-collectors/anwangxia) 1.0.0 | 独家报道、关键词搜索、翻页、作者、标签和点赞数 | [anwangxia.json](../csi-collectors/samples/anwangxia.json) |

- 两个 ZIP 位于 collectors/dist。重建时使用第 14.6 节的 pack 命令，将输入改为对应站点目录。每个包只含 manifest.json 和 collector.py。样本默认为 default，将 config.crawler_type 改为 keyword 可复测同一份样本的搜索路径。沿用旧实现，两站均无时间范围过滤。无效搜索响应或正文缺失会报告失败，避免把页面异常记为正常的空结果。
- [新旧对照](../csi-collectors/test_news_modes.py)对两站的两种模式各使用两页合成数据。除采集时间外，全部字段与原 Scrapy 回调一致，去重键通过下游校验器核对。覆盖页数上限、重复详情、外站过滤和异常搜索响应。未检查真实页面或实时接口的变化。
- 本机运行 12 项、管理与发布接口及组件路由 24 项、四站离线对照 8 项通过。另用临时 API 和真实审核进程试跑两个 ZIP，各预览两条记录。两站均启用时关键词任务可整组本机执行，混选尚未迁移的澎湃新闻时整组走 Crawlab。发布、回滚及真实队列验收仍按第 13～14 节执行。
- 尚余 wforum、thepaper、huanqiu_news、sdm_bbs、twitter、javbus。下一批先核对世界论坛网的 GBK 搜索参数、响应编码和澎湃新闻的 JSON POST 请求需求。SDK 2.10.0 当前仅支持 HTTPS GET 和 UTF-8 响应。升级前同步评估环境锁、旧制品回滚和队列输出协议。

### 14.8 P5 中文编码和 JSON 分页（2026-12-16）

- [世界论坛网](../csi-collectors/wforum) 1.0.0 支持原三个栏目及关键词搜索。搜索参数按 GBK 编码，详情时间缺失时取列表时间。[样本](../csi-collectors/samples/wforum.json)覆盖两页和两种入口。沿用旧版行为，GBK 不可表示的关键词字符会被忽略。
- [澎湃新闻](../csi-collectors/thepaper) 1.0.0 支持要闻及关键词搜索。[样本](../csi-collectors/samples/thepaper.json)覆盖同一 URL 上不同的 JSON 请求体。栏目翻页需要 hasNext 和 startTime，搜索指定页数时沿用旧版按页数继续的逻辑。时间戳按执行机本地时区转换，切换前核对与旧执行机一致，否则日期与去重键会变化。
- 两站均使用采集协议 1.1。原协议 1.0 继续默认使用 UTF-8 GET。新协议可在 get 或 html 指定 `encoding="auto-cn"`，识别响应头中的 GB2312、GBK 和 GB18030，其他响应先尝试 UTF-8，再尝试 GB18030。调用 `ctx.post_json(url, payload)` 只允许 JSON 对象，限制请求体 64 KiB，拒绝重定向，沿用域名、地址、频率、取消和响应大小检查。离线样本中每个 POST 地址映射到 request、response 对象对的数组，按完整请求体精确匹配，字段顺序不影响匹配。缺失和重复匹配都报错。
- SDK 2.11.0 wheel 的 SHA-256 为 `A36826EAFA0C2121BD5C1FEF8C2DEDF0C27BFDCCFA014DD687D43BB5E1C5C477`，14 个 Python 文件与源码及本地共享环境一致，pip check 通过。未增加第三方依赖。

| 新环境中的制品 | 版本 |
|---|---|
| 字符串列表构造器、Bearblog | 1.1.1 |
| 其余 6 个普通组件、纽约时报中文网、凤凰网、暗网下、规则示例 | 1.0.1 |
| 世界论坛网、澎湃新闻 | 1.0.0 |

本地已在各自 dist 目录保留旧版和新版 ZIP。共享环境摘要变化后旧发布快照不能直接复用。已有本机部署时先将新行动切回旧平台或停用，排空在途任务，保留原虚拟环境、执行与审核程序、目录和绑定。准备新的共享环境，同步更新审核和执行程序，按新 SHA-256 配置服务绑定并重新审核、试跑、预检和启用。跨环境回滚需排空后恢复旧环境和对应服务程序，再启用匹配的旧制品。首次部署直接使用上表版本。Crawlab 继续使用 2.7.0。

复测 SDK 141、后端路由及管理 26、本机运行 12、六站对照 10、旧采集工程 8、媒体处理 19、实体验证存储 12 项通过。Windows 跳过 1 项 Linux 文件描述符捕获测试。临时 API 和真实审核子进程验证全部 14 个新 ZIP，无发布操作。两个新增站点在合成样本中除采集时间外与原回调输出一致。未访问真实网站、数据库和生产队列。剩余 huanqiu_news、sdm_bbs、twitter、javbus，后续先评估环球网的媒体处理和论坛实体的下游协议。

### 14.9 P5 图片内嵌与论坛实体（2026-12-16）

- 环球网 `huanqiu_news` 和 3DMGAME 论坛 `sdm_bbs` 均为独立 Python 制品，只支持原有默认采集模式。站点代码不依赖 Scrapy。原行动操作与旧平台路由保持不变。
- 环球网按栏目和每页 24 条的偏移量取列表，在内嵌图片前计算文章去重键。协议 1.2 新增 `ctx.image_data_uri(url, referer)`，沿用域名和请求预算限制，不转发 Cookie。单图上限 4 MiB，单篇最多处理 64 个不同图片地址，内嵌数据合计限制为 8 MiB。重复地址复用结果，下载发生网络错误时保留原链接。离线样本按绝对地址提供 content_type 和 base64。
- 论坛保留主帖、回复和精选帖，跨页保持主题及父帖关系，跳过仅作者可见的隐藏内容。协议 1.2 的 Python 采集器可声明 `{"type":"forum","schema_version":"1.0"}` 输出，校验主题、父帖、类型及楼层。旧协议 1.0 和 1.1 仍可读取。前端审核空结果提示按实体区分帖子与文章。
- 共享环境使用 SDK 2.12.0，wheel SHA-256 为 `7EB64B59372AFDAD9EDD63D5D57814AD23CDFC0A4B0CDAA67EAC1C957D35AFA9`。14 个 Python 文件与源码、安装副本逐字节一致，pip check 通过。未新增第三方依赖。

| SDK 2.12.0 配套候选制品 | 版本 |
|---|---|
| 字符串列表构造器、Bearblog | 1.1.2 |
| 其余 6 个普通组件、纽约时报中文网、凤凰网、暗网下、规则示例 | 1.0.2 |
| 世界论坛网、澎湃新闻 | 1.0.1 |
| 环球网、3DMGAME 论坛 | 1.0.0 |

首次部署采用本节版本。已启用旧版自研环境时沿用第 14.8 节的排空和回滚流程，同步更新审核及执行服务、共享环境，按新制品摘要重新配置绑定、试跑并预检。前端更新只涉及审核提示。本批无需单独更新后端 API、调度器、Crawlab 或旧采集工程。生产暂不部署，首次上线仍需汇总此前各阶段的部署项。

本地复测通过 SDK 143、前端 296、后端 26、本机运行 12、八站对照 13、旧采集工程 8、媒体处理 19、实体验证存储 12 项。Windows 跳过 1 项 Linux 文件描述符测试。临时 API 配合真实审核子进程试跑 16 个 ZIP，均为 tested，未发布。两站合成样本除采集时间外与原回调输出一致。未验证真实网站、数据库或业务队列。

下一步评估剩余 twitter 和 javbus 的旧入口、认证配置、实体协议和离线样本覆盖。切换前还需用隔离队列验证媒体大小、论坛回复关联和实际入库。

### 14.10 P5 最后两个站点及上线边界（2026-12-16）

原目录 7 个普通组件、10 个旧站点和 1 个规则示例均有独立候选制品。原采集组件继续作为业务入口，站点由统一 Runner 按冻结版本加载。10 个站点的新代码不依赖 Scrapy，历史兼容测试仍需旧工程。生产继续保留原平台。

- Twitter 默认模式兼容 `tweet_ids`、`tweet_urls`，支持贴文去重和时间筛选。关键词模式保留 `search_query_id`、`search_product`、`search_features`、长文、游标分页和跨关键词去重。媒体按旧格式输出原图、视频及封面清单。协议 1.3 增加 `post` 输出，审核预览展示正文摘要。
- Twitter 关键词任务的本机运行需要 `resources_config.twitter.headers.Authorization` 和有效登录 Cookie（auth_token、ct0）。新制品不内置旧网页客户端授权头。缺少授权头的旧站点组合在派发前整组回退 Crawlab。已选本机但登录态无效时该站失败，不自动向旧平台重复投递。公开详情请求不携带主站凭据。离线样本不需要真实授权。
- Javbus 兼容原版块与关键词表单搜索，连续关键词提交至少间隔 90 秒。主帖 parent_id 沿用主题编号，普通回复指向主帖，点评指向被点评楼层。协议 1.3 允许主帖指向主题或自身，1.2 校验保持原样。列表与主题分页分别受页数和总请求预算约束，需核对历史长主题的覆盖范围。
- 协议 1.3 的会话只向清单首域名发送平台凭据并更新 Cookie。表单 POST 仅允许同站 302/303 转为 GET，禁止重放。相同地址的离线样本使用 `get` 保存页面，`post` 保存按 request 匹配的 response 列表，见 [论坛样本](../csi-collectors/samples/javbus.json)。
- 共享环境 SDK 2.13.0 wheel 的 SHA-256 为 `C78D2304C6948D7456CA343185D0B1DD08D562E132E93C1C5B1705208AE646F6`。源码、wheel 和安装副本的 14 个 Python 文件一致，pip check 通过，未引入第三方依赖。

| SDK 2.13.0 配套候选制品 | 版本 |
|---|---|
| 字符串列表构造器、Bearblog | 1.1.3 |
| 其余 6 个普通组件、纽约时报中文网、凤凰网、暗网下、规则示例 | 1.0.3 |
| 世界论坛网、澎湃新闻 | 1.0.2 |
| 环球网、3DMGAME 论坛 | 1.0.1 |
| Twitter、Javbus | 1.0.0 |

复测通过 SDK 145、前端 296、后端 26、本机运行 12、十站对照 16、旧采集工程 8、媒体处理 19、实体验证存储 12 项，合计 534 项。Windows 跳过 1 项 Linux 文件描述符测试。前端构建通过。两站两种模式均使用合成样本对照旧回调，核对除采集时间外的输出及下游校验。临时 API 配合真实审核子进程验证 18 个 ZIP 均为 tested，未发布。

首次部署汇总 P1～P5，采用本节制品版本。已有自研环境按第 14.8 节排空和回滚，更新运行行动节点的后端进程、前端、审核与执行服务和共享环境。重新核对制品摘要、服务绑定、审核与预检。Crawlab 保留 SDK 2.7.0，旧 Scrapy 工程不改动。

下一阶段按 P6 推进 AI 生成与既有上传审核链路对接。退出旧平台前单独验证实际站点和授权、代理和文件输出的回退需求、隔离队列与数据库入库、停止恢复和分批回滚。当前离线结果不能作为生产切换依据。

## 15. P6 AI 生成与旧平台退出

### 15.1 首批文章规则（2026-12-16）

- 在后端配置 `COLLECTOR_AI_MODEL_ID`，值为 `agent_models` 中已配置的兼容聊天补全接口的模型 ID。默认留空，不调用模型、不显示入口。沿用本机组件目录、审核目录和发布管理员权限 `operation:action:local-component:update`。本批只需更新后端 API 和前端，已有 P5 环境继续使用第 14.10 节的服务、SDK 和制品。首次部署仍需汇总此前各阶段。
- 调度中心 → 上传审核 → AI 生成规则。PC 并排提供列表及详情 HTML 片段，移动端依次填写站点栏目、列表片段、详情片段与授权确认。可粘贴或读取本地文件。首批仅支持单栏目、同站 HTTPS、首屏、默认模式的文章采集，不含脚本执行、自动抓取样本、登录、分页和任意 Python 生成。
- 管理员须先移除凭据和个人信息。原始片段由 CSI 后端处理，保留有限标签与可用类名，去掉原始内容、真实链接和脚本。模型仅收到标签、父级标签、出现次数、段落数、作用域及固定语义提示，不传入原始类名、站点地址或正文。模型只能选择链接、标题和正文的候选编号。返回额外字段、越界编号或标题与正文指向同一节点时拒绝创建。
- `POST /action/local/collector-drafts` 生成固定的 manifest.json 和 rules.json，记录来源、提交人和模型 ID，进入既有静态校验与人工审核。建议样本在审核详情预填，所有文章链接合并为一个占位地址。占位样本只证明基本结构可解析，审核人应替换成含多个不同链接的脱敏页面，核对标题、正文、链接覆盖率和去重结果。审核、试跑和启用仍为独立步骤。
- 复测后端 38 项、前端 297 项通过。使用模拟模型和临时目录运行真实审核子进程，验证生成、静态校验、人工批准、离线试跑和未自动启用。Chromium 在 390 和 1440 像素宽度使用模拟接口验证两套表单提交。没有访问真实站点、调用实际模型或部署生产。

### 15.2 分页与全量对照（2026-12-16）

- 在 AI 生成规则中勾选多页，PC 端并排提供两页列表，移动端增加独立的第二页输入步骤。首页须含唯一的下一页链接，列表片段应去掉菜单和无关链接。模型仍只接收匿名统计，额外选择下一页编号。分页链接与文章链接重叠时拒绝生成。
- 两页共用地址映射，同一文章跨页重复出现时保留同一占位地址，预期覆盖片段中的全部同站非分页链接。生成样本最多含 100 个不同文章地址，共用一份详情结构。它只能验证结构，发布前仍需替换成有差异的脱敏详情并填写内容预期。试跑两页不限制实际执行时的采集页数。
- 审核样本可参考 [规则示例](../csi-collectors/samples/example_news.json)。在 config 中设置 `rule_expectations.pages` 为顺序明确的完整列表页地址数组，`articles` 为详情地址到预期对象的映射。空对象只检查地址和非空内容，`title` 校验完整标题，`contains` 校验正文包含文字。适用于离线规则采集器，支持 1～100 页和 1～1000 篇，受 1 MiB 审核样本上限约束。AI 分页草稿审核要求保留至少两页预期。旧样本不声明预期时沿用原流程。
- 实际试跑对照全部记录，预览仍只显示前三条。漏采、误采、页序异常、标题或正文不符均阻止登记试跑通过。重复文章链接按去重次数提示，不单独判失败。审核详情最多展示前 20 项问题和 10 个重复地址，省略查询参数。失败后修改样本或规则，重新提交审核。
- 本地通过 SDK 145、前端 297、后端 39、运行服务 12、十站对照 16 项。Windows 跳过 1 项 Linux 专用测试。前端构建成功，Chromium 使用模拟接口在 390 和 1440 像素宽度验证分页表单。模拟模型和真实审核进程验证两页去重、拒绝缺失预期的分页提交，以及第四篇内容错误、第五篇漏采和导航误采均阻止进入发布目录。未使用真实模型、站点或生产服务。

| SDK 2.14.0 配套候选制品 | 版本 |
|---|---|
| 字符串列表构造器、Bearblog | 1.1.4 |
| 其余 6 个普通组件、纽约时报中文网、凤凰网、暗网下、规则示例 | 1.0.4 |
| 世界论坛网、澎湃新闻 | 1.0.3 |
| 环球网、3DMGAME 论坛 | 1.0.2 |
| Twitter、Javbus | 1.0.1 |

SDK 2.14.0 wheel SHA-256 为 `AB8815E4C74E93B514A4B8DDBDE1211750C1D797AD0C6893E3581F48BA8D7E5E`，14 个源码文件与 wheel 和共享环境安装副本一致，pip check 通过。18 个 ZIP 均完成本机审核试跑。首次部署采用本节版本并汇总此前各阶段。已部署 P5 时按第 14.8 节排空，先同步升级 SDK、审核和执行程序，重新配置制品摘要绑定、审核和预检，再启用新版 API 与前端。旧审核程序无法执行全量对照。

### 15.3 JSON 接口 Python 模板（2026-12-16）

入口为调度中心 → 上传审核 → AI 生成采集器。默认仍为 HTML 规则。选择「JSON 接口 · Python」可用已授权的接口响应生成独立 ZIP，其中只有 manifest.json 和 collector.py。PC 端支持并排填写两页响应，手机端按站点、响应、确认分步填写。切换模板时保留各自输入并重置授权确认。

- 适用于同站 HTTPS GET 直接返回标题、链接及完整正文的文章列表，起始地址不含查询串。每页样本最多 65536 字符，每页保留一个含 1～100 条记录的对象数组，可以是根数组或最多两层对象中的数组。标题、链接和正文必须是记录上的非空字符串。链接支持同站绝对地址及以 /、./、../ 或 ? 开头的相对地址。
- 分页时提供首页和第二页两个响应，默认地址模式要求首页数组外层有唯一含 next 的非空地址字段。显式分页见第 15.6 节。正式运行按 SDK 页数限制跟随同站下一页，遇到重复分页地址停止，文章按去除片段的完整地址去重。暂不支持独立详情请求、POST、关键词和时间过滤。
- API 请求的 template 为 json_feed，listing 与可选的 second_listing 为 JSON 文本，detail 留空。模型仅收到公共非空文本字段的语义提示、长度分组与链接特征，只可返回三个不同的字段编号。平台在本地解析路径并填充固定代码模板。提交前需脱敏，站点名称、地址、栏目及所选字段名会写入源码。样本替换真实链接与正文，保留分页和重复关系。
- 上传记录标记 ai_json_feed。审核人须检查源码和 CONFIG，确认后才按 SDK 1.3 采集协议离线试跑，正式发布另行确认。当前 Python 模板使用原有前三条预览，第 15.2 节的全量对照仅适用于规则型制品。占位数据不能证明字段语义正确，建议替换为含不同标题和正文的脱敏样本。
- 定向复测后端 40 项、前端 298 项通过，前端构建成功。Chromium 使用模拟接口在 390 与 1440 像素宽度提交 HTML 和 JSON 两种分页模板。真实审核子进程验证嵌套数组跨页去重、替换样本后根数组的链接与全文映射，未自动发布。
- 本批更新后端 API、前端，复用 COLLECTOR_AI_MODEL_ID、SDK 2.14.0 和第 15.2 节的审核及执行环境。无需为本批重打已有 ZIP。首次部署仍需汇总 P1～P6。未调用真实模型或线上站点，未切换生产。

### 15.4 JSON 接口全量对照（2026-12-16）

新生成的 JSON 接口草稿在建议样本 config 中附带 `article_expectations`。审核详情在批准前显示预期页数、文章数及核对标题和正文的篇数。样本缺页、响应不是 JSON 文本、预期缺失时可先修正再提交。旧草稿及原手工上传流程不强制补预期。HTML 规则继续使用 `rule_expectations`。

- `pages` 按顺序列出接口 GET 地址，`samples[站点标识][地址]` 为 JSON 响应字符串。只适用于每次 GET 都读取列表的模板。新草稿至少保留生成时的页数。若扩展至更多页，请同步修改 config.page。保持列表地址和文章地址互不重叠。
- `articles` 的键为去掉片段后的完整文章地址，值可含 title（完整标题）及 contains（原始正文片段），空对象只检查地址和非空内容。上限 100 页、1000 篇、1 MiB 样本。占位地址和占位文字应与脱敏响应一同替换。审核人需独立检查字段映射，自动生成的占位样本无法证明真实字段含义。
- SDK 2.15.0 在离线模式下对照实际请求顺序和逐条输出，前三条预览限制保持不变。模板主动去重仅计数，重复输出、漏采、误采、页序和内容不符均阻止登记。预期存在但报告缺失也按失败处理。站点样本为 null 时拒绝试跑，避免误用在线请求。线上任务不加载对照配置。
- 定向复测 SDK 146、后端 40、前端 299、本机运行 12、十站对照 16，共 513 项通过。Windows 跳过 1 项 Linux 专用测试。前端构建通过，Chromium 在 390 和 1440 像素宽度验证预期缺失及恢复。使用模拟模型和真实审核子进程验证跨页去重、手工替换根数组样本以及第四篇内容错误、第五篇漏采和额外误采。未访问真实网站、模型或生产队列。

| SDK 2.15.0 配套候选制品 | 版本 |
|---|---|
| 字符串列表构造器、Bearblog | 1.1.5 |
| 其余 6 个普通组件、纽约时报中文网、凤凰网、暗网下、规则示例 | 1.0.5 |
| 世界论坛网、澎湃新闻 | 1.0.4 |
| 环球网、3DMGAME 论坛 | 1.0.3 |
| Twitter、Javbus | 1.0.2 |

SDK 2.15.0 wheel SHA-256 为 `9B125353678965B239340D790295FF7CE131649C64C1DB553D10F585E19EDB42`。15 个 Python 文件与源码及共享环境安装副本一致，pip check 通过。18 个 ZIP 均完成本机审核试跑。首次上线按本节版本汇总 P1～P6。若已有自研环境，按第 14.8 节排空，先更新审核和执行服务及共享 SDK，再更新后端 API、前端，按新制品摘要重新绑定、审核、预检与启用。旧版审核服务无法验证 JSON 对照报告。保持生产和旧平台现状。

### 15.5 JSON 列表接口与 HTML 详情组合（2026-12-16）

调度中心 → 上传审核 → AI 生成采集器 → JSON 列表 + HTML 详情。适用于同站 HTTPS GET 接口提供详情链接、正文位于静态 HTML 页的站点。仍需管理员确认授权并脱敏，原两种模板继续可选。

1. 提供接口地址、首页 JSON 和一篇带标题及正文的 HTML 片段。列表可只有链接字段。分页时再提供第二页 JSON，路径、同站要求及默认 next 地址约束见第 15.3 节，显式分页见第 15.6 节。暂不处理跨站详情、POST、动态渲染及独立登录流程。
2. API 使用 `template=json_html`，参数 `listing`、可选 `second_listing` 为 JSON 文本，`detail` 为 HTML。模型仅接收匿名字段与结构统计，分别选择 JSON 链接字段和 HTML 标题、正文的候选编号。平台把已验证的配置写入独立 manifest.json 和 collector.py。审核来源为 ai_json_html。
3. 读取每一页列表后，先解析相对地址、移除片段并去重，再请求详情。详情自动识别 UTF-8 和常用中文编码。保留正文 HTML 和纯文本，去重键沿用 URL 与原始正文摘要。列表和详情共享请求预算、取消及域名限制。
4. 试跑使用 `article_expectations`。pages 只列 JSON 接口地址，articles 按独立详情地址填写预期，samples 下同时提供列表 JSON 文本和每篇详情 HTML。生成时复用一份脱敏详情片段，审核时应逐篇替换并修改 title、contains，正文片段按提取的文本核对。SDK 2.16.0 的 `ctx.html(url, detail=True)` 单独统计详情请求，重复请求、漏采、缺失详情、标题或正文未匹配均阻止登记通过。正常重复链接在请求前去重。
5. 本地定向复测 SDK 147、后端 41、前端 300、本机运行 12、十站对照 16，共 516 项通过。Windows 跳过 1 项 Linux 专用测试。前端构建成功，Chromium 以 390 和 1440 像素宽度提交组合模板。模拟模型和真实审核进程验证两页五个链接只请求四篇独立详情。第四篇样本缺失及标题失效均被拦截。未调用真实模型、网站或生产队列。

| SDK 2.16.0 配套候选制品 | 版本 |
|---|---|
| 字符串列表构造器、Bearblog | 1.1.6 |
| 其余 6 个普通组件、纽约时报中文网、凤凰网、暗网下、规则示例 | 1.0.6 |
| 世界论坛网、澎湃新闻 | 1.0.5 |
| 环球网、3DMGAME 论坛 | 1.0.4 |
| Twitter、Javbus | 1.0.3 |

SDK 2.16.0 wheel SHA-256 为 `1DD59E9774D3E80E9BDDF44876DA6F82FC858F420385C90F7D29EF9796F8C363`。15 个文件与源码和共享环境副本逐字节一致，pip check 通过。已生成并试跑 18 个 ZIP。生产暂不部署。首次上线采用本节版本汇总 P1～P6。已有自研环境按第 14.8 节排空并保留旧版，先升级审核与执行服务、共享 SDK，再更新后端 API、前端。重新核对制品摘要和服务绑定，完成审核、预检再启用。旧 Crawlab 保留 SDK 2.7.0。

### 15.6 P6 显式 GET 分页与游标

在“AI 生成采集器”中选择 JSON 接口或 JSON 列表 + HTML 详情，勾选多页并提供两页脱敏响应。桌面端直接配置，手机端在站点步骤选择翻页方式。原有单页、HTML 规则和默认下一页地址流程不变。接口地址仍须为无查询参数的 HTTPS 地址。

请求体可增加 pagination 对象。不传时沿用原有行为。以下示例均由平台生成查询参数，字段名和路径由管理员指定，模型只选择文章字段或详情选择器。

| 方式 | pagination 示例 | 前两次请求 |
| --- | --- | --- |
| 页码 | `{"mode":"page","param":"page","start":1}` | `?page=1`、`?page=2` |
| 偏移量 | `{"mode":"offset","param":"offset","start":0,"size_param":"limit","size":20}` | `?offset=0&limit=20`、`?offset=20&limit=20` |
| 游标 | `{"mode":"cursor","param":"after","cursor_path":"meta.next_cursor"}` | 首次不带游标，读取响应中 meta 对象的 next_cursor，按查询参数编码后发送，例如 `?after=a%26b` |

- 起始页码或偏移量为 0 至 1000000。条数参数与条数成对提供，范围 1 至 100，偏移量模式必填。不要将 API 密钥、会话或签名作为分页字段。
- 游标路径位于文章数组外，最多四层。首页须提供有效游标，可用脱敏占位值。运行时允许字符串或整数，最多 512 个字符，0 有效。缺失、空字符串、null 或请求地址重复即停止，非法类型报错。审核样本使用含特殊字符的合成游标，第二页默认结束。
- 显式分页在线遇空数组停止，页码和偏移量连续两页文章地址序列完全相同时也停止。离线审核仍要求非空样本并核对请求顺序和文章。沿用 SDK 每站最多 100 页和 2000 次请求的限制，详情请求也计入预算。用户设置的 page 表示页数上限，与接口起始值独立。
- 后端 42 项、前端 301 项测试通过，前端构建成功。模拟模型配合真实审核子进程核对两页预算、重复游标和组合模板。另用本地响应验证空数组、重复页、数字零、循环游标、非法布尔值及重复文章后续翻页。Chromium 使用模拟接口验证 390 像素游标和 1440 像素偏移量提交。未连接真实站点或模型。
- 本次增量只更新 csi-back API 和 csi-front，沿用 15.5 节的 SDK 和运行服务。已生成的采集器不自动改变，需使用新分页时按新版本生成、人工审核并试跑。生产仍暂不部署，首次上线须汇总此前各阶段依赖。

### 15.7 三站分页与请求预算离线验证

使用现有站点采集器、SDK 2.16.0 和仓库脱敏样本，按需在内存扩展响应。用第 9.3 节的 collectors 对照命令运行，新增 collectors/test_pagination.py 的 5 项在内共 21 项通过。下表记录请求参数和样本返回量，线上服务是否仍遵守这些参数尚待实测。

| 站点和模式 | 每页请求与样本返回 | 翻页终止与实际请求数 |
|---|---|---|
| 环球网栏目 | offset 从 0 起，每次加 24，limit=24。两页分别返回 24、1 条 | 按过滤和去重前的数组长度判断。首屏 23 条或空数组均停止，显式 1 页也停止。两页共 7 次，含频道配置 1、列表 2、详情 2、图片 2 |
| 凤凰网栏目 | 首屏 HTML，后续路径含末条编号、时间戳、条数 30 与栏目键。第二页样本含 2 条，含专题 | isEnd 为真、缺末条编号或重复游标均停止。共 4 次，含首屏、后续列表和两篇详情 |
| 澎湃新闻要闻 | POST，pageSize=50，pageNum 从 1 递增，startTime 由空串变为上一页游标。样本每页 1 条 | 短页仍可继续。hasNext 为假、缺少 startTime 或达到页数上限停止。两页共 4 次 |
| 澎湃新闻搜索 | POST，pageSize=100，样本每页 1 条 | 未指定页数时按 hasNext 停止，样本仅 2 次请求。显式 2 页时即使首屏 hasNext 为假仍取第二页，共 4 次。显式 101 页被截为 100 页，同一篇文章重复出现时共 101 次请求 |

**请求预算边界**。每站共用 2000 次请求额度，页数上限不能保证所有详情都能完成。澎湃要闻满页且文章均不重复时，39 页消耗 39 × 51 = 1989 次。实跑第 40 页列表和 10 篇详情后，采集器累计产出 1960 篇，第 2001 次请求被 SDK 拒绝并抛错。这里统计采集器迭代输出，未验证下游落库。搜索满页且无重复时，单关键词 19 页消耗 1919 次，20 页需 2020 次，此项为推算。多关键词、图片及重定向须共用同一站点剩余额度。

**模板适配结论**。三站使用各自的站点代码，不能直接套用第 15.6 节的通用 GET 模板。环球网还需频道参数和文章编号拼接，凤凰网依赖复合路径，澎湃采用 POST 并组合页码和游标。通用模板不应默认按短页停止。澎湃的 startTime 与页码共同使用，现有代码未单独按游标重复停止。保留既有规则，本轮未修改采集器或 SDK。

### 15.8 请求预算与分页停止条件

适用于两种 JSON 多页模板，覆盖下一页地址、页码、偏移量和游标。生成时在请求体顶层传入可选的 policy，独立于 pagination。示例为 `{"max_pages":39,"request_budget":2000,"stop":"has_more","flag_path":"meta.hasNext"}`。配置写入候选代码及审核记录。调整已发布采集器需另建版本并审核，原有采集器和单页操作不变。

| 配置 | 行为 |
|---|---|
| max_pages | 2 至 100，默认 100。与任务页数上限取较小值，达到后正常结束。多页模板须能审核两页，正式任务仍可只取一页 |
| request_budget | 2 至 2000，默认 2000。每个列表和每个去重后的 HTML 详情各计一次。纯 JSON 仅计列表 |
| stop=default | 沿用原翻页规则，短页仍可继续 |
| stop=short | short_size 为 1 至 100，与已配置的每页条数保持一致。按过滤和去重前的数组长度判断。首页须满页，短页处理完后停止 |
| stop=has_more 或 is_end | flag_path 指定一至四层布尔字段。分别在 false 或 true 时处理完本页再停止。字段缺失或类型错误会报错。两页样本都要保留字段，首页须允许继续，第二页占位响应模拟结束 |

- 生成页按配置条数或最大样本页估算满页开销，不预扣重复文章。超额显示可承载的完整页数。实际可能提前结束，估算仅提示。审核时依据预期页数与独立详情数重新核算，替换样本不能提高预算。
- 执行时在获取列表前检查剩余额度，解析列表后先核算本页所有新详情。额度不足会报错，避免只请求一部分详情。已产出的前页数据不会自动回滚。模板预算统计逻辑请求，SDK 另按实际请求限制 2000 次，重定向可能提前耗尽额度。模板不下载媒体，独立站点的图片和 POST 仍使用原 SDK 限制。
- 定向复测后端 42 项、前端 303 项通过，前端构建成功。真实审核进程验证去重、短页、两种布尔标志、预算不足及页数封顶。Chromium 使用模拟接口验证 390 和 1440 像素宽度的配置提交。
- 本次增量更新 csi-back API 和 csi-front，沿用 SDK 2.16.0 和既有审核、执行服务。未部署、未调用真实模型和网站。首次上线仍须合并此前各阶段依赖。

### 15.9 站点请求统计与 SDK 2.17.0

1. 采集结果增加 request_stats，按站点返回统计。调度中心的执行详情默认在桌面端展开，手机端可按站点展开。旧记录没有该字段时隐藏。保留原业务输入、页数控制与 2000 次站点预算。
2. listing 包括列表、搜索和默认请求。详情页标记 detail=True，频道配置等准备请求标记 auxiliary=True，媒体由图片接口识别。后续跳转只计 redirect。五类之和为 total，表示通过目标和次数检查的尝试数。拒绝越界或超额请求不增加 total。sent 仅在 HTTP 请求发送调用成功返回后增加，不代表服务器已返回成功。离线回放标记 offline，sent 为 0。仅记录数字和模式，不记录网址、参数、凭证。
3. 第 15.8 节的模板预算按列表和独立详情计算。SDK 站点统计还包含媒体、辅助和跳转，不能将两者相加。全部失败或中止时可能没有最终输出，SDK 在站点上下文已建立时也会尝试写统计日志，强制终止不能保证写出。执行详情仅展示已回传的结果。
4. 环球网离线两页共 7 次，列表 2、详情 2、媒体 2、辅助 1。澎湃新闻离线满页预算边界为列表 40、详情 1960，第 2001 次被拒绝。模拟跨域跳转核对已发送 2 次、首请求 1 次、跟随跳转 1 次。未使用真实网站、生产队列或真实模型。
5. 本地复测 SDK 147 项通过，Windows 跳过 Linux 专用测试 1 项。十站对照 21 项、本机运行 12 项、后端 42 项、前端 304 项通过。前端构建成功。Chromium 模拟接口验证 390 和 1440 像素下的统计展示与历史记录兼容。

| SDK 2.17.0 配套候选制品 | 版本 |
|---|---|
| 字符串列表构造器、Bearblog | 1.1.7 |
| 其余 6 个普通组件、纽约时报中文网、凤凰网、暗网下、规则示例 | 1.0.7 |
| 世界论坛网、澎湃新闻 | 1.0.6 |
| 环球网、3DMGAME 论坛 | 1.0.5 |
| Twitter、Javbus | 1.0.4 |

本地 wheel 的 SHA-256 为 `F8F4F2D22CF49964C8555FD664925ECB9A3812A8CA6986A547327FD7E24D973E`。15 个 Python 文件与源码及共享环境一致，pip check 通过。18 个 ZIP 在临时目录验证通过。生产仍不部署。后续按第 14.8 节排空并保留旧环境，成套升级共享 SDK、审核和执行服务、后端 API、前端。环境锁已更新，按本表重新审核、试跑并核对摘要和服务绑定。自建采集器需在新环境复验。旧 Crawlab 继续使用 SDK 2.7.0。

### 15.10 采集失败诊断与审核试跑统计

1. SDK 2.18.0 将已知异常映射到固定分类和中文排查建议，区分站点额度、模板翻页预算、本页详情预算、分页字段、列表结构、详情提取、样本缺失、文章对照、访问限制、网络、输出协议和初始化。未知异常使用通用提示。诊断不回显异常原文、凭据或响应内容。部分站点失败时在 failed_spiders 中保留 error，增加 code 和 diagnosis。全部失败时通过组件失败消息给出站点及原因。取消、任务超时和投递失败沿用原有中止流程。
2. 单站离线审核在临时预览目录独立写入 .trial 文件，包含请求统计与失败分类。审核进程核对文件大小、字段、五类计数之和、SDK 额度、离线标记及实际发送数为零。缺失或无效报告不能登记通过。文章对照的 .check 报告继续单独校验。即使采集中途预算不足、尚未完成对照，审核结果仍可保留截止失败时的请求统计。启动失败、强制终止或超时可能没有统计。
3. 审核详情与调度中心复用请求明细，桌面端默认展开，手机端可点开查看。审核中区分 SDK 额度、JSON 模板预算与 HTTP 发送数。旧记录不补造统计。例如模板预算为 4 次，两次列表和一次详情已用 3 次，第二页还有两篇不同文章时，剩余一次不足以获取整页详情，试跑失败并保留前三次请求记录。
4. SDK 154 项通过，Windows 跳过 Linux 专用测试 1 项。十站对照 21 项、本机运行 13 项、后端 42 项、前端 304 项通过，前端构建成功。真实审核子进程验证通过、对照失败、两类模板预算不足及统计不一致时拒绝登记。Chromium 模拟审核接口验证 390 和 1440 像素下的失败提示与统计。未连接真实站点、模型或生产队列。

| SDK 2.18.0 配套候选制品 | 版本 |
|---|---|
| 字符串列表构造器、Bearblog | 1.1.8 |
| 其余 6 个普通组件、纽约时报中文网、凤凰网、暗网下、规则示例 | 1.0.8 |
| 世界论坛网、澎湃新闻 | 1.0.7 |
| 环球网、3DMGAME 论坛 | 1.0.6 |
| Twitter、Javbus | 1.0.5 |

本地 wheel 的 SHA-256 为 `99C260641B82E69749A5E9A59C474D5FD6B29F8C0B05F12799B87C5E363C0C51`。16 个 Python 文件与源码及共享环境一致，pip check 通过。18 个 ZIP 已在临时目录离线试跑。生产暂不部署。后续按第 14.8 节排空并保留旧环境，成套升级共享 SDK、审核和执行服务、后端 API、前端。按本表重新审核试跑并核对制品摘要和服务绑定。旧 Crawlab 保留 SDK 2.7.0。

### 15.11 采集器样本调试与失败复测

1. 调度中心的制品审核详情支持在完整 JSON 和单条文本响应之间切换。既有采集器的 POST 请求数组、图片对象及文章预期在完整 JSON 中编辑。列表按完整地址定位，选项隐藏查询参数和片段。缺失和对照异常的响应优先显示。移动端在底部面板内选择响应，直接编辑原文。仅在页面内暂存修改，恢复上次样本会丢弃未提交的编辑。
2. 已通过静态检查、经人工批准并由审核服务领取后失败的采集器可以复测。详情载入上次提交的脱敏样本及原源码，列表不批量返回源码和样本。已拒绝、仅静态检查失败、普通组件、仍在试跑和已通过的记录不提供此入口。修改代码、版本或分页策略仍须另交候选包。
3. 管理员核对代码与样本后，在原审核接口提交 decision=retry、原 sha256 及完整 sample。沿用发布管理员权限、1 MiB 样本上限、无业务输出与纯值输入限制、文章对照和预算校验。手工上传包原来有对照预期时，复测也要保留对照和最低页数。复测不调用模型，不连接真实站点，不自动启用。
4. 每个失败记录只登记一个后续复测。新暂存目录按原记录标识确定，完整写入后原子改名，保留原包摘要、来源、审核约束及上次环境摘要。原记录和失败结果保持不变。retry_of、retry_id 和 attempt 用于前后追溯。再次失败可在新失败记录上继续修正。审核服务重新进行静态检查，校验环境和样本摘要后用独立样本快照试跑。摘要或环境变化须重新上传审核。
5. 后端 43 项、本机运行 14 项、前端 305 项通过，前端构建成功。真实审核进程覆盖修正详情后复测通过、原记录只读、摘要和样本变更拦截。另验证环境变化阻止试跑及并发四次仅登记一次。Chromium 模拟接口验证 390 和 1440 像素下的响应编辑、恢复、复测及历史跳转。未连接真实站点、模型或生产队列。
6. 增量部署包括 csi-back、csi-front 和 csi-component-runtime 审核服务，先更新审核服务，再更新 API 及前端。沿用第 15.10 节的 SDK 2.18.0、执行服务和 18 个候选 ZIP。生产尚未部署，首次上线仍须合并此前各阶段依赖。

### 15.12 复测样本与诊断对照

1. 在审核详情打开已结束的复测记录，可查看与上次失败试跑的对照。连续复测只比较相邻两次，保留原有历史跳转。桌面端展开变化和指标，手机端按样本、指标、问题分组点开。对照仅辅助人工判断，不改变试跑、发布和回滚条件。
2. 后端按需核验父子记录、制品摘要、清单、环境和样本摘要。只在详情返回差异摘要和上次诊断，不向列表加入历史样本。关联异常时不展示上次结果。缺少可信样本或摘要不符时提示对照不完整，当前试跑结果仍可查看。
3. 按完整地址区分响应，展示时隐藏查询参数及片段，不返回上次响应正文、输入值或预期文本。响应和文章预期分别统计新增、修改、删除，每类最多列出 20 条明细。对象键序变化忽略，数组顺序和响应文本变化计入。另行提示列表预期顺序、其他配置变化及移除的标题、正文校验数。减少检查项可能造成问题数量下降，审核人应核对预期覆盖范围。
4. 对照文章数、列表页数、重复链接、错误数、请求总量与分类变化。缺少报告不按零处理。按问题原因与脱敏地址匹配重复次数，区分两次均有和仅一次报告的问题。同路径不同查询参数的问题可能合并识别，报告有截断时不推断修复。
5. 后端定向测试 47 项、前端 306 项通过。真实审核进程验证修正详情样本后复测通过，补充连续三次试跑、历史样本损坏、环境不一致、脱敏和限量对照。Chromium 模拟接口验证 390 和 1440 像素下的复测对照和历史跳转。未访问真实站点或生产服务。
6. 本次增量部署 csi-back 和 csi-front 即可，先更新 API 再更新页面。沿用第 15.11 节审核服务和第 15.10 节 SDK 2.18.0、执行服务及 18 个候选包。生产暂不部署，首次上线仍须合并此前各阶段依赖。

### 15.13 固定公开查询参数

1. 在“AI 生成采集器”选择 JSON 接口或 JSON 列表 + HTML 详情，填写无查询串的 HTTPS 接口地址。按需添加栏目、语言等固定参数。桌面端逐行编辑，手机端在站点步骤点开单项编辑，提交前可核对参数名。两种模板分别暂存参数，关闭后清空。HTML 规则模板不提交这些参数。
2. 生成请求可在顶层填写 `"fixed_params":[{"name":"channel","value":"news"},{"name":"lang","value":"zh-CN"}]`。按第 15.6 节偏移量示例，首次请求为 `https://example.org/api?channel=news&lang=zh-CN&offset=0&limit=20`，下一次仅将 offset 改为 20。单页、页码、偏移量、游标及下一页地址均适用。固定参数按填写顺序排在前面，只加到列表请求，详情请求沿用原文章链接。
3. 最多 12 项，名称限 48 个字符，忽略大小写检查重名和分页、条数参数冲突。值须为 1 至 128 个字符的非空公开原文，平台统一编码。固定查询串编码后最多 1024 个字符，合并后列表地址最多 2048 个字符。参数不发给模型，会以明文写入候选源码并出现在审核样本地址中。系统会拦截常见凭据、签名、跳转字段及预编码值，无法识别所有秘密，请勿填写敏感信息。
4. 跟随同站下一页地址时，补齐缺失的固定参数，解码后同名同值只保留一次，其他查询项保持原编码和顺序。若下一页改写固定值，生成时在调用模型前拒绝冲突样本，运行时在发出该次请求前报分页错误。离线样本和文章对照使用相同的列表地址拼接规则，原请求预算和停止策略继续生效。
5. 后端定向测试 48 项、前端 307 项通过，前端构建成功。真实审核子进程覆盖单页、四种翻页、特殊字符编码、详情隔离、同值去重及冲突拦截。使用本地响应对照有无固定参数时的空页、重复页、零值及循环游标。Chromium 模拟接口验证 390 和 1440 像素下的增删、模板切换和提交。未连接真实站点、模型或生产服务。
6. 本次增量先更新 csi-back API，再更新 csi-front。SDK、审核与执行服务、已有采集器包无需更新。已有采集器要使用固定参数时，按新版本生成并重新审核试跑。生产仍暂不部署，首次上线须汇总此前各阶段依赖。

### 15.14 只读 JSON POST、初始游标与联动页码

1. JSON 接口和 JSON 列表 + HTML 详情可选 GET 或 POST，默认 GET。桌面端在同一表单编辑，手机端在站点步骤设置请求方式、参数位置与翻页方式，确认页核对方法及参数。POST 仅适用于已授权的只读 JSON 查询，返回值须为对象。支持单页、页码、偏移量和游标，多页须指定分页字段，不跟随响应中的下一页地址。详情仍按原同站链接 GET。HTML 规则维持原行为。
2. 固定参数 location 默认 query，POST 可选 body 作为 JSON 对象的文本字段。固定参数、页码、游标和条数参数名不可重复。POST 的分页字段放入请求体，GET 仍放入查询串。只提供公开原值，不向模型发送这些参数。不要提交凭据、签名、写操作接口或其他敏感内容。模板不生成自定义请求头或任意嵌套请求体。
3. 两种方法均可配置游标首值 initial_cursor。省略时不传，空字符串、整数 0 和文本分别保留。可同时指定 page_param 与 start 联动递增页码。达到停止标志、游标缺失、空值或重复时停止，联动页码不影响游标去重。原预算、条数及详情扣减规则继续生效。
4. 生成请求示例如下，另需填写站点信息、授权和两页脱敏响应。该例说明页码与游标的组合，不直接替代澎湃新闻的跨主机详情、编号拼接与定制请求体。

```json
{
  "template": "json_feed",
  "method": "POST",
  "start": "https://example.org/api",
  "fixed_params": [
    {"name": "lang", "value": "zh"},
    {"name": "channel", "value": "news", "location": "body"}
  ],
  "pagination": {
    "mode": "cursor", "param": "startTime", "initial_cursor": "",
    "cursor_path": "data.startTime", "page_param": "pageNum", "start": 1,
    "size_param": "pageSize", "size": 50
  },
  "policy": {"stop": "has_more", "flag_path": "data.hasNext"}
}
```

5. 每次请求地址均为 `https://example.org/api?lang=zh`，首个请求体为 `{"channel":"news","pageNum":1,"pageSize":50,"startTime":""}`。审核样本按同址 request 和 response 对象数组保存。SDK 按完整请求体精确匹配，候选代码将实际请求体的 SHA-256 加入页序对照标识，摘要不发给站点。审核时在完整 JSON 中编辑响应并核对文章预期，保留下页请求对应的占位游标和页序摘要。调整请求配置须另交新版本。已有包不自动改变。

### 15.15 本机资源目录与独立退出核查

- csi-back 部署设置 `LOCAL_COMPONENT_RESOURCES` 默认为 false。确认所需组件均已发布后设为 true 并重启 API，原资源页从 CSI 生效记录读取普通组件，采集器合并为一个通用入口。总次数和最近状态来自跨平台的 CSI 运行记录，平均耗时只计起止时间有效的运行。统计口径与 Crawlab 平台任务数可能不同。停用、切回旧平台或尚未发布的组件不出现在本机目录。恢复 false 后重新使用旧平台目录。此开关不切换执行路由。采集器生成模型 ID 已登记为只读配置，仍需显式配置后才显示入口。
- 在有完整源码和候选目录的已授权环境中，使用只读数据库账号，在 csi-back 下运行 `.venv/Scripts/python.exe -X utf8 -m scripts.action_exit_audit --database 已核对的库名`。参数必须与部署配置一致。脚本只读取部署基线和 CSI 集合，不触发待重启配置、不创建索引、不派发、取消或修改历史记录。会扫描历史运行及行动计划，大库建议使用一致的只读副本。未配置候选目录时按未覆盖统计。
- Crawlab 部分核对 7 个普通组件清单、未删除定义引用、审核目录与发布指针、历史运行及旧平台未确认终态。通用采集器依赖同时计入两份报告。Scrapy 部分按原 10 站默认模式及 6 站关键词模式核对能力。两部分分别统计历史快照缺失、制品不符及未结束行动的路由风险。无平台字段按旧平台处理。站点输入可能在执行时才确定，不能仅按目录推断实际派发结果。报告不输出任务命令、业务参数或授权内容。
- 该命令无法确认外部平台实际进程、制品文件完整性、执行账户权限或真实站点行为。不同环境的结果须分别记录。计数为零也不自动停用旧平台。

### 15.16 P6 验收记录与发布边界

| 项目 | 本地结果 | 仍需在已授权环境中核对 |
|---|---|---|
| AI 生成与审核 | 模拟模型、真实审核子进程验证单页及多页，错序、错误请求体会失败。另用本地响应验证 8 组首游标与联动页码停止条件。Chromium 模拟接口验证 390 和 1440 像素下 GET、POST 及请求体提交 | 使用指定模型及许可站点核对固定条件、实际条数、终止字段、预算与详情结果 |
| Crawlab | 临时 MongoDB 验证真实统计聚合和只读报告。模拟执行心跳，调用发布接口验证本机启用、切回旧平台、恢复、旧修订拒绝和快照保留 | 核对平台实际在途任务、统计差异、绑定和执行环境、停止取消、旧版本重放、缺失制品处置与回退演练 |
| Scrapy | 十站离线对照及混选、代理、文件输出和授权不足回退。两站共 3 条样本经过 SDK 采集和实体验证存储入口，核对消息、UUID 和确认顺序。RabbitMQ 和 Elasticsearch 使用测试替身 | 核对真实站点授权与旧快照，隔离队列、真实索引写入、去重与结束信号，验证代理、文件及登录态兼容与回退 |

第 9.3 节回归共 992 项通过。后端 454、前端 309、SDK 154、本机执行 14、采集器 21、旧采集工程 8、媒体处理 19、实体验证存储 13。Windows 跳过 1 项 Linux 文件描述符测试。前端生产构建通过。没有访问真实模型、业务站点、生产队列或切换生产。

本次增量先更新 csi-back API，再更新 csi-front。核查脚本随源码使用。共享 SDK 2.18.0、审核和执行服务及第 15.10 节制品无需因本次改动重发。首次上线仍需汇总 P1～P6 的服务、配置、制品和绑定。Crawlab 与 Scrapy 分开验收，两者当前均保留。未完成对应环境核对前不清除旧凭据、历史版本、兼容逻辑或回退入口。

<a id="16-p1p7-首次手动部署与验收"></a>

## 16. P1～P8 首次手动部署与验收

本节适用于保留原数据库、其余行动系统全量重部署的单机环境。**只启用 CSI 自研平台**。第 9～15 节记录历史方案，旧版本号、双平台回退和分批切换步骤不适用于本次部署。维护期间保持计划和外部触发关闭。操作顺序为备份、排空旧系统、启动新 API、审核与执行服务、上传及发布、检查放行、启动调度和告警、业务验收、恢复计划。

**从 P7 升级到 P8。** 确认无在途任务，记录当前计划状态，备份三个部署目录、配置与镜像。替换后端源码目录并移除旧平台地址、令牌和切换开关。保留数据库、制品、绑定、运行记录和业务配置。设置 CSI_RUNTIME_TAG 为 2.19.0-7，构建后端和组件镜像。对比 packages.json 与已发布版本及摘要，未变化的制品不重复上传、审核或发布。依次更新 API、执行与审核服务、调度和告警、前端静态文件。运行两项部署检查和隔离的采集写入测试，核对历史详情，保持原计划启停状态。旧节点的命令字段不再使用，组件入口由发布制品定义。旧执行计划不能直接重试，需从蓝图新建。

### 16.1 交付内容

| 目录或文件 | 需要执行的操作 |
|---|---|
| `dist/csi-action-P1-P8-2.19.0-7.zip` | 首次部署只需这一份。包含后端镜像构建上下文、组件系统、前端静态文件、中文手册 DEPLOY.txt、清单、空白绑定、19 个上传包及配套样本 |
| `dist/csi-component-runtime-2.19.0-7.zip` | 仅需单独构建组件服务时使用。与完整包内的同名项目逐文件一致，无需重复部署 |
| `csi-back/` | 构建 `csi-back-api`、`csi-action-scheduler`、`csi-alert-worker`。三者共用后端代码和配置，先启动 API |
| `csi-component-runtime/` | 单独构建镜像，分别运行一个 `csi-component-review` 和一个 `csi-component-executor`。前者无网络，后者领取在线任务并启动独立子进程 |
| `csi-front/dist/` | 整体替换静态资源，配置单页路由回退。桌面端和手机端共用一次构建。请先核对第 16.4 节中打包时使用的地址 |
| `uploads/`、`samples/`、`packages.json` | 按清单逐个导入 7 个普通组件和 11 个生产站点。`example_news` 仅为规则示例。审核必须由可信管理员完成 |
| `bindings.example.json` | 5 个需要外部服务的组件按本次 ZIP 的 SHA-256 授权。模板不含业务凭证 |

两个 Compose 项目独立构建和升级，部署在同一 Docker 主机，通过宿主机内网 IP 和发布端口通信，共用少数挂载目录。后端负责蓝图、计划、权限、版本启用、运行状态及统计。执行服务独立维护制品和共享环境。当前组件镜像随附 `csi_base_component_sdk-2.20.1-2-py3-none-any.whl`，摘要以交付包内 `sdk.sha256` 为准。镜像按 `telegram-requirements.txt` 单独安装并校验 Telegram 专用依赖，仅消息子进程加载。无需在后端或宿主机另装 SDK，不安装 Crawlab、Scrapy 或旧系统服务单元。

采集器源码和离线样本位于目录 csi-collectors/，旧爬虫工程已删除。站点按审核后的 ZIP 加载，无需在服务器上放置源码目录或启动常驻爬虫。`snapshot` 没有原组件目录映射，不在 7 个基础组件内。若实际库中另有自定义组件或站点，须先补齐并验证。

### 16.2 上线前检查

- [ ] 核对原环境的蓝图、组件 ID、站点、版本、计划启用状态、下次触发时间、错过与重叠策略。第 9.1 节为历史快照，最终以目标库和 `packages.json` 为准。
- [ ] 备份数据库、后端 `.env` 和 `data/system-config.json`、队列与索引配置、原镜像和前端版本、旧组件和站点源码、授权与回退所需配置。先处理系统配置中待重启的变更。用现有项目名替换旧服务，避免启动第二套调度器。
- [ ] 维护窗口内暂停计划、手动入口及外部触发。确认旧平台的实际任务、暂停行动、子行动和队列均已排空或按业务决定停止，保存处理记录。停止旧调度负责人和旧 API，旧版调度嵌在 API 内时要停完所有副本。不要停共享数据库，不删除卷、历史任务、表、集合或索引。
- [ ] 核对 MongoDB 建索引权限、RabbitMQ 队列声明与确认权限、Redis、Elasticsearch、对象存储及向量服务可达性。新 API 沿用原库并初始化必要索引及权限。无需改写历史行动快照、回填执行平台或更换旧组件 ID。服务端状态新增可选字段 `start_blocked_reason`。
- [ ] 人工核对旧蓝图输入。`proxy_url` 及站点 `proxy` 留空或与固定出口相同，清除其他代理地址。将文件输出改为专用目录下的相对路径。显式指定业务队列的配置应改接 Reference 输出。核对 Twitter 关键词授权、文件存储目标、历史自定义启动命令及下游绑定。运行时只执行已审核入口，不执行蓝图中的任意命令。
- [ ] 首次业务测试使用隔离队列、测试索引和独立导出文件。若单独搭建预演环境，使用不同的 MongoDB 数据库、Redis 库、RabbitMQ vhost、存储目录及发布端口，不让副本调度器扫描生产计划。调度键并非全部受认证命名空间隔离。

以下按 Linux、Docker Engine、Compose V2、PowerShell 7.3 以上编写。命令在同一管理员会话中执行，原生工具失败时停止。将完整包解压到新的私有暂存目录，先在该目录核对内容。解压公开构建文件时使用 umask 022，确认目录为 755、源码与静态文件为 644，供非 root 账号读取。真实配置和凭据单独保管，不放宽权限。不能覆盖原 `.env`、`data/` 或已填写的绑定。

```powershell
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [Console]::OutputEncoding
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$bundle = (Get-Location).Path
$packages = Join-Path $bundle 'packages.json'
$backend = Join-Path $bundle 'csi-back'
$runtime = Join-Path $bundle 'csi-component-runtime'
sha256sum -c SHA256SUMS
```

若部署到原目录，只同步新代码和镜像构建文件，保留真实配置和数据挂载。后续将 `$backend`、`$runtime` 指向实际部署目录，`$bundle` 始终指向完整包的解压目录。两套服务使用不同的 Compose 项目名。

### 16.3 准备宿主机地址、目录和运行身份

两个项目各自使用 Compose 自动管理的默认网络，审核服务保持断网。无需创建或加入外部网络。保留原数据目录，旧版网络变量 `CSI_COMPONENT_NETWORK`、`CSI_EXECUTOR_IPV4` 可移除。若曾遇到 `network csi-components declared as external`，请确认两边都已换用本版 Compose 文件并重新构建镜像。

在后端和组件项目各自的 `.env` 中设置同一组连接参数。以下以当前前端构建地址为例。请同时保留两边相同的独立 `LOCAL_EXECUTOR_TOKEN`。

```dotenv
SERVER_HOST=192.168.31.51
SERVER_PORT=8000
API_V1_STR=/api/v1
```

执行器通过 `http://192.168.31.51:8000/api/v1` 领取任务，组件子进程通过同一地址回传状态。确认宿主机防火墙允许本机执行容器访问发布端口。仅在受信任的内网使用该 HTTP 地址，禁止把执行器轮询路径转发至公网。

以下示例使用普通 Linux Docker 及独立本地文件系统。宿主机上的 Docker Compose 操作账户需要能读取组件项目的 `.env`。容器内审核账户 `10001:10001`，执行账户 `10002:10001`。无需在宿主机创建同名用户。使用 rootless、用户命名空间映射或 SELinux 时按宿主机实际映射和标签授权。API 按仓库镜像默认身份运行。不要为解决权限问题把数据根设为所有人可写。

| 数据根下预建目录 | 发布账户 | 执行账户 | API |
|---|---|---|---|
| `staging` | 可读写和创建审核结果 | 无需访问 | 可读写、创建目录、建立硬链接 |
| `catalog` | 可写且支持原子替换 | 可读，供绑定预检 | 只读挂载整个目录 |
| `artifacts`、`releases`、`environments` | 可写 | 可读文件并遍历子目录 | 不挂载 |
| `runs`、`storage`、`exports` | 不挂载，审核使用私有临时目录 | 独占读写 | 不挂载 |
| `bindings` | 不挂载 | 只读 | 不挂载 |

首次部署示例在辅助包解压根目录下执行，需具备建立目录和设置属主的权限。以下命令只用于新环境，不覆盖已有配置。`install` 是 Linux 的文件复制与目录管理命令。

```powershell
$root = '/srv/csi-components'
if (Test-Path -LiteralPath $root) { throw '已有数据目录，请核对属主、历史版本及备份后手动补齐缺项' }
install -d -m 0750 $root
install -d -m 2770 -o 10001 -g 10001 "$root/staging"
foreach ($dir in 'catalog','artifacts','releases','environments') {
    install -d -m 2750 -o 10001 -g 10001 "$root/$dir"
}
foreach ($dir in 'runs','storage','bindings','exports') {
    install -d -m 0700 -o 10002 -g 10001 "$root/$dir"
}
install -m 0600 -o 10002 -g 10001 bindings.example.json "$root/bindings/bindings.json"
```

`staging` 要支持硬链接和目录组继承。API 与审核服务共用该目录。审核服务创建的制品须允许 GID 10001 读取。执行容器只读挂载 `catalog`、`artifacts`、`releases`、`environments` 和 `bindings`，只可写 `runs`、`storage`、`exports` 及私有临时目录。两个组件容器根文件系统只读，禁用提权并移除 Linux capabilities。审核容器不接入网络、不挂载业务凭据。首次允许 catalog.json 尚未生成，不要创建空文件。

无论是否启用文件存储，都要创建 `storage` 和 `exports`。Compose 禁止自动创建缺失的挂载源。不要把业务密钥或已填写的配置放入源码、镜像、ZIP 或上传目录。

### 16.4 后端、组件服务与前端配置

后端在 `csi-back/.env` 中保留原数据库、认证及业务依赖配置，按 `.env.example` 增补新字段。若复用原部署，确认 `./data` 映射到原配置目录。组件项目在 `csi-component-runtime/.env` 中只填写自己的模板项。首次安装可在确认目标文件不存在后用 `install -m 0600 .env.example .env` 创建。生产环境设置 `ENVIRONMENT=production`、`DEBUG=false`，使用非默认认证密钥和管理员密码，分别至少 32 位、12 位。配置模板中的主机和凭证仅为占位值。

清除旧的 `COMPOSE_FILE` 或跨项目共用的 `COMPOSE_PROJECT_NAME`。后端沿用原项目名，组件项目默认 `csi-component-runtime`。两边的 `CSI_COMPONENT_ROOT`、`SERVER_HOST`、`SERVER_PORT`、`API_V1_STR` 和 `LOCAL_EXECUTOR_TOKEN` 必须一致。

| 配置 | 取值和检查方法 |
|---|---|
| `CSI_COMPONENT_ROOT` | 同一宿主机数据根，默认 `/srv/csi-components`。不要把它配置为旧工程目录 |
| `LOCAL_EXECUTOR_IP` | 后端 Compose 默认使用 `docker-host`，无需填写。只允许配置的宿主机 IP 或 API 容器的默认网关作为来源，且必须提供正确的执行器令牌。若实际转发来源不同，可在后端 `.env` 明确指定经核实的单个来源 IP 并重新创建 API，覆盖自动识别 |
| `API_V1_STR` | 默认 `/api/v1`。前缀以单个正斜线开始，与后端路由一致 |
| `LOCAL_EXECUTOR_TOKEN` | 两套服务使用同一份独立随机值，推荐 32 随机字节转 64 位十六进制，至少 32 个非空白可打印 ASCII 字符。审核服务不接收 |
| `LOCAL_COMPONENT_CATALOG`、`LOCAL_COMPONENT_INBOX` | Compose 自动设置。API 只读挂载 `/app/component-catalog`，读写挂载 `/app/component-inbox`。调度器从数据库读取生效记录，无需加载站点源码 |
| `CSI_RUNTIME_TAG` | 组件项目必填，模板已填写 `2.20.1-2`（SDK 2.20.1，第 2 次修订构建）。Compose 用同一值设置两个服务的镜像标签，并传给 Dockerfile 选择本地 SDK wheel。须与随包版本及构建号完全一致。使用旧 `.env` 时检查此项，避免终端中的同名变量覆盖它 |
| `CSI_EXECUTOR_CAPACITY` | 仅组件项目设置，默认 `2`。单执行服务最多同时运行 1～32 个组件进程 |
| `ACTION_SCHEDULER_POLL_SECONDS`、`ACTION_SCHEDULER_BATCH_SIZE`、`ACTION_SCHEDULER_LOCK_SECONDS`、`ACTION_SCHEDULER_HEARTBEAT_TTL_SECONDS` | 默认依次为 10、100、30、30。`ACTION_TIMEOUT_CHECK_INTERVAL_SECONDS` 默认 1 秒 |
| `COLLECTOR_AI_MODEL_ID` | 可留空。启用 AI 时配置 `agent_models._id`，核对模型地址、密钥和模型名。AI 生成物仍经人工审核和离线试跑 |
| `SERVER_HOST`、`SERVER_PORT` | 主机填执行器可达的宿主机内网 IPv4（10.x、172.16～31.x、192.168.x），不含协议和端口。不要填 localhost、回环地址、容器名或容器动态 IP。宿主机发布端口默认 8000，容器内固定为 8080。改变发布端口时同步核对前端地址 |
| `VITE_API_BASE_URL` | 本次前端由仓库生产配置构建，地址为 `http://192.168.31.51:8000/api/v1`。若主机、协议、端口、对象存储或沙箱地址不同，先修改 `csi-front/.env.production`，再从源码执行 `pnpm run build`，发布新产物。浏览器不能使用容器服务名 |

只允许受信任的执行容器访问 `POST /api/v1/action/local/poll`，外部反向代理不转发此路径。API 上传限制为单包 8 MiB、审核样本 1 MiB，代理需留出请求封装空间。首次用系统管理员验收。发布权限为 `operation:action:local-component:update`，仅授予可信人员。监控另核对行动、计划、节点和日志读取权限。

### 16.5 执行服务与组件绑定

1. 组件项目只需一份 `csi-component-runtime/.env`。从旧配置升级时，把原 `executor.env` 的 9 项 `CSI_COLLECTOR_*` 合并到该文件，保留与后端一致的 `LOCAL_EXECUTOR_TOKEN`，不要重复填写。旧文件不再加载。队列密码含 `$` 或 `#` 时建议用单引号包裹。Compose 仅向执行器注入指定变量，审核服务不接收凭据。`CSI_COMPONENT_BINDINGS` 自动指向 `/etc/csi/bindings.json`。变更后先排空任务，在组件项目执行 `docker compose up -d --force-recreate csi-component-executor`。
2. 采集任务有 Reference 输出时，执行服务需要独立的 `CSI_COLLECTOR_RABBITMQ_HOST`、`CSI_COLLECTOR_RABBITMQ_PORT`、`CSI_COLLECTOR_RABBITMQ_USERNAME`、`CSI_COLLECTOR_RABBITMQ_PASSWORD`、`CSI_COLLECTOR_RABBITMQ_VHOST`。应连接到后端声明引用队列的同一 RabbitMQ 实例和 vhost。使用执行容器可达的地址。localhost 指执行容器自身，跨项目使用可达的主机地址。不要把生产依赖误配到测试队列。
3. 填写数据根目录下的 `bindings/bindings.json`。仅授权执行账户及部署管理员读取，保持宿主机文件归属 UID 10002 且权限 0600，执行容器内为只读。模板已按本次 5 个 ZIP 的完整小写 SHA-256 分组，使用 `packages.json` 查组件名。所有值必须是非空字符串，端口也用字符串。仅填下面允许的键，未启用目标不要保留空值。仅为实际使用的版本授权，保留在途和回滚版本所需的旧摘要。
4. 每组均须填写 `RABBITMQ_HOST`、`RABBITMQ_PORT`、`RABBITMQ_USERNAME`、`RABBITMQ_PASSWORD`、`RABBITMQ_VHOST`。这是组件自身的变量，与执行服务采集专用前缀分开。其余选项遵循 [runtime.py](../csi-component-runtime/component_runtime/runtime.py) 的 `_BINDINGS` 白名单。

| 组件 | 附加值 |
|---|---|
| `media_processor` | `COS_ENDPOINT`、`COS_ACCESS_KEY`、`COS_SECRET_KEY`、`COS_BUCKET`。可选 `COS_REGION`、`COS_BASE_URL`、`DOWNLOAD_PROXY` |
| `html_analyze` | 1.0.13 起仅绑定队列。正文媒体、独立封面与附件由 `media_processor` 1.0.12 起统一处理。旧制品的专用绑定只供历史快照使用 |
| `content_embedding` | `ML_SERVICE_BASE_URL`，可选 `EMBEDDING_CONCURRENCY` |
| `data_verify_storage` | `ELASTICSEARCH_URL`、`ELASTICSEARCH_USERNAME`、`ELASTICSEARCH_PASSWORD`。按索引设置 `ELASTICSEARCH_VECTOR_DIMS`，核对证书及 CA 路径在执行容器内可读，私有 CA 可放在 bindings 目录并引用 /etc/csi 下的路径 |
| `data_storage` | 默认仅 RabbitMQ。按需加入下列完整目标组，不可只填部分键 |

- MongoDB 组为 `MONGODB_HOST`、`MONGODB_PORT`、`MONGODB_USERNAME`、`MONGODB_PASSWORD`、`MONGODB_DATABASE`。
- Elasticsearch 组为 `ELASTICSEARCH_HOSTS`、`ELASTICSEARCH_USERNAME`、`ELASTICSEARCH_PASSWORD`。注意这里用 HOSTS，实体验证存储用 URL。
- Redis 组为 `REDIS_HOST`、`REDIS_PORT`、`REDIS_PASSWORD`、`REDIS_DB`。
- 文件组为 `CSI_STORAGE_DIRECTORY`，启用时填容器路径 `/srv/csi-storage`，映射数据根下的 `storage`。确认蓝图目标为目录内相对路径，旧绝对路径和数据未迁移前不要切换该组件。
- 两个构造器无需绑定。采集器按站点使用资源配置。旧 Twitter 关键词任务需核对已授权的 Authorization 和有效登录态，凭据不能打包或混入审核样本。

#### 采集器专用运行参数

这些变量位于组件项目的 `.env`。只由在线执行器读取，任务和审核样本不能修改。变更后需要重新创建执行容器。

| 变量 | 默认值 | 作用 |
|---|---:|---|
| `CSI_COLLECTOR_CONCURRENCY` | 3 | 每个采集任务并行的站点上限，范围 1～8。设为 1 可逐站运行 |
| `CSI_COLLECTOR_TIMEOUT_SECONDS` | 10 | 代理连接和站点套接字超时，范围 1～60 秒 |
| `CSI_COLLECTOR_INTERVAL_SECONDS` | 1 | 同一站点相邻请求的最小间隔，范围 1～60 秒 |
| `CSI_COLLECTOR_GET_RETRIES` | 1 | 临时网络错误和 502、503、504 的 GET 重试上限，范围 0～2。POST 不自动重放 |

**固定出口。** 本次所有内置在线采集器和使用 SDK 请求接口的模板统一通过 `http://192.168.31.200:7890`。每次请求和重定向都校验清单中的 HTTPS 域名与 443 端口。默认在执行容器解析域名，向代理请求 CONNECT 到通过校验的公网 IP。仅当站点为 `nytimes_cn_news` 且目标是清单首域名 `cn.nytimes.com` 时，SDK 才向固定代理提交域名，由其解析并分流。该路径下 SDK 看不到代理解析的 IP，代理必须限制目标为公网地址。子域名不继承此授权，任务和上传清单无法自行扩展授权名单。两种路径都使用原域名验证 TLS 并发送 Host，连接失败不会直连。旧代理字段可为空或与固定地址一致，冲突时整组拒绝。`USE_PROXY`、`OUT_SERVICE_PROXY`、媒体处理器的 `DOWNLOAD_PROXY` 及系统代理环境变量不改变采集器出口。审核容器无网络，不下发导出目录或队列凭证。上传的任意 Python 代码与其他组件共用受信任执行环境，审核要排除绕开 SDK 的网络或文件访问。

**请求预算。** 同一任务内按站点独立限速。每站最多 2000 次，生成模板有更低预算时以该预算为准。重试、跳转、详情和媒体请求均消耗预算。`total` 是获准尝试数，`sent` 是实际发出的站点请求数，隧道建立失败不会计为站点已发送。并行时站点间消息到达顺序允许变化。主线程统一写文件、确认多队列投递并汇总。部分站点失败须看失败站点列表，所有站点失败或投递确认不完整时组件失败。

**文件导出。** 在原采集节点保留 `output` 参数。留空不导出，可填 `日报/新闻.jsonl`、`news.json`、`news.csv` 或 `news.xml`。路径最多 8 段，仅用正斜线分隔。绝对路径、盘符、反斜线、父目录、设备名、其他扩展名均会拒绝。宿主机目标为 `<CSI_COMPONENT_ROOT>/exports/<component_run_id>/<output>`。导出文件在本次运行的临时目录中生成，采集组成功后发布，同运行不覆盖。CSV 合并不同站点的字段并对可能被识别为公式的文本加前缀。支持文件与 Reference 同时输出，结果在调度中心的执行详情中显示 `output_file` 相对路径。管理员按宿主机权限取文件，无任意目录下载接口。导出与通用数据存储的 `storage` 目录分开。为大批量 CSV 预留中间文件空间，定期核查容量、文件保留期和异常停机留下的 `.pending-` 目录。

### 16.6 构建与启动

**第一步，分别校验配置并构建。** 只运行两套项目各自的 Compose 命令，不拼接两份配置。输出完整解析配置可能暴露凭证，此处只检查服务名和语法。

```powershell
Set-Location -LiteralPath $backend
docker compose config --quiet
docker compose config --services
docker compose build csi-back-api csi-action-scheduler csi-alert-worker
Set-Location -LiteralPath $runtime
docker compose config --quiet
docker compose config --services
docker compose build csi-component-review
```

后端应列出 3 个服务，组件项目应列出 2 个。两个组件角色共用同一标签，只构建一次。构建主机需能获取 Python 基础镜像、系统包、Python 依赖及后端分词器缓存。私有 SDK 使用组件目录随附的 `csi_base_component_sdk-${CSI_RUNTIME_TAG}-py3-none-any.whl`。镜像构建安装第三方依赖后，按 `sdk.sha256` 校验选定的文件，用 `pip install --no-index --no-deps` 安装本地 SDK，再核对实际版本并执行 `pip check`。缺少对应的 wheel、摘要不符或版本不一致都会导致构建失败。无需将 SDK 发布到任何包仓库。交付包不含预构建镜像或所有第三方依赖。

**第二步，单独启动 API，先恢复管理入口。** 旧调度、手动提交和外部触发仍暂停。若前端地址匹配，可部署包内 `csi-front/dist/` 的全部内容并刷新缓存。确认 API 健康后登录管理端。

```powershell
Set-Location -LiteralPath $backend
docker compose up -d --no-deps csi-back-api
docker compose ps
docker compose logs --tail 60 csi-back-api
$port = ((docker compose port csi-back-api 8080 | Select-Object -First 1) -split ':')[-1]
Invoke-RestMethod -Uri "http://127.0.0.1:$port/health/ready"
$dbName = Read-Host '输入已核对的原 MongoDB 数据库名'
Get-Content -LiteralPath $packages -Raw -Encoding utf8 | docker compose exec -T csi-back-api python -X utf8 -m scripts.action_exit_audit --database $dbName --packages -
```

此时尚无新发布、审核记录和在线执行器，报告相应缺项属正常。先处理报告里的未结束旧行动与组件运行。带有旧执行平台、无有效制品或旧快照不兼容的行动不能改派或重试。可在行动历史和详情查看原因，按业务确认后停止被拦截的待启动行动、运行中或暂停的行动。需要重做时从蓝图新建。对旧平台曾经在途的任务，CSI 的停止记录无法证明外部进程已停止，须在原环境独立确认。已结束历史和未被使用的旧节点定义保留即可。**先排空任何已派发、可被执行器领取的遗留本机任务，再启动执行器。**

**第三步，启动独立审核和执行服务。** 审核角色不联网，执行器连接宿主机发布的 API。后端不可达时执行器重试，成功轮询才会刷新健康心跳。

```powershell
Set-Location -LiteralPath $runtime
docker compose up -d
docker compose ps
docker compose logs --tail 60 csi-component-review csi-component-executor
docker compose exec -T csi-component-review python -m pip check
docker compose exec -T csi-component-executor python -m pip check
```

打开「任务管理 → 调度中心」`/action/runtime`，检查以下项目。此时调度器未上线是正常状态。

| 检查入口 | 通过条件 | 优先排查 |
|---|---|---|
| `GET /api/v1/action/local/status` | `enabled=true`、`online=true`，有执行环境摘要，空闲时 waiting 为零 | 403 查 API 访问日志中的来源 IP、令牌。连接失败查 SERVER_HOST、SERVER_PORT、前缀和宿主机防火墙 |
| `GET /api/v1/action/local/uploads` | `enabled=true`、`online=true`。启用模型后检查 `ai_enabled` | staging 挂载、组权限、审核心跳，超过 90 秒未更新显示离线 |
| `GET /api/v1/action/local/catalog` | 返回版本列表 versions 和发布记录 published，首次允许空目录 | catalog 目录挂载及读取权限 |
| PC 与手机 | 可信管理员可访问基础组件、采集器、上传审核。无切回旧平台按钮。运行筛选仍可查旧平台历史 | 路由、访问权限、静态缓存和 API 地址 |

### 16.7 上传、试跑、发布和放行

1. 在「调度中心 → 上传审核」上传 `uploads/` 中的单个 ZIP，核对 `packages.json` 内的标识、版本及 SHA-256。不要把完整部署 ZIP 当作组件上传。
2. 检查全部源码和清单，粘贴对应 `samples/<同名>.json` 的完整内容，经人工确认后试跑。禁止在样本里放真实登录信息、业务队列和密钥。失败可更正样本并复测，修改代码须升级版本后重传。离线试跑最长 60 秒。试跑成功只生成候选记录。
3. 在「基础组件」或「采集器」中核对版本、依赖和影响范围，分别发布 7 个普通组件和 11 个生产站点。不要重复上传原 Scrapy 入口。业务采集节点沿用通用 ID `694251b96d9534925bd9f6f3`，站点在目录内使用 `collector_<站点>`。若原库存在同版本不同摘要或不同环境的记录，不覆盖原记录，改用经过重新打包、核对和审核的新版本。
4. 发布只影响之后创建的行动。沿用旧 ID 的蓝图无需重新连线。新增站点仍要配置平台选项和行动输入。旧任务不会自动迁移到最新版本。

| 版本 | 普通组件或站点 |
|---|---|
| 1.1.9 | str_list_constructor、bearblog |
| 1.0.9 | conditions_constructor、content_embedding、data_storage、html_analyze、media_processor、anwangxia、ifeng_news、nytimes_cn_news、thepaper |
| 1.0.10 | data_verify_storage |
| 1.0.8 | twitter、wforum |
| 1.0.7 | huanqiu_news、sdm_bbs |
| 1.0.6 | javbus |
| 1.0.0 | telegram，仅专用节点 |
| 1.0.9 可选 | example_news，仅演示规则模板 |

**第四步，执行两项部署检查。** 第一项在执行容器核对原包摘要、展开文件、环境锁、试跑状态、外部绑定、采集参数及导出目录可写性。仅创建并清理临时探测文件，不连业务队列，不验证生产密码正确性。第二项在 API 容器只读核对 MongoDB、Redis 心跳及目录。提供的数据库名必须与部署配置一致。脚本只使用部署环境配置，不应用系统设置文件中的待重启变更。

```powershell
Set-Location -LiteralPath $runtime
Get-Content -LiteralPath $packages -Raw -Encoding utf8 | docker compose exec -T csi-component-executor python -X utf8 -m component_runtime.runtime --root /srv/csi-components check-deployment
Set-Location -LiteralPath $backend
Get-Content -LiteralPath $packages -Raw -Encoding utf8 | docker compose exec -T csi-back-api python -X utf8 -m scripts.action_exit_audit --database $dbName --packages - --require-ready
```

报告的「阻断项」必须为空。`--require-ready` 存在阻断项时退出码 1，输入或连接错误返回 2。历史运行数无需归零。输出会列出异常行动、运行和计划的总数及前 20 个标识。先核对计划直接引用的蓝图和组件，另行检查嵌套子蓝图、上游动态站点、授权、旧代理、路径和真实写入目标。检查耗时与历史记录数有关。对于暂停的计划，恢复前按蓝图逐个核对。

**第五步，验证真实代理。** 在获准访问外部站点的目标执行容器中运行以下命令。它执行相同的本机检查，额外通过固定代理发起一次公开 Bearblog 列表页读取，不发送站点登录态，不触发行动或入库。若必须使用其他获准站点，改用第 16.8 节的隔离业务验收。不可通过改成直连绕过故障。

```powershell
Set-Location -LiteralPath $runtime
Get-Content -LiteralPath $packages -Raw -Encoding utf8 | docker compose exec -T csi-component-executor python -X utf8 -m component_runtime.runtime --root /srv/csi-components check-deployment --probe
```

**第六步，启动单实例调度器和告警。** 仅在前述检查通过、外部触发仍关闭且存量计划不会误触发时执行。不要额外启动原后台调度循环。

```powershell
Set-Location -LiteralPath $backend
docker compose up -d --no-deps csi-action-scheduler csi-alert-worker
docker compose ps
docker compose logs --tail 80 csi-action-scheduler csi-alert-worker
```

调度容器应健康。登录后检查 `GET /api/v1/action/schedules/status` 的 `online`、`last_scan_at` 及恢复、桥接与回收积压。计划尚未恢复时，先执行下列受控业务验收。

### 16.8 业务验收与恢复计划

在维护窗口中记录行动 ID、运行 ID、站点与版本、请求数、消息确认数及入库数。出现重复派发、漏采、越权、错误成功或业务数据异常时，停止放行并保存日志。

| 检查 | 通过条件 |
|---|---|
| [ ] 新建及历史 | 新建普通蓝图、手动行动和调试执行均走 `local`，无需修改原通用采集组件 ID。旧结果可查，重试旧平台执行计划明确提示重建，不生成新行动或新队列。含不兼容快照的暂停、待启动行动不可恢复或启动 |
| [ ] 独立调度 | 隔离环境验证手动、定时、暂停、恢复、停止、超时、重启与触发去重。原计划的错过和重叠策略保持有效。检查子行动、调试、流式提前消费、父子桥接和 Reference 回收 |
| [ ] 普通组件 | 用字符串和条件构造器验证输入输出、进度、日志、版本摘要和取消。用隔离目标验证 HTML、媒体、向量、实体验证存储及通用存储的实际读写和失败反馈 |
| [ ] 默认站点 | 按清单逐个测试 10 个网页站点的默认模式，使用有效栏目、时间及帖子参数。每站先限 1 页，检查标题或正文、UUID、时间、论坛父子关系和媒体字段 |
| [ ] Telegram | 先绑定已配置三项凭据的账号，运行「核验身份」。仅在明确的测试会话执行小批量历史模式并直连最终实体存储，核对消息别名、分项回执和同步进度。名单模式须另行选择，默认不下载附件 |
| [ ] 关键词 | 核对 anwangxia、ifeng_news、javbus、thepaper、twitter、wforum 的 keyword 模式。Twitter 关键词需平台资源中的 Authorization 和有效 auth_token、ct0。不得将真实登录信息写入样本或源码 |
| [ ] 混选 | 选两站、重复站点、零结果、单站异常、整组失败，核对每组仅有一条组件运行、按站点统计、诊断和终态。缺少、停用、错配或不支持所选模式时整组拦截，不能改派或漏掉站点 |
| [ ] 代理与预算 | 代理日志能对上在线请求。审核试跑显示离线且发送数为 0。隔离环境模拟代理不可达，核实没有直连，失败和重试可定位。检查详情、跳转及重试都受预算限制 |
| [ ] 导出 | 分别测试 JSON 数组、逐行 JSONL、混合字段 CSV、XML，以及同时连接 Reference。比对条数、编码、相对路径与运行 ID。输入 `../outside.json` 或绝对路径时应失败，不能在导出根外写文件。失败或取消前未发布的文件不能成为正式结果 |
| [ ] 队列与入库 | 混选两站，经独立 RabbitMQ vhost 或测试队列消费、批量写测试索引，核对 UUID、去重、消费确认、EOS 和异常 ABORT。核对取消或投递确认失败时无重复结束信号 |
| [ ] 发布与回滚 | PC 与手机查看审核、版本、日志和失败复测。同版本不同内容、未试跑和无授权发布应被拒绝。使用测试制品演练同环境回滚，历史行动保留原制品快照 |
| [ ] AI 可选 | 已配置模型时使用脱敏公开样本，检查 HTML、JSON 和组合模板的生成、固定查询参数、分页停止、请求上限、对照和失败复测。未配置模型不影响已有站点运行 |

验收通过后，逐个核对原计划的蓝图、目标站点、版本及绑定。先恢复一条低风险计划，确认触发时间、下游写入和日志，再恢复其他计划、手动入口和外部触发。再次运行两项部署检查，记录剩余警告。旧服务继续停机并关闭自动重启，保留其容器、数据和备份。卸载须另行确认。

### 16.9 故障处理与回滚

- 发现异常先暂停新增触发和计划，记录在途行动、执行器心跳、运行 ID、日志和队列状态。不要在未知结果时重跑同一个写入任务。只暂停调度器不能停止正在执行的子进程，先从管理端停止或排空，再停机。
- 若只是站点或基础组件异常，在调度中心停用问题版本或回滚到同一环境已试跑的历史版本。首次部署没有前一版本时，修复后递增版本并重新审核、绑定和发布。新建行动使用新的生效指针，历史重试仍使用冻结快照。
- 环境不匹配时核对两容器的镜像、SDK wheel 和依赖。环境锁包括 Python、平台、架构和安装包。不能从 Windows 搬运本地试跑目录到 Linux。跨环境升级先排空，保留整套旧镜像、原包、目录和绑定，发布新版本。不要直接改数据库中的摘要。
- 启动时报挂载缺失或拒绝访问，检查 UID、GID、目录组继承、只读挂载、SELinux 和文件属主。审核无网络，不应挂载业务凭证。变更组件 `.env` 中的采集配置后重新创建执行容器。调整 `bindings.json` 时核对 SHA-256 与权限，避免在途版本失去授权。
- 如需整体回退，在维护窗口排空新任务，停止新调度和触发来源，再按保留的版本成套恢复 API、前端、执行环境和配置，核对队列和数据库一致性后只恢复一个调度负责人。旧系统仅作为人工灾备选项，不会由新系统自动接管或回退。禁止以删除行动、队列、索引或数据库方式消除核查项。

**后续维护。** 制作新版 SDK 交付包时，将可信的新 wheel 放入 `csi-component-runtime/`，同步更新该目录下的 `sdk.sha256`（仅填写文件 SHA-256 小写十六进制值）和 `.env.example` 中的 `CSI_RUNTIME_TAG`。依赖版本变化时同时更新共享环境及普通组件清单声明的 SDK 依赖。仅修订构建时，使用 wheel 数字构建号（本次为 `bdist_wheel --build-number 2`）。共享环境锁记录依赖版本，不区分构建号，需另行保留镜像标签及 wheel 摘要。更新已有部署时，先确认执行器空闲，保留原镜像、构建文件和配置以便回退，更新组件目录及其 `.env` 中的 `CSI_RUNTIME_TAG`，只重建组件镜像并更新两个组件服务，再执行 `check-deployment`。部署时使用随包摘要，无需自行生成。已在完整源码工作区构建好前端并更新同版 SDK 后，可从工作区根目录重新生成交付包。下面是 Windows 开发机命令，要求已安装项目现有共享虚拟环境。打包仅收录构建输入、脱敏样本和空白模板，拒绝覆盖同名压缩包，生成后仍须检查包内配置、摘要和试跑结果。制品 ZIP 在任何改动后都要重新打包并核对绑定。

```powershell
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [Console]::OutputEncoding
Set-Location -LiteralPath csi-component-runtime
../base_components/.venv/Scripts/python.exe -B -X utf8 -m component_runtime.package_release --frontend ../csi-front/dist --output ../dist/new-release
```
