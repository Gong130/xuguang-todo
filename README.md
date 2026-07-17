# 序光 Todo｜本地优先的 DeepSeek 多智能体任务工作台

一个无需安装第三方 Python 包的本地待办应用。任务和 AI 运行记录保存在本机 SQLite 数据库中；需要智能规划时，由拆解、优先级、排期和审阅四个专职 Agent 并行分析，再由 DeepSeek 汇总为可执行计划。

## 界面预览

### 任务工作区

任务、状态、优先级、标签、计时、资料和子任务集中在同一工作区，也可以使用自然语言或纯人工方式快速添加任务。

![序光 Todo 任务工作区](docs/screenshots/task-workspace.png)

### 周报与月报

按自然周或月份聚合完成事项、任务详情、解决过程、计时、问题记录和已确认的每日总结，并生成“阶段大纲 + 详细报告”。

![序光 Todo 周报与月报](docs/screenshots/period-report.png)

## 功能

- 新建、编辑、完成、筛选、搜索和删除任务
- 自然语言快速添加：自动识别日期、时间、优先级、标签和预计时长，AI 不可用时自动使用本地规则
- 列表与四列看板视图，支持拖拽任务直接修改状态
- 工作界面仅保留当天完成的任务，较早完成内容自动归入独立“完成记录”，支持搜索及按标签、项目筛选
- 批量选择任务并统一修改状态、优先级、标签、截止时间或删除
- 优先级、截止时间、标签、预计用时、AI 备注和独立解决方案；方案支持多行完整展示、快捷编辑、搜索与导出
- 项目分组：统一归集任务、未解决问题、附件与相关每日总结；可按标签批量选择或直接多选任务加入项目
- 标签历史库：可复用曾用标签、查看使用次数和删除历史记录
- 子任务清单与完成进度；有子任务的任务卡默认展开，并支持内联新增、完成、编辑、删除和手动收起
- 每个任务可保存长笔记、本地文件、图片和网页链接，文件内容随数据库统一管理
- 任务操作时间线：按时间记录创建、编辑、状态变化、计时、笔记、附件、子任务、删除与恢复等关键操作
- 任务实际计时，支持多个任务同时运行及一键全部暂停/继续；暂停集合会保存在本机，刷新或重启后仍可继续
- 月历视图：按截止日期查看任务并从选中日期直接新建
- 独立的问题记录区：支持跟进、分析、附件、关联与按需转换为任务
- 按日期汇总当天完成的主任务与子任务，生成“大纲 + 详细内容”，确认后可在日历回看并覆盖更新
- 周报与月报：汇总任务详情、解决方案、子任务、计时、问题处理和已确认每日总结，AI 报告重复生成时覆盖当前周期版本
- 全局快捷操作中心：按 `Ctrl+K` 搜索页面、任务和计时动作；`N` 新建任务，`Q` 聚焦智能添加
- 4 个专职 Agent 并行协作，可选择参与角色，并结合现有任务避免重复规划
- AI 自动推断排期、优先级、标签、预计用时、子任务、完成标准和规划依据
- 一键导出与恢复完整 JSON 备份，备份文件不包含 API Key
- 将全部数据或指定项目导出为 Markdown、CSV 或排版后的 PDF 报告
- 本地保存 DeepSeek 配置，API Key 仅返回脱敏提示
- 核心功能使用 Python 标准库和本地 SQLite，无 npm 或云数据库依赖

## 运行要求

- Python 3.10 或更高版本
- 从源码导出 PDF 时需要 `reportlab`；桌面版已内置，无需另外安装
- 使用 AI 功能时需要网络连接和有效的 DeepSeek API Key

普通待办功能完全在本地运行，不配置 API Key 也可以使用。

## 快速开始（Windows PowerShell）

也可以直接双击项目根目录的 `start.bat`，它会启动服务并打开浏览器。

在项目目录中运行：

```powershell
$env:DEEPSEEK_API_KEY="sk-你的密钥"
python backend.py
```

看到 `Todo app running at http://127.0.0.1:8765` 后，用浏览器打开 <http://127.0.0.1:8765>。终止服务请在终端按 `Ctrl+C`。

也可以先不设置环境变量，启动后在应用的设置界面填写 API Key。环境变量更适合希望密钥不写入本地数据库的用户。

macOS 或 Linux：

```bash
export DEEPSEEK_API_KEY="sk-你的密钥"
python3 backend.py
```

> `.env.example` 是配置项参考，项目不会自动读取 `.env` 文件。请按上面的方式设置系统环境变量，或在应用设置中配置。

## Windows 桌面版

项目已经生成独立桌面程序：`dist\XuguangTodo.exe`，并在桌面创建了 `Xuguang Todo` 快捷方式。桌面版特点：

- 双击后无终端窗口，自动启动本地服务并打开应用
- 在 Windows 系统托盘持续运行
- 双击托盘图标可重新打开应用
- 右键托盘图标可打开应用、切换“开机自动启动”或完全退出
- 如果项目目录已有 `todo.db`，桌面版会继续使用现有数据

需要重新构建 EXE 时运行：

```powershell
.\build_desktop.ps1
```

重新创建桌面快捷方式：

```powershell
.\install_desktop.ps1
```

如需同时启用开机启动，可运行 `.\install_desktop.ps1 -EnableStartup`；也可以在托盘菜单中随时切换。

## 使用多智能体规划

