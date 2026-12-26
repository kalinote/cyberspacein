# 媒体资源处理器接入说明

入口为 `csi-component run main:run`。单条和队列配置分别见 [test_config.json](test_config.json) 和 [test_queue_config.json](test_queue_config.json)。

## 1. 适用场景与组件选择

HTML 正文流程依次连接采集器、HTML 静态分析器、媒体资源处理器和最终实体存储。已提取文本的贴文可从采集器直接进入媒体资源处理器。只想提取正文时可省略媒体节点。Telegram 消息批次继续走消息专用链路。

HTML 静态分析器只读取 `process_fields` 指定的正文。开启 `safe_raw_content` 生成净化正文，开启 `clean_content` 提取纯文本。媒体节点始终保留 `raw_content` 和 `clean_content`，按需开启以下范围，默认全部开启。

| 选项 | 适用类型 | 来源与输出 |
| --- | --- | --- |
| `process_html` | 文章、论坛 | 仅处理 `safe_raw_content`，定位图片、懒加载属性、候选图、音视频、海报、样式资源及下载链接 |
| `process_cover` | 文章、贴文 | 独立处理 `cover_image`，与正文、附件共享同一条记录的归档结果 |
| `process_attachments` | 论坛、贴文 | 优先使用 `media_resources`，缺省时读取 `files_urls`。论坛最终保存地址数组，贴文同时保留结构化媒体项 |

`base_url_field` 默认为 `url`，用于补全相对地址和提供默认 Referer。相同源地址只下载一次，同一内容只上传一次。默认沿用正文和封面的 `content_resource/<摘要>[.扩展名]` 及附件的 `media_resource/<摘要前两位>/<摘要>` 键。已托管的摘要链接优先检查对象头。只有归档成功的位置会被替换，普通超链接和正文文字保持原意。对象存储、代理、下载超时与失败策略统一配置在媒体节点。

## 2. 输入数据规范

### 每条业务数据

1. 一条业务记录对应一个可 JSON 序列化的对象，媒体项放在该对象内部。队列消息反序列化一次后应得到对象，不能是再次序列化的 JSON 字符串或媒体数组。
2. 接入完整内容链路时，爬虫或前置节点应已经提取完整 `clean_content`，并保留原始 `raw_content`。本组件原样保留这些字段，不提取正文、不生成安全 HTML，也不检查正文是否完整。
3. `platform`、`entity_type`、`source_id`、`uuid`、来源页 `url`、作者、时间等业务字段继续遵守平台及下游存储契约。本组件会保留它们，按实体类型选择可保存的文件字段。
4. 独立封面放在 `cover_image`，正文媒体由净化正文定位，附件按以下清单提供。不要为了下载封面而在正文中插入额外标签。
5. 没有提供的文件层不声明清空。显式空数组仅代表附件为空，正文和封面仍按本节点开关处理。

### 媒体清单的两种形式

**简单清单：**适用于只需要下载地址的场景。

```json
{
  "files_urls": [
    "https://example.com/image.jpg",
    "https://example.com/video.mp4"
  ]
}
```

**结构化清单：**需要保留媒体类型、封面角色、尺寸或媒体标识时使用。

```json
{
  "source_id": "example-record",
  "url": "https://example.com/records/1",
  "clean_content": "示例业务记录的完整正文。",
  "raw_content": "{\"text\":\"示例业务记录的完整正文。\",\"media_ids\":[\"image-1\",\"video-1\"]}",
  "media_resources": [
    {
      "source_url": "https://example.com/image.jpg",
      "media_id": "image-1",
      "type": "image",
      "role": "content",
      "width": 1200,
      "height": 800
    },
    {
      "source_url": "https://example.com/video.mp4",
      "media_id": "video-1",
      "type": "video",
      "role": "content"
    },
    {
      "source_url": "https://example.com/poster.jpg",
      "media_id": "video-1",
      "type": "image",
      "role": "poster"
    }
  ]
}
```

以上地址和原始 JSON 均为结构示例，需要替换为实际采集数据。

| 字段 | 爬虫要求 |
| --- | --- |
| `source_url` | 可下载项提供 HTTP/HTTPS 文件直链或可解析的相对地址。仅含媒体 ID 或文件名的条目只登记描述 |
| `type` | 可选元数据，建议使用 `image`、`video`、`audio`、`file`；当前组件保留此值，不据此选择解析器或判断实际文件格式 |
| `role` | 可选元数据，建议使用 `content`、`cover`、`poster`，用于区分正文资源、封面、视频预览图 |
| `media_id` | 可选的平台媒体标识；视频和对应封面可使用相同标识，由角色区分 |
| `width`、`height`、其他元数据 | 可选，使用可 JSON 序列化的值；组件原样保留 |

`media_resources` 中也兼容直接使用 URL 字符串。两种清单的优先级固定：

