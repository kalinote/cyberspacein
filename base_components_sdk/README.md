# CSI 基础组件 SDK

自研平台使用基础包 `csi-base-component-sdk==2.19.0`，组件与采集器共用一个 wheel，已随 `csi-component-runtime` 镜像构建文件交付。站点代码以独立制品上传和发布，在线请求使用固定代理，审核使用离线样本。安装、绑定、文件导出和验收见[部署手册](../docs/action-runtime-refactor.md#16-p1p7-首次手动部署与验收)。

## 采集账号接入（兼容构建 2.19.0-4）

已授权的单站点采集任务可在站点代码中调用 `site.read_account()`。此方法不接收账号、目标、地址或凭据参数。后端根据本轮运行身份和冻结的行动配置校验权限，返回该操作的业务结果。等待占用释放或冷却结束时 SDK 持续检查任务取消状态。离线审核和未授权任务不会取得读取能力。

直接访问站点的采集器可通过 `site.report_account_status("limited", retry_after=600)` 反馈状态。原平台的爬虫名称须精确匹配已发布站点 ID。管理员在账号详情中授权具体执行用户，操作选择「反馈账号状态」，再将该账号绑定到单站点采集节点。反馈授权不包含代读权限，也不向组件传递登录材料。已接入后端代读的采集器无需重复报告适配器已经处理的异常。

| 访问结果 | 调用参数 |
|---|---|
| 平台明确要求重新认证、风控验证、验证码或封禁 | `expired`、`risk`、`captcha`、`banned`。会使旧授权版本失效 |
| 平台要求等待 | `limited` 并传入 `retry_after`，范围为 1 至 31536000 秒 |
| 代理连接失败、目标拒绝、目标访问成功 | `proxy`、`denied`、`success`。成功仅恢复连接和目标访问，不能解除平台等待或安全限制 |

每次实际访问只报告一次，不要把网络超时当成登录失效。SDK 自动附加轮次、站点、事件编号和时间，传输中断时最多重试一次。返回值中的 `applied` 表示是否首次处理。不要传递账号 ID、凭据或平台原始报错。旧任务、未授权和离线运行不具备此能力。

SDK 2.x 提供执行器无关的组件运行入口。Runner 负责初始化、心跳、取消、标准输出捕获、结构化日志、RabbitMQ 生命周期和幂等结果提交，业务组件只实现一个函数：

```python
from csi_base_component_sdk import ComponentContext, ComponentFailure


def run(ctx: ComponentContext) -> dict | None:
    ctx.logger.info("开始处理", batch_size=100)
    value = ctx.get_config("value")
    if value is None:
        raise ComponentFailure("缺少 value 配置")
    print("print 和标准 logging 也会被采集")
    ctx.report_progress(50, "处理中")
    ctx.raise_if_cancelled()
    return {"value": value}
```

SDK 2.2 起可以通过同一上下文上报服务端预注册的通用资源信号：

```python
ctx.report_signal(
    report_id="health-check:resource-1:20260730T120000Z",
    definition_key="component.demo.health",
    definition_version=1,
    resource_id="resource-1",
    resource_name="演示资源",
    value="abnormal",
    metadata={"message": "健康检查失败"},
)
```

`report_id` 必须在同一次业务观测的网络重试中保持不变。默认上报失败只记录诊断且返回 `False`；确实要求信号成功落库的组件可以传入 `required=True`。本地模式只校验并记录报告，不访问告警后端。

组件由以下命令运行：

```text
csi-component run main:run
```

所有官方基础组件均统一暴露 `main:run`，节点定义无需关心组件内部文件结构。

本地调试可传入配置文件：

```text
csi-component run main:run --local-config config.json
```

配置文件结构为：

```json
{
  "meta": {
    "action_id": "local-action",
    "node_instance_id": "local-node",
    "component_run_id": "local-run",
    "component_id": "local-component",
    "attempt": 1
  },
  "config": {},
  "inputs": {},
  "outputs": {}
}
```

远程运行参数由 CSI 后端派发，不应手工构造。组件结果仅提交至 CSI。

日志默认通过有界内存队列批量提交。Linux 使用文件描述符捕获，可覆盖 `print`、标准 `logging`、`os.write`、原生扩展以及继承标准输出的子进程；Windows 本地调试使用 `sys.stdout/sys.stderr` Tee 降级实现。业务结果不受日志提交失败影响。