1. 先在设置中确认 API Key、接口地址和模型。
2. 打开 AI 规划工作台，输入清晰目标，例如“下周五前完成季度复盘并组织评审”。
3. 选择本次参与的 Agent：拆解师、优先级顾问、时间规划师、审阅员。
4. 运行规划。各 Agent 会并行给出意见，协调 Agent 随后生成统一方案。
5. 可额外填写期望完成日期和每天可投入时间，使排期更贴合实际。
6. 规划生成的主任务和子任务会自动加入待办；随后仍可编辑标题、日期、优先级和工作量。

## 自然语言快速添加

在首页快速添加框直接输入一句话即可，例如：

```text
明天下午3点完成周报 #工作 高优先级 预计30分钟
```

应用会把任务标题整理为“完成周报”，并自动填写截止时间、工作标签、高优先级和 30 分钟预计用时。默认使用 DeepSeek V4 Flash 解析；网络或 API 不可用时会自动切换到本地中文规则。

快速添加框同时提供“普通添加”：它会把输入内容原样作为任务标题，不调用 AI、不解析或改写内容。页面右上角的“新建任务”则继续提供完整的人工表单。

任务卡会直接显示笔记摘要和附件名称；没有资料时也会显示添加入口。点击资料展示区或“📎”按钮可打开资料面板，保存长笔记、添加网页链接或上传不超过 8MB 的本地文件。

一次完整规划通常包含多次 DeepSeek 请求，会产生相应 API 用量。重要事项应由你最终确认；AI 给出的截止日期和优先级不应视为不可更改的决定。

## 配置项

| 环境变量 | 默认值 | 用途 |
|---|---|---|
| `DEEPSEEK_API_KEY` | 无 | DeepSeek API 密钥，推荐通过环境变量设置 |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | 兼容接口的基础地址 |
| `DEEPSEEK_MODEL` | `deepseek-v4-flash` | 使用的模型名 |
| `TODO_HOST` | `127.0.0.1` | 服务监听地址 |
| `TODO_PORT` | `8765` | 服务端口 |
| `TODO_DB_PATH` | 项目目录下 `todo.db` | SQLite 数据库位置 |
| `TODO_WEB_DIR` | 项目目录 | 前端静态文件根目录 |

也可通过 `python backend.py --host 127.0.0.1 --port 9000` 临时指定监听地址和端口。

## 数据与安全

- 默认数据文件是项目目录下的 `todo.db`。推荐直接在设置页面导出 JSON 备份，也可以停止应用后复制数据库文件。
- 设置页面恢复备份会替换当前任务数据，恢复前会要求二次确认；笔记和附件会包含在备份中，本机现有 API Key 会保留。
- 在设置页面保存的 API Key 会以明文存储在本机数据库中，不会通过读取设置的 API 返回完整值。共享电脑上建议改用环境变量。
- 服务默认只监听本机。除非已配置防火墙、鉴权和 HTTPS，否则不要把 `TODO_HOST` 改为 `0.0.0.0` 后暴露到公网。
- `.gitignore` 已排除数据库、缓存和 `.env`，但提交前仍应检查是否误放了真实密钥。

## 测试

测试同样只使用 Python 标准库，不会调用真实 DeepSeek API：

```powershell
python -m unittest discover -s tests -v
```

测试覆盖健康检查、Agent 元数据、项目分组、任务 CRUD、任务操作时间线、问题管理、周报与月报、三种报告导出、批量操作、备份恢复、AI 子任务生成、持久计时、标签历史、每日总结、输入校验以及 API Key 脱敏。

## API 摘要

- `GET /api/health`：服务与数据库状态
- `GET|POST /api/tasks`：查询或创建任务
- `GET|POST /api/projects`：查询或创建项目；`PATCH|DELETE /api/projects/{id}`：更新或删除项目
- `POST /api/tasks/smart`：解析自然语言并创建任务
- `POST /api/tasks/batch`：批量更新或删除任务
- `GET /api/backup`：导出完整备份；`POST /api/backup/restore`：恢复备份
- `GET /api/export?format=markdown|csv|pdf`：导出数据报告，可用 `project_id` 限定项目
- `GET|POST /api/daily-issues`：查询或记录问题，问题可独立跟进或按需转换为任务
- `GET /api/tags`：读取标签历史；`DELETE /api/tags/{name}`：删除历史记录
- `PATCH|DELETE /api/tasks/{id}`：更新或删除任务
- `GET|POST /api/tasks/{id}/subtasks`：读取或创建子任务
- `PATCH /api/tasks/{id}/notes`：保存任务长笔记
- `POST /api/tasks/{id}/attachments`：添加文件或链接
- `GET /api/attachments/{id}/content`：读取本地附件；`DELETE /api/attachments/{id}`：删除附件
- `PATCH|DELETE /api/subtasks/{id}`：更新或删除子任务
- `POST /api/tasks/{id}/timer/start|stop`：开始或停止任务计时
- `GET /api/timers/active`：读取当前所有运行中的计时（支持多个任务同时计时）
- `GET|POST /api/settings`：读取脱敏配置或保存配置
- `GET /api/agents`：可用 Agent 列表
- `GET|POST /api/daily-summary`：读取、保存或生成某天的复盘总结
- `GET|POST /api/period-report`：读取或生成指定自然周、月份的周期报告
- `GET /api/tasks/{id}/activities`：读取任务操作时间线
- `POST /api/ai/plan`：运行多智能体规划
- `GET /api/ai/runs`：最近的 AI 规划记录

接口错误统一返回 JSON：`{"error": "错误说明"}`。
