# AI 数据采集与分析工作台

一个本地运行的全栈笔试 Demo。使用随包的合成数据分析品牌与产品的回答表现，验证数据导入、证据溯源、异步解析、T+2 巡检和异常补偿。ChatGPT、Gemini、Perplexity 是合成数据的平台标签，采集通过离线回放完成。

## 本地启动

需要 Python 3.12、uv、Node.js 20.19+ 或 22.12+ 和 npm。以下命令在仓库根目录运行。

```powershell
uv --cache-dir .runtime/uv-cache sync --locked
npm --prefix frontend ci
npm --prefix frontend run build
uv --cache-dir .runtime/uv-cache run --no-sync uvicorn app.main:app --host 127.0.0.1 --port 8000
```

打开 [工作台](http://127.0.0.1:8000) 或 [交互式 API 文档](http://127.0.0.1:8000/docs)。数据库默认在 `.runtime/workbench.sqlite3`，首次启动自动执行 SQL 迁移。用 `WORKBENCH_DB` 指向另一个路径可从空库独立复现。使用单个 Uvicorn 服务实例运行 SQLite 队列。

前端开发时可另开终端执行 `npm --prefix frontend run dev`，访问 [Vite 开发服务](http://127.0.0.1:5173)。Vite 将 `/api` 请求代理到 8000 端口，可通过 `WORKBENCH_API_ORIGIN` 修改后端地址。

## Demo 操作

1. 点 **加载测试数据**，核对 144 条应有任务和 100 条有效完成。重复加载时新增数为零。
2. 选择 **曜星影像、Gemini、2026-10-10**，确认该范围有 4 条应有任务。打开任务详情，查看当前结论、原文、引用和历史。点 **重新解析**，查看尝试状态、模型模式与新版本。
3. 清除平台筛选，保留品牌和日期。在 **交付巡检** 以北京时间 `2026-10-12 09:00` 运行。可查看任务缺失、执行卡住和快照差异；切换到同日 `12:01` 可验证逾期。
4. 在巡检里选择 **任务缺失**，对 `P001|ChatGPT|2026-10-10` 点 **恢复**。运行时会先补采，再解析。刷新后检查同一发现显示 **已恢复**，历史缺失仍可追查。回到总览并清除筛选，当前有效完成增至 101。
5. 在快照差异中查看 `B001 / Gemini / 2026-10-10`。原报表完成 3 条、提及率 75%，按当时有效明细重算为 2 条、50%。

当前完成率以应有任务为分母，提及率以当期有效完成为分母。比率分母为零时显示空值。巡检按选择的业务基准判断，快照按生成时点对账，事后恢复更新当前指标。模型错误、原文证据违规和中断均可从尝试历史定位。

## Mock / Live

默认 `LLM_MODE=mock`，无需密钥或网络。Mock 从实际原文取证，独立于导入的 Seed 结果。要接入兼容的 Chat Completions API，在启动后端的终端设置环境变量。

```powershell
$env:LLM_MODE = 'live'
$env:LLM_BASE_URL = 'https://your-provider.example/v1'
$env:LLM_MODEL = 'your-model-name'
# 从当前终端的密钥管理方式注入 LLM_API_KEY，再启动服务
uv --cache-dir .runtime/uv-cache run --no-sync uvicorn app.main:app --host 127.0.0.1 --port 8000
```

出现 Live 配置或网络错误时查看该尝试的错误详情。设置 `LLM_MODE=mock` 并重启服务可恢复离线演示。当前交付环境未配置可用的 Live API 地址、模型与密钥，录屏采用 Mock。Live 请求结构和响应映射由自动化测试覆盖。

其他环境变量包括 `WORKBENCH_DB`、`WORKBENCH_MISSING_HOUR`（默认 9）、`WORKBENCH_QUEUE_MINUTES`（默认 60）和 `WORKBENCH_RUNNING_MINUTES`（默认 30）。

## 验收与取舍

```powershell
uv --cache-dir .runtime/uv-cache run --no-sync python -m unittest discover -s tests -v
npm --prefix frontend run build
```

SQLite 使用逻辑外键、业务键唯一约束和运行时队列条件唯一索引。保留不可变的种子历史，服务重启后继续消费排队任务，将中断的运行时尝试标为可人工重试。总览、巡检和快照重算共用有效结果规则。

已实现数据导入、总览筛选、任务详情、Mock/Live 接口、异步重解析、巡检、快照对账、离线补采以及重启和重复提交处理。自动日程、真实平台采集、生产级认证和多租户隔离属于架构说明中的扩展。

AI 工具参与了需求和规格整理、代码与测试编写、浏览器交互复核以及交付材料制作。仓库中的测试命令可复核数据计数、时点重算、证据失败、恢复幂等和重启行为。提交者可按上面的步骤人工复核，结合实际检查和修改记录填写提交说明。

## 交付材料

`docs/`、`output/` 和 `openspec/` 由 Git 忽略。请从独立交付 ZIP 查看以下材料：

- 需求规格 `docs/SRS.md`
- 两页架构说明 `output/pdf/architecture.pdf`
- 浏览器 Demo `output/workbench-demo.mp4`
