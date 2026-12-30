# FinSight 多智能体研究台

FinSight 使用 FastAPI 提供研究接口与静态页面，LangGraph 编排多个角色的工作，SQLite 或 PostgreSQL 持久化研究记录。

## 先试一次

Windows 需要 uv、Python 3.12 或 3.13、Node.js 24、pnpm 12。双击根目录的 [start-python.cmd](../start-python.cmd)，等终端出现 Uvicorn running，打开 [研究台](http://127.0.0.1:8787) 或 [API 文档](http://127.0.0.1:8787/docs)。用 Ctrl+C 停止。首次安装需要网络。以后只改 Python 可以直接在 backend 运行 `uv run --frozen python -m app`。

1. 切换股票后会展示报价与近日走势。选择“动态选角”，点击“技术走势”示例，再点击“开始分析”。仅切换股票、选择示例或“换一组”不会调用模型。已有报告时，点击“新研究”可以重新选择。
2. 选择“多空辩论”，输入“综合分析基本面和风险”。打开左侧记录，展开“辩论轮次”，对比独立立论与交叉质疑。
3. 刷新页面检查恢复。再次研究同一股票，查看记录里的记忆数量。用 `@研究员` 可定向执行单个角色，辩论模式不接受指定角色。

**默认是可复现的离线演示。** LangGraph、工具、事件、数据库、预算和恢复均实际运行。行情来自合成样本，文字由规则生成，模拟用量按角色步骤计数。离线记录不会进入正式观点验证。演示结果只能用于理解软件行为。

## 连接真实服务

在本目录执行 `Copy-Item .env.example .env`（只在没有 .env 时执行），按需要配置并重启。密钥仅放本机的 backend/.env。配置项见 [.env.example](.env.example)。

| 功能 | 配置 |
| --- | --- |
| 外部行情 | `FI_MARKET=live`。当前支持以 0、3、6 开头的沪深六位代码。腾讯报价、估值、未复权日线，东方财富公告。行情失败有明确标记，不会补入模拟价格。公告标题仅代表有限的公开信息。 |
| 对话模型 | `FI_BASE_URL` 填兼容 OpenAI 的 API 根路径，包含供应商所需的 /v1 等前缀。填写 `FI_API_KEY`、`FI_MODELS=["模型A","模型B"]`。网关需要支持 chat/completions、tools、JSON 模式和流式 usage。 |
| 模型分工 | 同一网关的首个模型默认主用，第二个默认供看空方使用。可设 `FI_ROLE_MODELS={"PORTFOLIO_MANAGER":"模型B"}`。可选池只有一个模型时属于同模型双角色。故障切换后以记录中 traces 的实际模型为准。 |
| 用量治理 | `FI_PRICES` 为模型 ID 到每百万输入、输出 token 单价数组的映射，所有价格用同一币种。启用 `FI_MAX_COST` 需有价格和已知用量。并行中的调用可能已经产生费用，不能保证账单硬封顶。缺少 usage 时字节数仅作预算估算，费用为空。 |
| 数据库 | 默认本目录 finsight.sqlite。可设 `FI_DATABASE=postgresql+psycopg://用户:口令@127.0.0.1:5432/finsight`，推荐单独创建库。应用启动会创建 fi_session、fi_event、fi_ticket 和 LangGraph 的 checkpoint 表。不要连接原 RAG 的业务库。 |
| Redis | 可选 `FI_REDIS_URL=redis://127.0.0.1:6379/0`。保存行情缓存和带序号的事件流，断连或缺段回读 SQL。 |
| 本机访问 | 固定监听 127.0.0.1:8787。设置 `FI_ACCESS_TOKEN` 后页面提示输入访问凭证。当前按单个本地用户运行，共享同一分析历史。不要直接暴露到公网，或启动多个后端进程共用任务库。 |

真实模型会收到问题、当前工具证据及符合条件的历史摘要。配置付费网关前确认其费用和数据使用范围。调试前端可以另开终端，在 frontend 中执行 `pnpm run dev`，开发入口是 http://127.0.0.1:3011。

## 复用已有 InsightAgent

已有项目通过 stdio 暴露 `packages.mcp_servers.doc_knowledge`。在 backend/.env 中启用下面这一行即可，路径指向你信任的本地源码。启动进程时只使用该目录自己的虚拟环境，原项目须已能独立完成文档检索。

```dotenv
FI_INSIGHT_ROOT=/path/to/InsightAgent
```

在研究员参与的任务中明确输入“检索研报，分析销售毛利率变化”。[reports.py](app/reports.py) 用股票代码与用户问题拼成 query，仅调用 `search_docs`，固定 `corpus_scope=public_report` 和 `top_k=5`。返回后再次过滤公开范围，保留 doc_id、doc_title、page_no、chunk_id 和每条最多 1000 字原文。搜索结果仍需要核对公司和报告期，股票代码只作为关键词。不开启数据仓库或沙箱工具。

启用后即使主模型离线，也可能触发原项目的向量化和重排费用。默认未开启。其他 MCP 服务可设置 FI_MCP_URL 走 Streamable HTTP，工具默认接收 stock_code、query、top_k。两种配置并存时优先使用 InsightAgent。

## 沿着请求读代码

| 要回答的问题 | 从哪里读 | 如何验证 |
| --- | --- | --- |
| 为什么先创建再连接？ | [main.py](app/main.py) → [store.py](app/store.py) | initiate 只创建记录，30 秒一次性 ticket 被首次 SSE 消费后才启动。恢复票绑定游标，无法启动任务。 |
| 动态与固定编排有何区别？ | [workflow.py](app/workflow.py) 的 plan、graph、gather | AUTO 优先使用模型选角并校验白名单，离线或格式错误时用规则。固定模式并行运行三个分析师，按角色名合并。 |
| 工具结果如何共享？ | [tools.py](app/tools.py)、Research.tool | 必需数据先取一次，模型可以追加调用。一次请求内同名工具共享任务，参数不能越过当前股票。历史记忆按股票和演示环境隔离，取最近 20 次完成记录中的至多 3 份合格摘要。 |
| 怎样处理幻觉和异常？ | [models.py](app/models.py)、Research.review | 校验结构、声明的报价和来源名称。异常时最多修订一次，未通过或数据缺失则不采纳方向。仅核对声明字段，不能证明全文正确。已经流出文字后禁止模型重试。 |
| 断网和重启有什么差别？ | [service.py](app/service.py) 的 open、stream、execute | 断网只停订阅，按序号补发。进程重启扫描 RUNNING，使用 LangGraph 检查点、分支快照和事件恢复。中断节点可能重新调用模型，外部请求没有恰好一次保证。取消只停止本地等待，不能承诺供应商立即停止计费。 |
| 如何验证历史观点？ | Service.verify、verify_direction | 仅对通过检查的真实模型和外部行情的 UP/DOWN 建任务。每小时检查一次，按分析日与报价日较晚者之后第 N 根已收盘日线比较，排除当日。默认 N=5。仅统计参考价变化，无成交、费用或复权模拟。 |

## 运行验证

在 backend 目录执行以下命令。pytest 用临时库并隔离本地模型配置，协议测试使用受控的模型响应与 MCP 服务。Redis 测试使用 fakeredis。

```powershell
uv run --frozen pytest -q
uv run --frozen ruff check app tests
uv run --frozen ruff format --check app tests
```

安装 Chrome 后，在 `frontend` 目录执行 `pnpm install --frozen-lockfile`、`pnpm test:unit` 和 `pnpm run build`。然后切回 `backend` 运行浏览器测试。脚本在临时目录启动独立的离线服务，验证移动端布局、示例提问、辩论、记录回放、指定角色、断线重连与取消。

```powershell
uv run --frozen --with playwright python tests/browser.py
```
