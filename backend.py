#!/usr/bin/env python3
"""Zero-dependency local backend for the DeepSeek multi-agent todo app."""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import parse_qs, unquote, urlparse


ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("TODO_DB_PATH", ROOT / "todo.db"))
WEB_DIR = Path(os.getenv("TODO_WEB_DIR", ROOT))
LOCK = threading.RLock()


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


@contextmanager
def db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'todo',
                priority TEXT NOT NULL DEFAULT 'medium',
                due_date TEXT,
                tags TEXT NOT NULL DEFAULT '[]',
                estimated_minutes INTEGER,
                ai_notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ai_runs (
                id TEXT PRIMARY KEY,
                objective TEXT NOT NULL,
                result TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS daily_summaries (
                summary_date TEXT PRIMARY KEY,
                manual_notes TEXT NOT NULL DEFAULT '',
                tomorrow_plan TEXT NOT NULL DEFAULT '',
                ai_summary TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS tag_library (
                name TEXT PRIMARY KEY COLLATE NOCASE,
                created_at TEXT NOT NULL,
                last_used_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS subtasks (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                title TEXT NOT NULL,
                is_completed INTEGER NOT NULL DEFAULT 0,
                position INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            );
            CREATE TABLE IF NOT EXISTS time_entries (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                duration_seconds INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS task_notes (
                task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
                content TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS attachments (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                mime_type TEXT NOT NULL DEFAULT '',
                size INTEGER NOT NULL DEFAULT 0,
                content_base64 TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
            CREATE INDEX IF NOT EXISTS idx_tasks_due_date ON tasks(due_date);
            CREATE INDEX IF NOT EXISTS idx_tasks_completed_at ON tasks(completed_at);
            CREATE INDEX IF NOT EXISTS idx_subtasks_task ON subtasks(task_id,position);
            CREATE INDEX IF NOT EXISTS idx_time_entries_task ON time_entries(task_id,started_at);
            DROP INDEX IF EXISTS idx_one_active_timer;
            CREATE INDEX IF NOT EXISTS idx_active_timers ON time_entries(ended_at) WHERE ended_at IS NULL;
            CREATE INDEX IF NOT EXISTS idx_attachments_task ON attachments(task_id,created_at);
            """
        )
        seeded = conn.execute("SELECT value FROM settings WHERE key='tag_library_initialized'").fetchone()
        if not seeded:
            stamp = now_iso()
            for row in conn.execute("SELECT tags FROM tasks"):
                try:
                    tags = json.loads(row["tags"] or "[]")
                except json.JSONDecodeError:
                    tags = []
                for tag in tags:
                    name = str(tag).strip()[:40]
                    if name:
                        conn.execute(
                            "INSERT OR IGNORE INTO tag_library(name,created_at,last_used_at) VALUES(?,?,?)",
                            (name, stamp, stamp),
                        )
            conn.execute("INSERT INTO settings(key,value) VALUES('tag_library_initialized','1')")
        # Keep the derived "current" status consistent across upgrades and restarts.
        conn.execute(
            "UPDATE tasks SET status='doing',updated_at=? WHERE status='current' AND id NOT IN "
            "(SELECT task_id FROM time_entries WHERE ended_at IS NULL)",
            (now_iso(),),
        )
        conn.execute(
            "UPDATE tasks SET status='current',completed_at=NULL,updated_at=? WHERE id IN "
            "(SELECT task_id FROM time_entries WHERE ended_at IS NULL)",
            (now_iso(),),
        )


def task_dict(row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    try:
        item["tags"] = json.loads(item.get("tags") or "[]")
    except json.JSONDecodeError:
        item["tags"] = []
    return item


def enrich_tasks(rows: list[sqlite3.Row] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach subtasks, progress and timer totals to task rows in a bounded set of queries."""
    items = [task_dict(row) if isinstance(row, sqlite3.Row) else dict(row) for row in rows]
    if not items:
        return []
    ids = [item["id"] for item in items]
    placeholders = ",".join("?" for _ in ids)
    with db() as conn:
        sub_rows = conn.execute(
            f"SELECT * FROM subtasks WHERE task_id IN ({placeholders}) ORDER BY position,created_at", ids
        ).fetchall()
        timer_rows = conn.execute(
            f"SELECT task_id,SUM(duration_seconds) AS total FROM time_entries "
            f"WHERE task_id IN ({placeholders}) AND ended_at IS NOT NULL GROUP BY task_id", ids
        ).fetchall()
        active_rows = conn.execute(
            f"SELECT * FROM time_entries WHERE task_id IN ({placeholders}) AND ended_at IS NULL", ids
        ).fetchall()
        note_rows = conn.execute(
            f"SELECT * FROM task_notes WHERE task_id IN ({placeholders})", ids
        ).fetchall()
        attachment_rows = conn.execute(
            f"SELECT id,task_id,kind,name,mime_type,size,url,created_at FROM attachments "
            f"WHERE task_id IN ({placeholders}) ORDER BY created_at", ids
        ).fetchall()
    subtasks: dict[str, list[dict[str, Any]]] = {task_id: [] for task_id in ids}
    for row in sub_rows:
        subtask = dict(row)
        subtask["is_completed"] = bool(subtask["is_completed"])
        subtasks[row["task_id"]].append(subtask)
    totals = {row["task_id"]: int(row["total"] or 0) for row in timer_rows}
    active = {row["task_id"]: dict(row) for row in active_rows}
    notes = {row["task_id"]: row["content"] for row in note_rows}
    attachments: dict[str, list[dict[str, Any]]] = {task_id: [] for task_id in ids}
    for row in attachment_rows:
        attachments[row["task_id"]].append(dict(row))
    for item in items:
        children = subtasks[item["id"]]
        completed = sum(1 for child in children if child["is_completed"])
        item["subtasks"] = children
        item["subtask_progress"] = {"completed": completed, "total": len(children)}
        item["actual_seconds"] = totals.get(item["id"], 0)
        item["active_timer"] = active.get(item["id"])
        item["notes"] = notes.get(item["id"], "")
        item["attachments"] = attachments[item["id"]]
    return items


TASK_FIELDS = {
    "title", "description", "status", "priority", "due_date", "tags",
    "estimated_minutes", "ai_notes", "completed_at",
}
VALID_STATUS = {"todo", "doing", "current", "done", "archived"}
VALID_PRIORITY = {"low", "medium", "high", "urgent"}


class APIError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message


def validate_task(data: dict[str, Any], partial: bool = False) -> dict[str, Any]:
    clean = {k: v for k, v in data.items() if k in TASK_FIELDS}
    if not partial and not str(clean.get("title", "")).strip():
        raise APIError(400, "任务标题不能为空")
    if "title" in clean:
        clean["title"] = str(clean["title"]).strip()
        if not clean["title"]:
            raise APIError(400, "任务标题不能为空")
    if "status" in clean and clean["status"] not in VALID_STATUS:
        raise APIError(400, "无效的任务状态")
    if "priority" in clean and clean["priority"] not in VALID_PRIORITY:
        raise APIError(400, "无效的优先级")
    if "tags" in clean:
        if not isinstance(clean["tags"], list):
            raise APIError(400, "tags 必须是数组")
        clean["tags"] = json.dumps([str(x)[:40] for x in clean["tags"][:20]], ensure_ascii=False)
    if "estimated_minutes" in clean and clean["estimated_minutes"] is not None:
        try:
            clean["estimated_minutes"] = max(0, int(clean["estimated_minutes"]))
        except (TypeError, ValueError):
            raise APIError(400, "estimated_minutes 必须是整数")
    return clean


def create_task_record(data: dict[str, Any]) -> dict[str, Any]:
    clean = validate_task(data)
    task_id, stamp = str(uuid.uuid4()), now_iso()
    defaults = {"description": "", "status": "todo", "priority": "medium", "due_date": None,
                "tags": "[]", "estimated_minutes": None, "ai_notes": "", "completed_at": None}
    values = {**defaults, **clean}
    if values["status"] == "done" and not values["completed_at"]:
        values["completed_at"] = stamp
    with db() as conn:
        conn.execute(
            "INSERT INTO tasks(id,title,description,status,priority,due_date,tags,estimated_minutes,"
            "ai_notes,created_at,updated_at,completed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, values["title"], values["description"], values["status"], values["priority"],
             values["due_date"], values["tags"], values["estimated_minutes"], values["ai_notes"],
             stamp, stamp, values["completed_at"]),
        )
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    remember_tags(values["tags"])
    return enrich_tasks([row])[0]


def local_quick_parse(text: str) -> dict[str, Any]:
    """Best-effort Chinese parser used when DeepSeek is unavailable."""
    original = str(text).strip()
    if not original:
        raise APIError(400, "请输入任务内容")
    priority = "medium"
    if re.search(r"紧急|最高优先级|P0", original, re.I):
        priority = "urgent"
    elif re.search(r"高优先级|重要|P1", original, re.I):
        priority = "high"
    elif re.search(r"低优先级|不急|P3", original, re.I):
        priority = "low"

    tags = re.findall(r"#([^\s#，,]+)", original)
    tag_match = re.search(r"(?:标签|分类)[：:为]?\s*([^\s，,]+)", original)
    if tag_match:
        tags.extend(re.split(r"[、/|]", tag_match.group(1)))
    tags = list(dict.fromkeys(tag.strip()[:40] for tag in tags if tag.strip()))[:20]

    estimated_minutes = None
    estimate = re.search(r"(?:预计|大约|约|需要)?\s*(\d+(?:\.\d+)?)\s*(分钟|分|小时)", original)
    if estimate:
        amount = float(estimate.group(1))
        estimated_minutes = max(1, round(amount * (60 if estimate.group(2) == "小时" else 1)))

    now = datetime.now().astimezone()
    due_day = None
    if "后天" in original:
        due_day = now + timedelta(days=2)
    elif "明天" in original or "明日" in original:
        due_day = now + timedelta(days=1)
    elif "今天" in original or "今日" in original:
        due_day = now
    month_day = re.search(r"(?:(\d{4})年)?(\d{1,2})月(\d{1,2})[日号]?", original)
    if month_day:
        year = int(month_day.group(1) or now.year)
        try:
            due_day = now.replace(year=year, month=int(month_day.group(2)), day=int(month_day.group(3)))
            if not month_day.group(1) and due_day.date() < now.date():
                due_day = due_day.replace(year=year + 1)
        except ValueError:
            due_day = None
    iso_day = re.search(r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})", original)
    if iso_day:
        try:
            due_day = now.replace(year=int(iso_day.group(1)), month=int(iso_day.group(2)), day=int(iso_day.group(3)))
        except ValueError:
            due_day = None

    hour, minute = 18, 0
    clock = re.search(r"(?:(上午|中午|下午|晚上)\s*)?(\d{1,2})\s*(?:点|[:：])\s*(\d{1,2})?", original)
    if clock:
        period, raw_hour, raw_minute = clock.groups()
        hour, minute = int(raw_hour), int(raw_minute or 0)
        if period in {"下午", "晚上"} and hour < 12:
            hour += 12
        elif period == "中午" and hour < 11:
            hour += 12
        elif period == "上午" and hour == 12:
            hour = 0
    due_date = None
    if due_day:
        try:
            due_date = due_day.replace(hour=hour, minute=minute, second=0, microsecond=0).isoformat(timespec="seconds")
        except ValueError:
            due_date = due_day.replace(hour=18, minute=0, second=0, microsecond=0).isoformat(timespec="seconds")

    title = original
    removal_patterns = [
        r"#[^\s#，,]+", r"(?:标签|分类)[：:为]?\s*[^\s，,]+",
        r"(?:紧急|最高优先级|高优先级|低优先级|重要|不急|P[0-3])",
        r"(?:预计|大约|约|需要)?\s*\d+(?:\.\d+)?\s*(?:分钟|分|小时)",
        r"(?:今天|今日|明天|明日|后天)", r"(?:(?:20\d{2})年)?\d{1,2}月\d{1,2}[日号]?",
        r"20\d{2}[-/]\d{1,2}[-/]\d{1,2}", r"(?:(?:上午|中午|下午|晚上)\s*)?\d{1,2}\s*(?:点|[:：])\s*\d{0,2}",
    ]
    for pattern in removal_patterns:
        title = re.sub(pattern, " ", title, flags=re.I)
    title = re.sub(r"[，,；;]+", " ", title)
    title = re.sub(r"\s+", " ", title).strip(" -—：:") or original
    return {
        "title": title[:200], "description": "", "status": "todo", "priority": priority,
        "due_date": due_date, "estimated_minutes": estimated_minutes, "tags": tags,
    }


def smart_quick_parse(text: str, config: dict[str, Any] | None = None) -> tuple[dict[str, Any], str, str]:
    fallback = local_quick_parse(text)
    system = (
        "你是中文待办事项解析器。将用户的一句话转换为严格 JSON，不要 markdown。"
        "结构：{title:string,description:string,priority:'low'|'medium'|'high'|'urgent',"
        "due_date:string|null,estimated_minutes:number|null,tags:string[]}。"
        "title 只保留要做的事情，移除日期、优先级、标签和预计时长等修饰语；不要凭空添加用户未表达的任务。"
        "相对日期必须根据当前本地时间转换为带时区 ISO 8601；只给日期没给时间时使用 18:00。"
    )
    try:
        raw = deepseek_chat([
            {"role": "system", "content": system},
            {"role": "user", "content": f"当前本地时间：{now_iso()}\n输入：{text}"},
        ], config, temperature=0.1)
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("\n", 1)[1].rsplit("```", 1)[0]
        parsed = json.loads(cleaned)
        if not isinstance(parsed, dict) or not str(parsed.get("title", "")).strip():
            raise ValueError("missing title")
        parsed["status"] = "todo"
        parsed["title"] = str(parsed["title"]).strip()[:200]
        parsed["description"] = str(parsed.get("description", "")).strip()[:5000]
        parsed["priority"] = parsed.get("priority") if parsed.get("priority") in VALID_PRIORITY else fallback["priority"]
        parsed["tags"] = parsed.get("tags") if isinstance(parsed.get("tags"), list) else fallback["tags"]
        if parsed.get("estimated_minutes") is not None:
            parsed["estimated_minutes"] = max(1, int(parsed["estimated_minutes"]))
        return parsed, "deepseek", ""
    except (APIError, ValueError, TypeError, json.JSONDecodeError, IndexError) as exc:
        warning = exc.message if isinstance(exc, APIError) else "DeepSeek 返回格式异常"
        return fallback, "local", warning


def remember_tags(serialized_tags: str) -> None:
    try:
        tags = json.loads(serialized_tags or "[]")
    except json.JSONDecodeError:
        return
    stamp = now_iso()
    with db() as conn:
        for tag in tags:
            name = str(tag).strip()[:40]
            if name:
                conn.execute(
                    "INSERT INTO tag_library(name,created_at,last_used_at) VALUES(?,?,?) "
                    "ON CONFLICT(name) DO UPDATE SET last_used_at=excluded.last_used_at",
                    (name, stamp, stamp),
                )


def tag_library_data() -> list[dict[str, Any]]:
    with db() as conn:
        saved = conn.execute("SELECT name,created_at,last_used_at FROM tag_library ORDER BY last_used_at DESC,name").fetchall()
        task_rows = conn.execute("SELECT tags FROM tasks").fetchall()
    usage: dict[str, int] = {}
    for row in task_rows:
        try:
            task_tags = json.loads(row["tags"] or "[]")
        except json.JSONDecodeError:
            task_tags = []
        for tag in task_tags:
            key = str(tag).casefold()
            usage[key] = usage.get(key, 0) + 1
    return [{**dict(row), "usage_count": usage.get(row["name"].casefold(), 0)} for row in saved]


AGENTS = [
    {
        "id": "decomposer", "name": "拆解师", "icon": "🧩",
        "description": "把目标拆成明确、可执行的小步骤",
        "prompt": "你是任务拆解专家。识别依赖关系，把目标拆成每项 15-120 分钟可完成的行动。输出简洁中文。",
    },
    {
        "id": "prioritizer", "name": "优先级顾问", "icon": "🎯",
        "description": "评估价值、紧迫度与风险",
        "prompt": "你是优先级顾问。依据影响、紧迫性、风险和依赖评估目标，指出最重要的下一步。输出简洁中文。",
    },
    {
        "id": "scheduler", "name": "时间规划师", "icon": "📅",
        "description": "给出符合约束的现实排期",
        "prompt": "你是时间规划师。基于当前日期、截止时间和工作量制定留有缓冲的现实排期。输出简洁中文。",
    },
    {
        "id": "reviewer", "name": "审阅员", "icon": "🔍",
        "description": "发现遗漏并提高计划可执行性",
        "prompt": "你是计划审阅员。寻找遗漏、隐含风险和不明确的完成标准，并给出改进意见。输出简洁中文。",
    },
]


def get_setting(key: str, default: str = "") -> str:
    with db() as conn:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def deepseek_config(overrides: dict[str, Any] | None = None) -> tuple[str, str, str]:
    overrides = overrides or {}
    key = str(overrides.get("api_key") or os.getenv("DEEPSEEK_API_KEY") or get_setting("api_key"))
    base = str(overrides.get("base_url") or os.getenv("DEEPSEEK_BASE_URL") or get_setting("base_url", "https://api.deepseek.com"))
    model = str(overrides.get("model") or os.getenv("DEEPSEEK_MODEL") or get_setting("model", "deepseek-v4-flash"))
    if not key:
        raise APIError(400, "尚未配置 DeepSeek API Key")
    return key, base.rstrip("/"), model


def deepseek_chat(messages: list[dict[str, str]], config: dict[str, Any] | None = None,
                  temperature: float = 0.3) -> str:
    key, base, model = deepseek_config(config)
    payload = json.dumps({
        "model": model, "messages": messages, "temperature": temperature,
        "stream": False,
    }, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        base + "/chat/completions", data=payload, method="POST",
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=90) as response:
            result = json.loads(response.read().decode("utf-8"))
        return result["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise APIError(502, f"DeepSeek 请求失败 ({exc.code}): {detail}") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise APIError(502, f"无法连接 DeepSeek: {exc}") from exc
    except (KeyError, json.JSONDecodeError) as exc:
        raise APIError(502, "DeepSeek 返回了无法解析的响应") from exc


def task_context() -> str:
    with db() as conn:
        rows = conn.execute(
            "SELECT title,status,priority,due_date,estimated_minutes,tags FROM tasks "
            "WHERE status NOT IN ('done','archived') ORDER BY due_date IS NULL,due_date LIMIT 60"
        ).fetchall()
    tasks = []
    for row in rows:
        item = dict(row)
        try:
            item["tags"] = json.loads(item.get("tags") or "[]")
        except json.JSONDecodeError:
            item["tags"] = []
        tasks.append(item)
    return json.dumps(tasks, ensure_ascii=False)


def run_multi_agent(objective: str, config: dict[str, Any] | None = None,
                    agent_ids: list[str] | None = None) -> dict[str, Any]:
    selected = [a for a in AGENTS if not agent_ids or a["id"] in agent_ids]
    if not selected:
        raise APIError(400, "没有选择可用的 agent")
    context = task_context()
    prompt = (
        f"当前时间：{now_iso()}\n用户目标：{objective}\n当前未完成任务(JSON)：{context}\n"
        "请结合用户已有任务避免重复；主动推断合理的执行顺序、时间成本、截止时间、标签、子任务和完成标准。"
        "如果信息不足，采用保守且可执行的假设，并明确指出。"
    )
    opinions: dict[str, str] = {}
    errors: dict[str, str] = {}

    def consult(agent: dict[str, str]) -> tuple[str, str]:
        answer = deepseek_chat([
            {"role": "system", "content": agent["prompt"]},
            {"role": "user", "content": prompt},
        ], config)
        return agent["id"], answer

    with ThreadPoolExecutor(max_workers=min(4, len(selected))) as pool:
        jobs = {pool.submit(consult, a): a for a in selected}
        for future in as_completed(jobs):
            agent = jobs[future]
            try:
                aid, answer = future.result()
                opinions[aid] = answer
            except Exception as exc:  # retain partial results when one specialist fails
                errors[agent["id"]] = exc.message if isinstance(exc, APIError) else str(exc)
    if not opinions:
        raise APIError(502, "所有 agent 均调用失败：" + "; ".join(errors.values()))

    synthesis_input = json.dumps(opinions, ensure_ascii=False)
    system = (
        "你是多专家团队的总协调员。综合意见、消除冲突并检查当前任务中的重复项。返回严格 JSON，不要 markdown。"
        "结构必须为：{summary:string,insights:string[],assumptions:string[],tasks:[{title:string,description:string,"
        "priority:'low'|'medium'|'high'|'urgent',due_date:string|null,estimated_minutes:number,tags:string[],"
        "subtasks:string[],acceptance_criteria:string,rationale:string}]}。"
        "每个主任务应是清晰的成果而非空泛方向；子任务使用动词开头、可勾选，通常 2-6 项。"
        "estimated_minutes 必须现实，due_date 使用带时区 ISO 8601 或 null；不要生成与现有任务同义的重复任务。"
    )
    raw = deepseek_chat([
        {"role": "system", "content": system},
        {"role": "user", "content": f"目标：{objective}\n专家意见：{synthesis_input}"},
    ], config, temperature=0.2)
    try:
        cleaned = raw.strip()
        if cleaned.startswith("```"):
            cleaned = cleaned.split("\n", 1)[1].rsplit("```", 1)[0]
        plan = json.loads(cleaned)
    except (json.JSONDecodeError, IndexError):
        plan = {"summary": raw, "insights": [], "tasks": []}
    result = {"objective": objective, "plan": plan, "agents": opinions, "errors": errors}
    with db() as conn:
        conn.execute("INSERT INTO ai_runs VALUES (?,?,?,?)", (
            str(uuid.uuid4()), objective, json.dumps(result, ensure_ascii=False), now_iso()
        ))
    return result


def insert_generated_tasks(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    created_ids: list[str] = []
    with db() as conn:
        existing_titles = {str(row["title"]).strip().casefold() for row in conn.execute("SELECT title FROM tasks")}
    for raw in items[:30]:
        if not isinstance(raw, dict) or not str(raw.get("title", "")).strip():
            continue
        title_key = str(raw["title"]).strip().casefold()
        if title_key in existing_titles:
            continue
        prepared = dict(raw)
        rationale = str(raw.get("rationale", "")).strip()
        criteria = str(raw.get("acceptance_criteria", "")).strip()
        notes = []
        if rationale:
            notes.append("规划依据：" + rationale)
        if criteria:
            notes.append("完成标准：" + criteria)
        if notes:
            prepared["ai_notes"] = "\n".join(notes)
        clean = validate_task(prepared)
        task_id, stamp = str(uuid.uuid4()), now_iso()
        values = {
            "description": "", "status": "todo", "priority": "medium", "due_date": None,
            "tags": "[]", "estimated_minutes": None, "ai_notes": "", "completed_at": None,
            **clean,
        }
        with db() as conn:
            conn.execute(
                "INSERT INTO tasks(id,title,description,status,priority,due_date,tags,estimated_minutes,"
                "ai_notes,created_at,updated_at,completed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, values["title"], values["description"], values["status"], values["priority"],
                 values["due_date"], values["tags"], values["estimated_minutes"], values["ai_notes"],
                 stamp, stamp, values["completed_at"]),
            )
            subtasks = raw.get("subtasks", [])
            if isinstance(subtasks, list):
                for position, subtask in enumerate(subtasks[:20]):
                    title = str(subtask.get("title", "") if isinstance(subtask, dict) else subtask).strip()[:240]
                    if not title:
                        continue
                    conn.execute(
                        "INSERT INTO subtasks(id,task_id,title,is_completed,position,created_at,updated_at,completed_at) "
                        "VALUES(?,?,?,0,?,?,?,NULL)",
                        (str(uuid.uuid4()), task_id, title, position, stamp, stamp),
                    )
        remember_tags(values["tags"])
        existing_titles.add(title_key)
        created_ids.append(task_id)
    if not created_ids:
        return []
    placeholders = ",".join("?" for _ in created_ids)
    with db() as conn:
        rows = conn.execute(f"SELECT * FROM tasks WHERE id IN ({placeholders})", created_ids).fetchall()
    by_id = {item["id"]: item for item in enrich_tasks(list(rows))}
    return [by_id[task_id] for task_id in created_ids if task_id in by_id]


BACKUP_TABLES: dict[str, tuple[str, ...]] = {
    "tasks": ("id", "title", "description", "status", "priority", "due_date", "tags", "estimated_minutes",
              "ai_notes", "created_at", "updated_at", "completed_at"),
    "subtasks": ("id", "task_id", "title", "is_completed", "position", "created_at", "updated_at", "completed_at"),
    "time_entries": ("id", "task_id", "started_at", "ended_at", "duration_seconds"),
    "task_notes": ("task_id", "content", "updated_at"),
    "attachments": ("id", "task_id", "kind", "name", "mime_type", "size", "content_base64", "url", "created_at"),
    "daily_summaries": ("summary_date", "manual_notes", "tomorrow_plan", "ai_summary", "updated_at"),
    "tag_library": ("name", "created_at", "last_used_at"),
    "ai_runs": ("id", "objective", "result", "created_at"),
}


def backup_data() -> dict[str, Any]:
    with db() as conn:
        data = {table: [dict(row) for row in conn.execute(f"SELECT * FROM {table}")] for table in BACKUP_TABLES}
        data["settings"] = [dict(row) for row in conn.execute(
            "SELECT key,value FROM settings WHERE key IN ('base_url','model')"
        )]
    return {"format": "xuguang-todo-backup", "version": 1, "exported_at": now_iso(), "data": data}


def restore_backup(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("format") != "xuguang-todo-backup" or payload.get("version") != 1:
        raise APIError(400, "不是有效的序光待办备份文件")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise APIError(400, "备份数据结构不完整")
    for table in BACKUP_TABLES:
        if not isinstance(data.get(table, []), list):
            raise APIError(400, f"备份中的 {table} 数据无效")
    limits = {"tasks": 10000, "subtasks": 100000, "time_entries": 200000}
    for table, limit in limits.items():
        if len(data.get(table, [])) > limit:
            raise APIError(400, f"备份中的 {table} 数量超过限制")

    with LOCK:
        try:
            with db() as conn:
                for table in ("attachments", "task_notes", "time_entries", "subtasks", "tasks", "daily_summaries", "tag_library", "ai_runs"):
                    conn.execute(f"DELETE FROM {table}")
                for table, columns in BACKUP_TABLES.items():
                    rows = data.get(table, [])
                    placeholders = ",".join("?" for _ in columns)
                    column_sql = ",".join(columns)
                    for row in rows:
                        if not isinstance(row, dict) or any(column not in row for column in columns):
                            raise APIError(400, f"备份中的 {table} 行缺少字段")
                        conn.execute(
                            f"INSERT INTO {table}({column_sql}) VALUES({placeholders})",
                            tuple(row[column] for column in columns),
                        )
                for setting in data.get("settings", []):
                    if isinstance(setting, dict) and setting.get("key") in {"base_url", "model"}:
                        conn.execute(
                            "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                            (setting["key"], str(setting.get("value", ""))),
                        )
                conn.execute(
                    "INSERT INTO settings(key,value) VALUES('tag_library_initialized','1') "
                    "ON CONFLICT(key) DO UPDATE SET value='1'"
                )
        except sqlite3.Error as exc:
            raise APIError(400, f"备份恢复失败：{exc}") from exc
    init_db()
    return {"ok": True, "counts": {table: len(data.get(table, [])) for table in BACKUP_TABLES}}


def batch_change_tasks(payload: dict[str, Any]) -> dict[str, Any]:
    ids = payload.get("ids")
    if not isinstance(ids, list):
        raise APIError(400, "ids 必须是数组")
    task_ids = list(dict.fromkeys(str(item) for item in ids if str(item).strip()))[:500]
    if not task_ids:
        raise APIError(400, "请至少选择一个任务")
    action = payload.get("action", "update")
    if action == "delete":
        placeholders = ",".join("?" for _ in task_ids)
        with db() as conn:
            cur = conn.execute(f"DELETE FROM tasks WHERE id IN ({placeholders})", task_ids)
        return {"ok": True, "deleted": cur.rowcount, "tasks": []}
    if action != "update":
        raise APIError(400, "不支持的批量操作")

    raw_changes = payload.get("changes")
    if not isinstance(raw_changes, dict):
        raise APIError(400, "changes 必须是对象")
    add_tags = raw_changes.get("add_tags", [])
    if add_tags and not isinstance(add_tags, list):
        raise APIError(400, "add_tags 必须是数组")
    changes = validate_task({k: v for k, v in raw_changes.items() if k != "add_tags"}, partial=True)
    if changes.get("status") == "current":
        raise APIError(400, "批量设置当前进行不可用，请在任务上单独开始计时")
    if not changes and not add_tags:
        raise APIError(400, "没有可更新内容")

    stamp = now_iso()
    placeholders = ",".join("?" for _ in task_ids)
    with LOCK:
        with db() as conn:
            rows = conn.execute(f"SELECT * FROM tasks WHERE id IN ({placeholders})", task_ids).fetchall()
            found = {row["id"] for row in rows}
            for row in rows:
                item_changes = dict(changes)
                if add_tags:
                    try:
                        current_tags = json.loads(row["tags"] or "[]")
                    except json.JSONDecodeError:
                        current_tags = []
                    merged = list(dict.fromkeys([*current_tags, *(str(tag).strip()[:40] for tag in add_tags if str(tag).strip())]))[:20]
                    item_changes["tags"] = json.dumps(merged, ensure_ascii=False)
                status = item_changes.get("status")
                if status and status != "current":
                    active_rows = conn.execute(
                        "SELECT id,started_at FROM time_entries WHERE task_id=? AND ended_at IS NULL", (row["id"],)
                    ).fetchall()
                    for active in active_rows:
                        duration = max(1, int((datetime.fromisoformat(stamp) - datetime.fromisoformat(active["started_at"])).total_seconds()))
                        conn.execute(
                            "UPDATE time_entries SET ended_at=?,duration_seconds=? WHERE id=?",
                            (stamp, duration, active["id"]),
                        )
                    item_changes["completed_at"] = stamp if status == "done" else None
                item_changes["updated_at"] = stamp
                assignments = ",".join(f"{key}=?" for key in item_changes)
                conn.execute(f"UPDATE tasks SET {assignments} WHERE id=?", (*item_changes.values(), row["id"]))
            updated_rows = conn.execute(f"SELECT * FROM tasks WHERE id IN ({placeholders})", task_ids).fetchall()
    if add_tags:
        remember_tags(json.dumps(add_tags, ensure_ascii=False))
    return {"ok": True, "updated": len(found), "tasks": enrich_tasks(list(updated_rows))}


def save_task_notes(task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    content = str(payload.get("content", "")).strip()[:100_000]
    stamp = now_iso()
    with db() as conn:
        if not conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
            raise APIError(404, "任务不存在")
        conn.execute(
            "INSERT INTO task_notes(task_id,content,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(task_id) DO UPDATE SET content=excluded.content,updated_at=excluded.updated_at",
            (task_id, content, stamp),
        )
    return enriched_task_by_id(task_id)


def create_attachment(task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    kind = str(payload.get("kind", "file")).strip()
    if kind not in {"file", "link"}:
        raise APIError(400, "附件类型无效")
    name = str(payload.get("name", "")).strip()[:240]
    if not name:
        raise APIError(400, "附件名称不能为空")
    mime_type, size, content_base64, url = "", 0, "", ""
    if kind == "file":
        content_base64 = str(payload.get("data_base64", "")).strip()
        if "," in content_base64 and content_base64.startswith("data:"):
            content_base64 = content_base64.split(",", 1)[1]
        try:
            content = base64.b64decode(content_base64, validate=True)
        except (ValueError, TypeError) as exc:
            raise APIError(400, "附件内容不是有效的 Base64") from exc
        if not content:
            raise APIError(400, "附件内容为空")
        if len(content) > 8_000_000:
            raise APIError(413, "单个附件不能超过 8MB")
        size = len(content)
        mime_type = str(payload.get("mime_type", "application/octet-stream")).strip()[:120]
        if not re.fullmatch(r"[\w.+-]+/[\w.+-]+", mime_type):
            mime_type = "application/octet-stream"
    else:
        url = str(payload.get("url", "")).strip()[:4000]
        if urlparse(url).scheme.lower() not in {"http", "https"}:
            raise APIError(400, "链接必须以 http:// 或 https:// 开头")
    attachment_id, stamp = str(uuid.uuid4()), now_iso()
    with db() as conn:
        if not conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
            raise APIError(404, "任务不存在")
        conn.execute(
            "INSERT INTO attachments(id,task_id,kind,name,mime_type,size,content_base64,url,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (attachment_id, task_id, kind, name, mime_type, size, content_base64, url, stamp),
        )
    return enriched_task_by_id(task_id)


def delete_attachment(attachment_id: str) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT task_id FROM attachments WHERE id=?", (attachment_id,)).fetchone()
        if not row:
            raise APIError(404, "附件不存在")
        conn.execute("DELETE FROM attachments WHERE id=?", (attachment_id,))
        task_id = row["task_id"]
    return enriched_task_by_id(task_id)


def attachment_content(attachment_id: str) -> tuple[bytes, str]:
    with db() as conn:
        row = conn.execute(
            "SELECT kind,mime_type,content_base64 FROM attachments WHERE id=?", (attachment_id,)
        ).fetchone()
    if not row:
        raise APIError(404, "附件不存在")
    if row["kind"] != "file":
        raise APIError(400, "链接附件没有本地文件内容")
    try:
        return base64.b64decode(row["content_base64"], validate=True), row["mime_type"] or "application/octet-stream"
    except ValueError as exc:
        raise APIError(500, "附件内容已损坏") from exc


def validate_summary_date(value: Any) -> str:
    date = str(value or "").strip()
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError as exc:
        raise APIError(400, "日期格式必须为 YYYY-MM-DD") from exc
    return date


def daily_summary_data(summary_date: str) -> dict[str, Any]:
    """Return completed tasks and the saved reflection for one local calendar day."""
    summary_date = validate_summary_date(summary_date)
    with db() as conn:
        tasks = conn.execute(
            "SELECT * FROM tasks WHERE status='done' AND substr(completed_at,1,10)=? "
            "ORDER BY completed_at DESC",
            (summary_date,),
        ).fetchall()
        saved = conn.execute(
            "SELECT * FROM daily_summaries WHERE summary_date=?", (summary_date,)
        ).fetchone()
    items = [task_dict(row) for row in tasks]
    estimated = sum(int(item.get("estimated_minutes") or 0) for item in items)
    priorities = {name: sum(1 for item in items if item["priority"] == name)
                  for name in ("urgent", "high", "medium", "low")}
    return {
        "date": summary_date,
        "tasks": items,
        "stats": {
            "completed_count": len(items),
            "estimated_minutes": estimated,
            "high_priority_count": priorities["urgent"] + priorities["high"],
            "priorities": priorities,
        },
        "manual_notes": saved["manual_notes"] if saved else "",
        "tomorrow_plan": saved["tomorrow_plan"] if saved else "",
        "ai_summary": saved["ai_summary"] if saved else "",
        "updated_at": saved["updated_at"] if saved else None,
    }


def save_daily_summary(data: dict[str, Any]) -> dict[str, Any]:
    summary_date = validate_summary_date(data.get("date"))
    current = daily_summary_data(summary_date)
    notes = str(data.get("manual_notes", current["manual_notes"]))[:10_000].strip()
    tomorrow = str(data.get("tomorrow_plan", current["tomorrow_plan"]))[:10_000].strip()
    ai_summary = current["ai_summary"]
    if data.get("generate_ai"):
        if not current["tasks"]:
            raise APIError(400, "当天还没有已完成任务，暂时无法生成总结")
        task_snapshot = [{
            "title": task["title"], "description": task["description"],
            "priority": task["priority"], "tags": task["tags"],
            "estimated_minutes": task["estimated_minutes"],
        } for task in current["tasks"]]
        ai_summary = deepseek_chat([
            {
                "role": "system",
                "content": (
                    "你是简洁、务实的每日复盘助手。根据完成任务和用户笔记写中文总结。"
                    "用三段纯文本，分别以“今日成果：”“做得好的：”“明日建议：”开头；"
                    "只依据已提供的信息，不夸大，不使用 Markdown 标题，总长度 180-350 字。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps({
                    "date": summary_date,
                    "completed_tasks": task_snapshot,
                    "my_notes": notes,
                    "tomorrow_plan": tomorrow,
                }, ensure_ascii=False),
            },
        ], data.get("config"), temperature=0.35).strip()
    stamp = now_iso()
    with db() as conn:
        conn.execute(
            "INSERT INTO daily_summaries(summary_date,manual_notes,tomorrow_plan,ai_summary,updated_at) "
            "VALUES(?,?,?,?,?) ON CONFLICT(summary_date) DO UPDATE SET "
            "manual_notes=excluded.manual_notes,tomorrow_plan=excluded.tomorrow_plan,"
            "ai_summary=excluded.ai_summary,updated_at=excluded.updated_at",
            (summary_date, notes, tomorrow, ai_summary, stamp),
        )
    return daily_summary_data(summary_date)


def enriched_task_by_id(task_id: str) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        raise APIError(404, "任务不存在")
    return enrich_tasks([row])[0]


def create_subtask(task_id: str, data: dict[str, Any]) -> dict[str, Any]:
    title = str(data.get("title", "")).strip()
    if not title:
        raise APIError(400, "子任务标题不能为空")
    if len(title) > 300:
        raise APIError(400, "子任务标题不能超过 300 个字符")
    stamp, subtask_id = now_iso(), str(uuid.uuid4())
    with db() as conn:
        if not conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
            raise APIError(404, "任务不存在")
        position = conn.execute(
            "SELECT COALESCE(MAX(position),-1)+1 FROM subtasks WHERE task_id=?", (task_id,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO subtasks(id,task_id,title,is_completed,position,created_at,updated_at,completed_at) "
            "VALUES(?,?,?,0,?,?,?,NULL)",
            (subtask_id, task_id, title, position, stamp, stamp),
        )
    return enriched_task_by_id(task_id)


def update_subtask(subtask_id: str, data: dict[str, Any]) -> dict[str, Any]:
    allowed: dict[str, Any] = {}
    if "title" in data:
        title = str(data["title"]).strip()
        if not title:
            raise APIError(400, "子任务标题不能为空")
        allowed["title"] = title[:300]
    if "is_completed" in data:
        completed = bool(data["is_completed"])
        allowed["is_completed"] = int(completed)
        allowed["completed_at"] = now_iso() if completed else None
    if "position" in data:
        try:
            allowed["position"] = max(0, int(data["position"]))
        except (TypeError, ValueError) as exc:
            raise APIError(400, "position 必须是整数") from exc
    if not allowed:
        raise APIError(400, "没有可更新字段")
    allowed["updated_at"] = now_iso()
    assignments = ",".join(f"{key}=?" for key in allowed)
    with db() as conn:
        row = conn.execute("SELECT task_id FROM subtasks WHERE id=?", (subtask_id,)).fetchone()
        if not row:
            raise APIError(404, "子任务不存在")
        conn.execute(f"UPDATE subtasks SET {assignments} WHERE id=?", (*allowed.values(), subtask_id))
        task_id = row["task_id"]
    return enriched_task_by_id(task_id)


def delete_subtask(subtask_id: str) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT task_id FROM subtasks WHERE id=?", (subtask_id,)).fetchone()
        if not row:
            raise APIError(404, "子任务不存在")
        conn.execute("DELETE FROM subtasks WHERE id=?", (subtask_id,))
        task_id = row["task_id"]
    return enriched_task_by_id(task_id)


def active_timers_data() -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            "SELECT e.*,t.title AS task_title FROM time_entries e JOIN tasks t ON t.id=e.task_id "
            "WHERE e.ended_at IS NULL ORDER BY e.started_at"
        ).fetchall()
    result = []
    now = datetime.now(timezone.utc).astimezone()
    for row in rows:
        item = dict(row)
        started = datetime.fromisoformat(item["started_at"])
        item["elapsed_seconds"] = max(0, int((now - started).total_seconds()))
        result.append(item)
    return result


def active_timer_data() -> dict[str, Any] | None:
    timers = active_timers_data()
    return timers[0] if timers else None


def start_task_timer(task_id: str) -> dict[str, Any]:
    stamp = now_iso()
    with LOCK:
        with db() as conn:
            task = conn.execute("SELECT id,title,status FROM tasks WHERE id=?", (task_id,)).fetchone()
            if not task:
                raise APIError(404, "任务不存在")
            running = conn.execute(
                "SELECT e.*,t.title AS task_title FROM time_entries e JOIN tasks t ON t.id=e.task_id "
                "WHERE e.task_id=? AND e.ended_at IS NULL LIMIT 1", (task_id,)
            ).fetchone()
            if running:
                conn.execute(
                    "UPDATE tasks SET status='current',completed_at=NULL,updated_at=? WHERE id=?",
                    (stamp, task_id),
                )
                conn.commit()
                return {"timer": dict(running), "task": enriched_task_by_id(task_id)}
            conn.execute(
                "INSERT INTO time_entries(id,task_id,started_at,ended_at,duration_seconds) VALUES(?,?,?,NULL,0)",
                (str(uuid.uuid4()), task_id, stamp),
            )
            conn.execute(
                "UPDATE tasks SET status='current',completed_at=NULL,updated_at=? WHERE id=?",
                (stamp, task_id),
            )
    return {"timer": active_timer_data(), "task": enriched_task_by_id(task_id)}


def stop_task_timer(task_id: str) -> dict[str, Any]:
    stamp = now_iso()
    with LOCK:
        with db() as conn:
            running = conn.execute(
                "SELECT * FROM time_entries WHERE task_id=? AND ended_at IS NULL", (task_id,)
            ).fetchone()
            if not running:
                raise APIError(404, "该任务当前没有正在运行的计时")
            started = datetime.fromisoformat(running["started_at"])
            duration = max(1, int((datetime.fromisoformat(stamp) - started).total_seconds()))
            conn.execute(
                "UPDATE time_entries SET ended_at=?,duration_seconds=? WHERE id=?",
                (stamp, duration, running["id"]),
            )
            conn.execute(
                "UPDATE tasks SET status='doing',completed_at=NULL,updated_at=? WHERE id=?",
                (stamp, task_id),
            )
    return {"timer": None, "task": enriched_task_by_id(task_id)}


class Handler(BaseHTTPRequestHandler):
    server_version = "LocalTodo/1.0"

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[{now_iso()}] {self.address_string()} {fmt % args}")

    def send_json(self, status: int, data: Any) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PATCH, DELETE, OPTIONS")
        self.end_headers()
        self.wfile.write(body)

    def send_binary(self, status: int, content: bytes, mime_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Content-Disposition", "inline")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(content)

    def body(self) -> dict[str, Any]:
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size > 100_000_000:
                raise APIError(413, "请求体过大")
            return json.loads(self.rfile.read(size).decode("utf-8")) if size else {}
        except json.JSONDecodeError as exc:
            raise APIError(400, "JSON 格式错误") from exc

    def do_OPTIONS(self) -> None:
        self.send_json(204, {})

    def do_GET(self) -> None:
        self.dispatch("GET")

    def do_POST(self) -> None:
        self.dispatch("POST")

    def do_PATCH(self) -> None:
        self.dispatch("PATCH")

    def do_DELETE(self) -> None:
        self.dispatch("DELETE")

    def dispatch(self, method: str) -> None:
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            if not path.startswith("/api/"):
                return self.serve_static(path)
            parts = [p for p in path.split("/") if p]
            if path == "/api/health" and method == "GET":
                return self.send_json(200, {"ok": True, "time": now_iso(), "database": str(DB_PATH)})
            if path == "/api/agents" and method == "GET":
                return self.send_json(200, [{k: v for k, v in a.items() if k != "prompt"} for a in AGENTS])
            if path == "/api/tasks" and method == "GET":
                return self.list_tasks(parse_qs(parsed.query))
            if path == "/api/tasks" and method == "POST":
                return self.create_task(self.body())
            if path == "/api/tasks/smart" and method == "POST":
                payload = self.body()
                text = str(payload.get("text", "")).strip()
                parsed_task, source, warning = smart_quick_parse(text, payload.get("config"))
                task = create_task_record(parsed_task)
                return self.send_json(201, {"task": task, "parsed": parsed_task, "source": source, "warning": warning})
            if path == "/api/tasks/batch" and method == "POST":
                return self.send_json(200, batch_change_tasks(self.body()))
            if path == "/api/backup" and method == "GET":
                return self.send_json(200, backup_data())
            if path == "/api/backup/restore" and method == "POST":
                return self.send_json(200, restore_backup(self.body()))
            if path == "/api/tags" and method == "GET":
                return self.send_json(200, tag_library_data())
            if len(parts) == 3 and parts[:2] == ["api", "tags"] and method == "DELETE":
                tag_name = unquote(parts[2]).strip()
                if not tag_name:
                    raise APIError(400, "标签名称不能为空")
                with db() as conn:
                    cur = conn.execute("DELETE FROM tag_library WHERE name=? COLLATE NOCASE", (tag_name,))
                if not cur.rowcount:
                    raise APIError(404, "标签历史不存在")
                return self.send_json(200, {"ok": True})
            if path == "/api/timers/active" and method == "GET":
                timers = active_timers_data()
                return self.send_json(200, {"timers": timers, "timer": timers[0] if timers else None})
            if len(parts) == 4 and parts[:2] == ["api", "tasks"] and parts[3] == "subtasks":
                if method == "GET":
                    return self.send_json(200, enriched_task_by_id(parts[2])["subtasks"])
                if method == "POST":
                    return self.send_json(201, create_subtask(parts[2], self.body()))
            if len(parts) == 4 and parts[:2] == ["api", "tasks"] and parts[3] == "notes" and method == "PATCH":
                return self.send_json(200, save_task_notes(parts[2], self.body()))
            if len(parts) == 4 and parts[:2] == ["api", "tasks"] and parts[3] == "attachments" and method == "POST":
                return self.send_json(201, create_attachment(parts[2], self.body()))
            if len(parts) == 3 and parts[:2] == ["api", "subtasks"]:
                if method == "PATCH":
                    return self.send_json(200, update_subtask(parts[2], self.body()))
                if method == "DELETE":
                    return self.send_json(200, delete_subtask(parts[2]))
            if len(parts) == 4 and parts[:2] == ["api", "attachments"] and parts[3] == "content" and method == "GET":
                content, mime_type = attachment_content(parts[2])
                return self.send_binary(200, content, mime_type)
            if len(parts) == 3 and parts[:2] == ["api", "attachments"] and method == "DELETE":
                return self.send_json(200, delete_attachment(parts[2]))
            if (len(parts) == 5 and parts[:2] == ["api", "tasks"] and
                    parts[3] == "timer" and method == "POST"):
                if parts[4] == "start":
                    return self.send_json(200, start_task_timer(parts[2]))
                if parts[4] == "stop":
                    return self.send_json(200, stop_task_timer(parts[2]))
            if len(parts) == 3 and parts[:2] == ["api", "tasks"]:
                if method == "PATCH":
                    return self.update_task(parts[2], self.body())
                if method == "DELETE":
                    return self.delete_task(parts[2])
            if path == "/api/daily-summary" and method == "GET":
                requested = parse_qs(parsed.query).get("date", [now_iso()[:10]])[0]
                return self.send_json(200, daily_summary_data(requested))
            if path == "/api/daily-summary" and method in ("POST", "PATCH"):
                return self.send_json(200, save_daily_summary(self.body()))
            if path == "/api/settings" and method == "GET":
                return self.get_settings()
            if path == "/api/settings" and method in ("POST", "PATCH"):
                return self.save_settings(self.body())
            if path == "/api/ai/plan" and method == "POST":
                payload = self.body()
                objective = str(payload.get("objective", "")).strip()
                if not objective:
                    raise APIError(400, "objective 不能为空")
                result = run_multi_agent(objective, payload.get("config"), payload.get("agents"))
                if payload.get("create_tasks"):
                    result["created_tasks"] = insert_generated_tasks(result.get("plan", {}).get("tasks", []))
                return self.send_json(200, result)
            if path == "/api/ai/runs" and method == "GET":
                with db() as conn:
                    rows = conn.execute("SELECT * FROM ai_runs ORDER BY created_at DESC LIMIT 20").fetchall()
                return self.send_json(200, [{**dict(r), "result": json.loads(r["result"])} for r in rows])
            raise APIError(404, "接口不存在")
        except APIError as exc:
            self.send_json(exc.status, {"error": exc.message})
        except Exception as exc:
            print("Unhandled error:", repr(exc))
            self.send_json(500, {"error": "服务器内部错误"})

    def list_tasks(self, query: dict[str, list[str]]) -> None:
        where, args = [], []
        for key in ("status", "priority"):
            if query.get(key):
                where.append(f"{key}=?")
                args.append(query[key][0])
        if query.get("q"):
            where.append("(title LIKE ? OR description LIKE ?)")
            term = "%" + query["q"][0] + "%"
            args += [term, term]
        sql = "SELECT * FROM tasks" + (" WHERE " + " AND ".join(where) if where else "")
        sql += " ORDER BY CASE priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END, due_date IS NULL, due_date, created_at DESC"
        with db() as conn:
            rows = conn.execute(sql, args).fetchall()
        self.send_json(200, enrich_tasks(list(rows)))

    def create_task(self, data: dict[str, Any]) -> None:
        self.send_json(201, create_task_record(data))

    def update_task(self, task_id: str, data: dict[str, Any]) -> None:
        clean = validate_task(data, partial=True)
        if not clean:
            raise APIError(400, "没有可更新字段")
        if clean.get("status") == "done" and "completed_at" not in clean:
            clean["completed_at"] = now_iso()
        elif clean.get("status") and clean["status"] != "done" and "completed_at" not in clean:
            clean["completed_at"] = None
        clean["updated_at"] = now_iso()
        assignments = ",".join(f"{k}=?" for k in clean)
        with db() as conn:
            cur = conn.execute(f"UPDATE tasks SET {assignments} WHERE id=?", (*clean.values(), task_id))
            if not cur.rowcount:
                raise APIError(404, "任务不存在")
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if "tags" in clean:
            remember_tags(clean["tags"])
        self.send_json(200, enrich_tasks([row])[0])

    def delete_task(self, task_id: str) -> None:
        with db() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
        if not cur.rowcount:
            raise APIError(404, "任务不存在")
        self.send_json(200, {"ok": True})

    def get_settings(self) -> None:
        with db() as conn:
            values = {r["key"]: r["value"] for r in conn.execute("SELECT * FROM settings")}
        key = os.getenv("DEEPSEEK_API_KEY") or values.get("api_key", "")
        self.send_json(200, {
            "base_url": values.get("base_url", "https://api.deepseek.com"),
            "model": values.get("model", "deepseek-v4-flash"),
            "api_key_configured": bool(key),
            "api_key_hint": ("••••" + key[-4:]) if key else "",
        })

    def save_settings(self, data: dict[str, Any]) -> None:
        allowed = {k: str(v).strip() for k, v in data.items() if k in {"api_key", "base_url", "model"}}
        with db() as conn:
            for key, value in allowed.items():
                if value:
                    conn.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        self.get_settings()

    def serve_static(self, path: str) -> None:
        relative = "index.html" if path == "/" else path.lstrip("/")
        target = (WEB_DIR / relative).resolve()
        try:
            target.relative_to(WEB_DIR.resolve())
        except ValueError:
            raise APIError(403, "禁止访问")
        if not target.is_file():
            index = WEB_DIR / "index.html"
            if index.is_file() and "." not in Path(relative).name:
                target = index
            else:
                raise APIError(404, "文件不存在")
        mime = {".html": "text/html", ".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml",
                ".png": "image/png", ".ico": "image/x-icon", ".json": "application/json"}.get(target.suffix.lower(), "application/octet-stream")
        content = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime + ("; charset=utf-8" if mime.startswith("text/") else ""))
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


def main() -> None:
    parser = argparse.ArgumentParser(description="Local multi-agent todo backend")
    parser.add_argument("--host", default=os.getenv("TODO_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("TODO_PORT", "8765")))
    args = parser.parse_args()
    init_db()
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Todo app running at http://{args.host}:{args.port}")
    print(f"Database: {DB_PATH}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
