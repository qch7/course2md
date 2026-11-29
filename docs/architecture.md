# 架构

```
        浏览器（web/ 构建的前端）
                   │ REST /api/v1 + SSE
                   ▼
┌─────────── Hub（控制面 + 权威存储与展示）─────────────┐
│ 账号与鉴权 · 课程 / 任务编排 · 笔记版本 · 课程对话    │
│ 阶段任务队列（租约） · 产物对象库（objects/ + GC）    │
│ 轻量落盘（output）直接在 Hub 写出转写文件             │
└───────────────────────────────────────────────────────┘
          ▲ 计算节点主动连接（网状多连）：注册能力、领取任务、回传产物
   ┌──────┴──────────────┬─────────────────────┐
 本机节点（web 默认启用）  个人电脑节点            GPU 服务器节点
 （server 默认纯 Hub，可加 --with-node）
```

**职责分离**：
- **Hub（控制面与权威存储）**：负责界面展示、账号鉴权、课程与任务编排、转写落盘（`output` 阶段声明 `hub_only=True`，直接在 Hub 执行，无需内置节点）、任务输出目录与 `objects/` 内容寻址存储，并定期 GC 清理已无引用且超过宽限期的孤立对象。
- **Node（计算面与临时缓存）**：负责网络解析、下载、转写、抽帧、AI 校对、整理与追问。节点的临时工作文件在阶段完成并回传 Hub 后立即清理；下载的视频作为 `download` 阶段的产物上传到 Hub，转写与抽帧由任意具备能力的节点从 Hub 取回，不再绑定下载它的节点，节点上的副本缓存到 `COURSE2MD_WORKER_CACHE_DAYS` 结束以便复用。整理完成后的视频清理分两部分：Hub 上的（`cleanup` 阶段，`hub_only`）由 Hub 在本机完成，节点上的（`node_cleanup` 阶段）派给用过视频的节点；各由 `delete_video`、`delete_node_video` 控制。需要读原视频的阶段声明 `needs_media`，其余阶段不会把视频取到节点上。
- **完全本地部署（`course2md web`）**：等价于「本地 Hub + 本机节点」同进程运行，同时也可网状连出到多个外部 Hub。
- **服务器部署（`course2md server`）**：默认以纯 Hub 运行（不启动内置节点），避免无算力服务器抢占任务；单机带算力服务器可通过 `--with-node` 显式启用本机节点。

`pipeline.run_job` 依次把阶段交给执行器：命令行使用进程内执行器，Hub 使用队列执行器，计算阶段由具备相应能力的节点领取执行。
`JobOptions.until` 指定运行到哪个阶段为止（含该阶段，默认 `organize`），它不属于任何阶段的 `cache_options`：提前停下的课次之后用「从某个阶段重新运行」从下一阶段继续，已完成的阶段原样复用；提前停下时不清理下载的视频。
阶段之间只传递可序列化的产物；产物按内容哈希保存，同一任务重跑时在同任务与同用户作用域内复用未变更阶段的结果。

Hub 为各课次独立推进流水线，同一课次的整理与后续对话按顺序执行；等待离线节点的课次不会阻塞其他课次。
运行编号、当前操作、取消意图与阶段任务保存在数据库，Hub 重启后接回原来的阶段任务。
节点执行和上传期间持续续约，正常退出时归还任务；远程追问与视频清理由节点队列执行。
回传文件先在课程目录外暂存，完成任务时在数据库锁内校验租约，再发布文件。
复用结果前检查截图、笔记、配图和转写文件；关联文件已丢失时重新派发该阶段。

## 两层调度

Hub 里有两个队列，处在不同层次，不是重复实现：

| | 作业层：`JobManager._queue` | 阶段层：`core.queue.TaskQueue` |
|---|---|---|
| 调度对象 | 整个课次的一次运行（流水线，或一条对话请求） | 流水线里的单个阶段 |
| 存放位置 | 进程内存（重启后由数据库里的任务状态重建） | 数据库（持久，带租约） |
| 消费者 | 每个课次一个编排线程，调用 `pipeline.run_job` | 具备 `requires` 能力的节点（内置节点或远程节点） |
| 并行规则 | 不同课次并行；同一课次的运行与对话严格串行 | 按能力与亲和关系领取，同一任务多个阶段可在不同节点执行 |
| 解决的问题 | 课次间互不阻塞、课内顺序、取消与重启恢复 | 让算力可以分布在多台机器上，节点离线可重新派发 |