- `media_resources` 存在且不为 `null` 时，作为完整清单使用，**不会与 `files_urls` 合并**。
- `media_resources=[]` 明确表示清单为空，即使 `files_urls` 非空也不会回退。
- `media_resources` 缺失或为 `null` 时，才读取 `files_urls`；两者均缺失或为 `null` 时跳过附件层。

首次采集仅需提供源地址与平台元数据。`stored_url`、`storage_key`、`sha256`、`size`、`content_type`、`status`、`attempts`、`error` 是组件生成的结果字段，不应由爬虫伪造成功状态。

## 3. 爬虫的适配职责

- 提供返回完整文件的直链或可用来源页补全的相对地址。内联图片仅支持受限的 Base64 位图。页面、播放器、平台私有标识及分片清单应先由采集器处理。
- **视频版本：**由爬虫在平台返回的版本列表中选择需要归档的清晰度或码率，提供可直接下载的 MP4 等文件地址。视频封面另列为图片项，不能用封面代替视频。
- **签名与登录态：**由爬虫或任务配置保证地址在处理时仍有效。保留签名 URL 的完整查询参数；本组件不刷新签名、登录态或平台接口令牌。
- **下载鉴权：**通过本节点的 `download_headers` 配置 Cookie、Referer 等所需请求头，通过 `proxy_url` 或 `DOWNLOAD_PROXY` 配置代理。默认 Referer 来自业务数据的 `url`，可由节点请求头覆盖。爬虫节点的 Cookie、请求头和代理不会自动继承到本节点。
- **不同鉴权要求：**当前请求头和代理作用于整个节点，不从单项媒体元数据读取 `headers` 或 Cookie。需要不同账号或不同下载请求头的数据应连接到分别配置的处理节点；凭据不要写入会被透传和存储的媒体元数据。
- **分片或受保护媒体：**HLS/DASH 清单会返回 `skipped` 与 `unsupported_stream`，本组件没有分片合并、DRM 解密或浏览器下载能力。需要此类内容时应由独立获取流程产出可下载文件，再交给本组件归档。

同一条数据中的相同源地址共享一次处理结果，媒体条目的顺序及各自元数据仍保留；归档对象按内容哈希定位。默认最多处理 100 个不同源地址，单文件限制 50M，单条数据累计读取限制 200M，累计限制包括失败重试读取的字节。600 秒为软时间预算，阻塞请求还受连接和读取超时约束。

## 4. 接入步骤与验收

接入时，在爬虫构造每条业务记录的阶段完成以下适配：

1. 按业务要求完成正文和元数据提取，将原始数据保留在相应字段中。
2. 从响应或页面结构中提取图片、视频、音频、附件及封面，提供来源页地址并选择可下载的视频版本。
3. 选择 `files_urls` 或 `media_resources`，将独立附件写入业务记录，确认附件为空时可提供空数组。
4. 采集器在输出字典中携带实际使用的清单数组，例如 `files_urls` 或 `media_resources`。
5. 将上游业务数据的 REFERENCE 输出接口连接本节点的 `data_in`，本节点的 `data_out` 再连接下游存储或其他处理节点。
6. 配置本节点的对象存储环境变量，以及下载所需的请求头、代理、大小限制和失败策略。

验收时至少覆盖无媒体、全部成功和部分失败三种数据，检查清单是否完整、成功项是否得到归档地址、失败项是否保留源地址，以及原始正文和业务元数据是否保持输入值。有媒体的记录输出为 `empty` 时，应检查上游是否遗漏清单或被显式空的 `media_resources` 覆盖。

## 5. 输出与下游接入

| 输出字段 | 含义 |
| --- | --- |
| 原业务字段 | `clean_content`、`raw_content`、来源、作者、关系及指标等保持输入值 |
| `media_resources` | 每项包含原元数据和处理结果；`source_url` 保留源地址，`stored_url` 为成功归档地址 |
| 逐项 `status` | `stored` 为成功，`failed` 为失败，`skipped` 为数量限制或暂不支持等导致的跳过 |
| 逐项 `error` | 成功为 `null`，否则为 `{code, message, retryable}`；可供后续筛选和重试 |
| `files_urls` | 去重后的字符串数组；成功项使用归档地址，失败或跳过项保留源地址 |
| `media_summary` | `status` 为 `empty`、`complete`、`partial` 或 `failed`；同时记录 `total`、`stored`、`failed`、`skipped`，计数基于媒体条目 |

默认 `failure_policy=continue` 会传递包含失败明细的数据；需要全部媒体归档成功时配置 `failure_policy=fail`。单项可重试错误按 `max_retries` 有限重试；输入结构、配置或队列传输错误会终止组件，不在组件内无限重入队。队列模式在全部下游发送成功后才确认输入消息，EOS/ABORT 由 SDK 管理。

SDK 分别登记 `collected_html`、`cover`、`attachments` 的最终位置，正文中重复展示的位置分别保留。论坛正文已经引用的镜像附件会折叠。只有受支持的队列链路将清单传给最终实体存储，普通导出和字典结果不带内部句柄。
