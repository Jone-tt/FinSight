# FinSight · A 股多智能体研究台

**同一组行情和公告，为什么会得出不同的判断？** FinSight 让研究员、技术分析师和舆情分析师分别取证，再让多空双方围绕同一份材料交叉质疑。你可以回看每轮论据、核对报告里的参考价，并在后续交易日检验方向判断。

**技术栈**　Python · FastAPI · LangGraph · SQLAlchemy · SSE · Vue 3 · Vite

[快速开始](#quickstart) · [系统架构](#architecture) · [验证与测试](#verification) · [配置指南](backend/README.md)

![FinSight 离线研究台，左侧展示模拟行情，右侧提供六类研究问题](assets/workspace.png)

> 截图使用合成行情与规则生成的示例文本。默认模式无需模型密钥，适合在本地复现完整的任务流程。真实分析需自行配置模型和数据源。

## 1. 用同一个问题对比三种研究方式

> 近 30 个交易日的价格走势是否支持当前估值？请列出多空双方各自的证据，指出还缺少哪些信息。

选定股票，点击示例或输入问题，在输入框下方切换策略。**只有点击「开始分析」或按 Ctrl / ⌘ + Enter 才会提交任务。**

| 策略 | 如何分工 | 适合观察什么 |
| --- | --- | --- |
| 动态选角 | 规划节点按问题选择一个或多个研究角色 | 把问题缩小到均线走势时，是否还需要调用估值和公告工具？ |
| 并行研究 | 三个分析师并发取证，投资经理汇总 | 哪些结论得到了不同来源的支持？哪些证据缺失？ |
| 多空辩论 | 并行研究后，双方先独立立论，再回应对方观点，默认共两轮 | 反方提出异议后，原判断的前提发生了什么变化？ |

想单独检查某个环节，可以在前两种策略中输入 `@技术分析师` 等角色名。辩论可由单个模型分饰两角，也可以将两方路由到不同模型。在研究报告底部展开「调用明细」即可查看实际使用的模型。

<details>
<summary>查看一次多空辩论的离线示例</summary>

![多空辩论示例，展示参考价、均线、公告摘要及双方分歧](assets/debate.png)

打开对应的研究记录，展开「工具证据」核对原始输入，再对照「辩论轮次」查看双方如何修改各自的判断。

</details>

<a id="quickstart"></a>

## 2. 快速开始

准备 Python 3.12 或 3.13、[uv](https://docs.astral.sh/uv/)、Node.js 24 和 pnpm 12。前端锁定的包管理器版本见 [package.json](frontend/package.json)。首次安装依赖需要网络。

**Windows** 可以直接运行根目录的 [start-python.cmd](start-python.cmd)。其他平台或希望分步启动的用户，在仓库根目录执行以下命令。

```bash
cd frontend
pnpm install --frozen-lockfile
pnpm run build

cd ../backend
uv run --frozen python -m app
```

打开 [研究台](http://127.0.0.1:8787) 或 [FastAPI 接口文档](http://127.0.0.1:8787/docs)。FastAPI 同时提供 Vue 构建产物和 API，默认数据保存在本地 SQLite。首次体验无需单独部署数据库或缓存服务。

### 切换到真实服务

将 [backend/.env.example](backend/.env.example) 复制为 `backend/.env`，按需填写后重启后端。

| 需要的能力 | 本地配置 |
| --- | --- |
| 查看外部行情 | 设置 `FI_MARKET=live`。切换股票会读取报价和日线，不会创建分析任务。 |
| 使用大语言模型 | 填写 `FI_BASE_URL`、`FI_API_KEY` 和 `FI_MODELS=["模型标识"]`。网关须兼容 OpenAI Chat Completions 的流式响应、工具调用和 JSON 输出。 |
| 多模型分工 | 在同一网关配置多个模型标识，用 `FI_ROLE_MODELS` 覆盖角色路由。配置 `FI_PRICES` 后可估算调用费用。 |
| 检索公开研报 | 可选接入 [InsightAgent](https://github.com/Jone-tt/InsightAgent) 的文档 MCP 服务，或配置独立的 Streamable HTTP 工具。基础研究流程无需 Embedding 模型或向量数据库。 |

行情与模型开关相互独立。只开启行情时，分析文字仍由演示规则生成。启用外部服务前，请确认问题、工具证据和历史摘要可以发送给相应服务商。配置文件、密钥和本地数据库请留在本机。

<a id="architecture"></a>

## 3. 系统架构

```mermaid
flowchart TD
    UI["Vue 3 研究台"] -->|创建、取消、续看| API["FastAPI 会话服务"]
    API -->|SSE 事件| UI
    API --> Plan["LangGraph 角色规划"]
    Plan --> R["研究员 · 估值与研报"]
    Plan --> T["技术分析师 · 日线与均线"]
    Plan --> S["舆情分析师 · 公告"]
    R --> Join["合并输出与工具证据"]
    T --> Join
    S --> Join
    Join -->|仅指定分析师| Save["提交结果和终态事件"]
    Join -->|综合研究| Judge["投资经理汇总"]
    Join -->|辩论模式| Debate["多空独立立论与交叉质疑"]
    Debate --> Judge
    Judge --> Review{"报价与来源核验"}
    Review -->|首次冲突，修订一次| Judge
    Review -->|通过或标记降级| Save
    Save --> SQL[("SQLite / PostgreSQL")]
    API <-->|任务与事件回放| SQL
    API -.->|可选加速| Redis[("Redis Streams")]
    SQL --> Check["符合条件的观点延期验证"]
```

### 工作流如何处理不完整的证据

| 场景 | 执行行为 | 代码入口 |
| --- | --- | --- |
| 多个角色请求同一数据 | 在同一会话内共享工具任务与结果，各角色只能调用被授权的工具 | [workflow.py](backend/app/workflow.py) · [tools.py](backend/app/tools.py) |
| 研究员失败或所有角色均失败 | 终止本次研究，保留已经完成的输出。普通综合研究缺少一个补充角色时可以继续汇总 | [Research.gather](backend/app/workflow.py) |
| 引用不存在的工具，或参考价与报价不一致 | 允许一次修订。仍有冲突或角色、工具结果不完整时，保留原文并放弃结构化方向 | [Research.review](backend/app/workflow.py) |
| 模型流中断 | 首段正文发出前可以重试或切换模型。已发送正文后停止重试，避免重复拼接 | [models.py](backend/app/models.py) |

报价核验的范围限于声明字段、来源名称和执行完整性。报告中其他数字、因果推断和未来预测仍需人工核对。

### 刷新页面与重启服务

- **浏览器断线**。首次连接用一次性凭证启动任务。重连时，客户端以最后收到的事件序号换取续看凭证，按序补齐消息。Redis 缺少事件时回读 SQL。
- **后端重启**。服务扫描运行中的会话，结合 LangGraph 检查点与分支快照恢复。中断节点可能再次调用外部服务，无法保证只计费一次。
- **用户取消**。数据库条件更新决定最终状态，任务协作停止。已经发给模型提供商的请求可能仍会产生费用。

实现见 [会话服务](backend/app/service.py)、[事件存储](backend/app/store.py) 和 [事件订阅](frontend/src/live.js)。

<a id="verification"></a>

## 4. 验证与测试

**研究观点如何复盘？** 当外部行情和真实模型同时开启，且核验通过、方向明确时，系统创建待验证记录。默认取分析日和报价日中较晚者之后的第 5 根已收盘日线，与原参考价比较。当日行情不参与验证。结果展示方向是否一致和参考价变化，不模拟成交、复权、手续费或滑点。

**工程测试覆盖什么？** 测试包括动态选角、多轮辩论、工具调用、预算耗尽、模型故障切换、SSE 游标、取消、重启恢复、MCP 和历史验证。协议测试使用受控响应，Redis 测试使用 fakeredis。测试通过只能说明所测行为符合预期，不能证明多智能体提高了投资预测准确率。

```bash
# 在仓库根目录执行
cd backend
uv run --frozen pytest -q
uv run --frozen ruff check app tests
uv run --frozen ruff format --check app tests

cd ../frontend
pnpm install --frozen-lockfile
pnpm test:unit
pnpm run build
```

浏览器回归、PostgreSQL、Redis 以及研报服务的配置见 [运行指南](backend/README.md)。

## 5. 仓库导览

| 路径 | 内容 |
| --- | --- |
| [backend/app](backend/app/) | Python 服务、智能体工作流、模型路由、工具与会话存储 |
| [backend/tests](backend/tests/) | 工作流、API、外部协议与浏览器测试 |
| [frontend/src](frontend/src/) | Vue 3 研究台、流式订阅、证据核对与报告导出 |
| [frontend/tests](frontend/tests/) | 提问参数、消息重放、图表和文本渲染测试 |

## 6. 使用边界

FinSight 面向本地单用户、单进程运行。研究记录在同一实例内共享，请勿直接暴露到公网。外部行情与公告受上游可用性及授权范围限制。项目仅供学习与研究，输出不构成投资建议。

[MIT License](LICENSE)