一次课次运行的路径：`JobManager.submit` 把作业放进作业层队列 → 课次编排线程调用 `run_job` → `QueueExecutor` 把每个阶段写进阶段层队列并等待结果 → 节点领取、执行并回传产物。编排线程在等待节点时只是阻塞，不占用算力。

命令行（`course2md run`）没有这两层：`LocalExecutor` 在当前进程里直接调用阶段。

新增功能时按这个边界放置：需要“按课次排队、保持课内顺序”的放作业层；需要“交给能力合适的机器执行”的写成阶段，由阶段层调度。不要在阶段里再造队列，也不要让作业层感知具体节点。

Anki 导出使用课程工作区中的结构化记录；Obsidian 同步只复制笔记及其引用的图片，并保留目标中被用户修改的文件。

## 源码

| 目录 | 职责 |
|---|---|
| `src/course2md/stages/` | 流水线阶段（download、media、frames、proofread、output、organize）、chat、cleanup 与 sessions（在节点上列出课次）任务、阶段注册表、任务选项、产物格式、执行器 |
| `src/course2md/hub/service/storage.py` | 存储管理：按课次统计任务目录里的产物类型并按类型清理（只删文件、保留阶段记录） |
| `src/course2md/pipeline.py` | 编排阶段、选择主音轨、写出 `job.json`、清理下载的视频 |
| `src/course2md/core/` | 基础设施：数据库与迁移、阶段任务队列、账号、凭证加密、笔记版本（不含业务领域逻辑） |
| `src/course2md/storage/` | 按内容寻址的产物存储 |
| `src/course2md/worker/` | 节点执行循环、能力检测、HTTP 客户端（`course2md worker`） |
| `src/course2md/hub/` | FastAPI 应用、`/api/v1` 路由、节点接口、登录、请求与响应模型、业务逻辑 |
| `src/course2md/jobs/` | 任务管理（课程与任务记录、按课次执行、重启恢复、课程对话） |
| `src/course2md/export.py` | Anki 导出与保留本地修改的 Obsidian 增量同步 |
| `src/course2md/asr/` | 音频解码、faster-whisper 转写与空隙回填、幻觉过滤、输出格式 |
| `src/course2md/frames/` | 按时间抽帧、保存截图，对已有截图应用筛选策略 |
| `src/course2md/agents/` | Agent 预设接口与注册表、内置 DSH / Codex 预设、统一的 CLI 运行器 |
| `src/course2md/refine/` | AI 校对、课程记录与两版笔记、读图、课程对话 |
| `src/course2md/frame_selectors/` | 画面筛选策略接口、内置策略与注册表 |
| `src/course2md/plugins.py` | 各扩展点共用的插件发现（内置、入口点、环境变量） |
| `src/course2md/errors.py` | 业务错误基类，节点失败后在 Hub 还原为原类型 |
| `src/course2md/resolvers/` | 来源解析插件接口、注册表、本地文件解析 |
| `src/course2md/config/` | 配置 Schema、配置文件与 `.env` 加载 |
| `src/course2md/util/` | 文本、ffmpeg、子进程、`job://` 路径转换等无业务依赖的工具 |
| `web/` | 前端（Vue 3 + TypeScript），接口类型由 `docs/api/openapi.json` 生成 |
| `deploy/` | Dockerfile、Docker Compose、Caddyfile |

## 分层

上层可以导入下层，反之不行；同一行的模块彼此独立。约束写在 `pyproject.toml` 的 `[tool.importlinter]`，由 `uv run lint-imports` 在 CI 中检查。

```
cli
hub
jobs
worker
pipeline
stages
export | doctor
refine
asr | frames
config
agents | resolvers | frame_selectors | core
plugins | storage | util | errors
```

## 接口

所有接口位于 `/api/v1`，运行中的 Hub 在 `/api/docs` 提供交互式文档；OpenAPI 文件随仓库保存在 `docs/api/openapi.json`，
由 `scripts/export_openapi.py` 生成，前端据此生成 TypeScript 类型。任务进度通过 `GET /api/v1/jobs/{id}/events`（SSE）推送。
