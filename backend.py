#!/usr/bin/env python3
"""Zero-dependency local backend for the DeepSeek multi-agent todo app."""

from __future__ import annotations

import argparse
import base64
import csv
import html
import io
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
from urllib.parse import parse_qs, quote, unquote, urlparse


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
            CREATE TABLE IF NOT EXISTS projects (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                description TEXT NOT NULL DEFAULT '',
                color TEXT NOT NULL DEFAULT '#6366f1',
                auto_tags TEXT NOT NULL DEFAULT '[]',
                auto_assign_enabled INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                deleted_at TEXT
            );
            CREATE TABLE IF NOT EXISTS tasks (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                solution TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'todo',
                priority TEXT NOT NULL DEFAULT 'medium',
                due_date TEXT,
                tags TEXT NOT NULL DEFAULT '[]',
                estimated_minutes INTEGER,
                ai_notes TEXT NOT NULL DEFAULT '',
                project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT,
                deleted_at TEXT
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
            CREATE TABLE IF NOT EXISTS knowledge_articles (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT '',
                tags TEXT NOT NULL DEFAULT '[]',
                content TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS daily_summaries (
                summary_date TEXT PRIMARY KEY,
                manual_notes TEXT NOT NULL DEFAULT '',
                tomorrow_plan TEXT NOT NULL DEFAULT '',
                ai_summary TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                confirmed_manual_notes TEXT NOT NULL DEFAULT '',
                confirmed_ai_summary TEXT NOT NULL DEFAULT '',
                confirmed_at TEXT
            );
            CREATE TABLE IF NOT EXISTS daily_issues (
                id TEXT PRIMARY KEY,
                summary_date TEXT NOT NULL,
                content TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open',
                severity TEXT NOT NULL DEFAULT 'medium',
                tags TEXT NOT NULL DEFAULT '[]',
                follow_up_at TEXT,
                solution TEXT NOT NULL DEFAULT '',
                ai_analysis TEXT NOT NULL DEFAULT '',
                project_id TEXT REFERENCES projects(id) ON DELETE SET NULL,
                converted_task_id TEXT REFERENCES tasks(id) ON DELETE SET NULL,
                resolved_at TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                deleted_at TEXT
            );
            CREATE TABLE IF NOT EXISTS daily_issue_updates (
                id TEXT PRIMARY KEY,
                issue_id TEXT NOT NULL REFERENCES daily_issues(id) ON DELETE CASCADE,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS daily_issue_attachments (
                id TEXT PRIMARY KEY,
                issue_id TEXT NOT NULL REFERENCES daily_issues(id) ON DELETE CASCADE,
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                mime_type TEXT NOT NULL DEFAULT '',
                size INTEGER NOT NULL DEFAULT 0,
                content_base64 TEXT NOT NULL DEFAULT '',
                url TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS daily_issue_task_links (
                issue_id TEXT NOT NULL REFERENCES daily_issues(id) ON DELETE CASCADE,
                task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL,
                PRIMARY KEY(issue_id,task_id)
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
                description TEXT NOT NULL DEFAULT '',
                is_completed INTEGER NOT NULL DEFAULT 0,
                position INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            );
            CREATE TABLE IF NOT EXISTS time_entries (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                subtask_id TEXT REFERENCES subtasks(id) ON DELETE SET NULL,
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
            CREATE TABLE IF NOT EXISTS task_activities (
                id TEXT PRIMARY KEY,
                task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
                action TEXT NOT NULL,
                content TEXT NOT NULL,
                metadata TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS period_reports (
                period_type TEXT NOT NULL,
                period_key TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                ai_report TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY(period_type,period_key)
            );
            CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
            CREATE INDEX IF NOT EXISTS idx_tasks_due_date ON tasks(due_date);
            CREATE INDEX IF NOT EXISTS idx_tasks_completed_at ON tasks(completed_at);
            CREATE INDEX IF NOT EXISTS idx_daily_issues_status_date ON daily_issues(status,summary_date);
            CREATE INDEX IF NOT EXISTS idx_daily_issue_updates_issue ON daily_issue_updates(issue_id,created_at);
            CREATE INDEX IF NOT EXISTS idx_daily_issue_attachments_issue ON daily_issue_attachments(issue_id,created_at);
            CREATE INDEX IF NOT EXISTS idx_daily_issue_task_links_task ON daily_issue_task_links(task_id);
            DROP TRIGGER IF EXISTS reopen_daily_issue_before_task_delete;
            CREATE TRIGGER reopen_daily_issue_before_task_delete
            BEFORE DELETE ON tasks
            BEGIN
                UPDATE daily_issues SET status='open',converted_task_id=NULL,updated_at=datetime('now')
                WHERE converted_task_id=OLD.id AND status='converted';
            END;
            CREATE INDEX IF NOT EXISTS idx_subtasks_task ON subtasks(task_id,position);
            CREATE INDEX IF NOT EXISTS idx_time_entries_task ON time_entries(task_id,started_at);
            DROP INDEX IF EXISTS idx_one_active_timer;
            CREATE INDEX IF NOT EXISTS idx_active_timers ON time_entries(ended_at) WHERE ended_at IS NULL;
            CREATE INDEX IF NOT EXISTS idx_attachments_task ON attachments(task_id,created_at);
            CREATE INDEX IF NOT EXISTS idx_task_activities_task ON task_activities(task_id,created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_period_reports_updated ON period_reports(updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_knowledge_articles_updated ON knowledge_articles(updated_at DESC);
            """
        )
        existing_issue_columns = {row["name"] for row in conn.execute("PRAGMA table_info(daily_issues)")}
        issue_column_migrations = {
            "severity": "TEXT NOT NULL DEFAULT 'medium'",
            "tags": "TEXT NOT NULL DEFAULT '[]'",
            "follow_up_at": "TEXT",
            "solution": "TEXT NOT NULL DEFAULT ''",
            "ai_analysis": "TEXT NOT NULL DEFAULT ''",
            "project_id": "TEXT REFERENCES projects(id) ON DELETE SET NULL",
            "resolved_at": "TEXT",
            "deleted_at": "TEXT",
        }
        for column, declaration in issue_column_migrations.items():
            if column not in existing_issue_columns:
                conn.execute(f"ALTER TABLE daily_issues ADD COLUMN {column} {declaration}")
        existing_summary_columns = {row["name"] for row in conn.execute("PRAGMA table_info(daily_summaries)")}
        summary_column_migrations = {
            "confirmed_manual_notes": "TEXT NOT NULL DEFAULT ''",
            "confirmed_ai_summary": "TEXT NOT NULL DEFAULT ''",
            "confirmed_at": "TEXT",
        }
        for column, declaration in summary_column_migrations.items():
            if column not in existing_summary_columns:
                conn.execute(f"ALTER TABLE daily_summaries ADD COLUMN {column} {declaration}")
        existing_task_columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
        if "solution" not in existing_task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN solution TEXT NOT NULL DEFAULT ''")
        if "project_id" not in existing_task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN project_id TEXT REFERENCES projects(id) ON DELETE SET NULL")
        if "deleted_at" not in existing_task_columns:
            conn.execute("ALTER TABLE tasks ADD COLUMN deleted_at TEXT")
        existing_subtask_columns = {row["name"] for row in conn.execute("PRAGMA table_info(subtasks)")}
        if "description" not in existing_subtask_columns:
            conn.execute("ALTER TABLE subtasks ADD COLUMN description TEXT NOT NULL DEFAULT ''")
        existing_time_entry_columns = {row["name"] for row in conn.execute("PRAGMA table_info(time_entries)")}
        if "subtask_id" not in existing_time_entry_columns:
            conn.execute("ALTER TABLE time_entries ADD COLUMN subtask_id TEXT REFERENCES subtasks(id) ON DELETE SET NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_time_entries_subtask ON time_entries(subtask_id,started_at)")
        existing_project_columns = {row["name"] for row in conn.execute("PRAGMA table_info(projects)")}
        if "deleted_at" not in existing_project_columns:
            conn.execute("ALTER TABLE projects ADD COLUMN deleted_at TEXT")
        if "auto_tags" not in existing_project_columns:
            conn.execute("ALTER TABLE projects ADD COLUMN auto_tags TEXT NOT NULL DEFAULT '[]'")
        if "auto_assign_enabled" not in existing_project_columns:
            conn.execute("ALTER TABLE projects ADD COLUMN auto_assign_enabled INTEGER NOT NULL DEFAULT 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_project ON tasks(project_id,status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_daily_issues_project ON daily_issues(project_id,status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_deleted ON tasks(deleted_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_daily_issues_deleted ON daily_issues(deleted_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_projects_deleted ON projects(deleted_at)")
        seeded = conn.execute("SELECT value FROM settings WHERE key='tag_library_initialized'").fetchone()
        if not seeded:
            stamp = now_iso()
            for row in conn.execute("SELECT tags FROM tasks WHERE deleted_at IS NULL"):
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


def project_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    item = dict(row)
    try:
        tags = json.loads(item.get("auto_tags") or "[]")
    except (json.JSONDecodeError, TypeError):
        tags = []
    item["auto_tags"] = tags if isinstance(tags, list) else []
    item["auto_assign_enabled"] = bool(item.get("auto_assign_enabled"))
    return item


def enrich_tasks(rows: list[sqlite3.Row] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Attach subtasks, progress and timer totals to task rows in a bounded set of queries."""
    items = [task_dict(row) if isinstance(row, sqlite3.Row) else dict(row) for row in rows]
    if not items:
        return []
    ids = [item["id"] for item in items]
    project_ids = list({item.get("project_id") for item in items if item.get("project_id")})
    placeholders = ",".join("?" for _ in ids)
    with db() as conn:
        sub_rows = conn.execute(
            f"SELECT * FROM subtasks WHERE task_id IN ({placeholders}) ORDER BY position,created_at", ids
        ).fetchall()
        timer_rows = conn.execute(
            f"SELECT task_id,SUM(duration_seconds) AS total FROM time_entries "
            f"WHERE task_id IN ({placeholders}) AND ended_at IS NOT NULL GROUP BY task_id", ids
        ).fetchall()
        subtask_timer_rows = conn.execute(
            f"SELECT subtask_id,SUM(duration_seconds) AS total FROM time_entries "
            f"WHERE task_id IN ({placeholders}) AND subtask_id IS NOT NULL AND ended_at IS NOT NULL "
            "GROUP BY subtask_id", ids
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
        project_rows = conn.execute(
            f"SELECT * FROM projects WHERE deleted_at IS NULL AND id IN ({','.join('?' for _ in project_ids)})", project_ids
        ).fetchall() if project_ids else []
    subtasks: dict[str, list[dict[str, Any]]] = {task_id: [] for task_id in ids}
    for row in sub_rows:
        subtask = dict(row)
        subtask["is_completed"] = bool(subtask["is_completed"])
        subtasks[row["task_id"]].append(subtask)
    totals = {row["task_id"]: int(row["total"] or 0) for row in timer_rows}
    active = {row["task_id"]: dict(row) for row in active_rows}
    subtask_totals = {row["subtask_id"]: int(row["total"] or 0) for row in subtask_timer_rows}
    active_subtasks = {row["subtask_id"]: dict(row) for row in active_rows if row["subtask_id"]}
    notes = {row["task_id"]: row["content"] for row in note_rows}
    attachments: dict[str, list[dict[str, Any]]] = {task_id: [] for task_id in ids}
    projects = {row["id"]: project_dict(row) for row in project_rows}
    for row in attachment_rows:
        attachments[row["task_id"]].append(dict(row))
    for item in items:
        children = subtasks[item["id"]]
        for child in children:
            child["actual_seconds"] = subtask_totals.get(child["id"], 0)
            child["active_timer"] = active_subtasks.get(child["id"])
        completed = sum(1 for child in children if child["is_completed"])
        item["subtasks"] = children
        item["subtask_progress"] = {"completed": completed, "total": len(children)}
        item["actual_seconds"] = totals.get(item["id"], 0)
        item["active_timer"] = active.get(item["id"])
        item["notes"] = notes.get(item["id"], "")
        item["attachments"] = attachments[item["id"]]
        item["project"] = projects.get(item.get("project_id"))
    return items


TASK_FIELDS = {
    "title", "description", "solution", "status", "priority", "due_date", "tags",
    "estimated_minutes", "ai_notes", "completed_at", "project_id",
}
VALID_STATUS = {"todo", "doing", "current", "done", "archived"}
VALID_PRIORITY = {"low", "medium", "high", "urgent"}
VALID_ISSUE_STATUS = {"open", "investigating", "waiting", "resolved", "converted", "archived"}
VALID_ISSUE_SEVERITY = {"low", "medium", "high", "blocking"}


class APIError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message


def normalize_project_auto_tags(value: Any) -> str:
    if not isinstance(value, list):
        raise APIError(400, "项目自动归集标签必须是数组")
    result: list[str] = []
    seen: set[str] = set()
    for raw in value[:20]:
        tag = str(raw).strip()[:40]
        key = tag.casefold()
        if tag and key not in seen:
            seen.add(key)
            result.append(tag)
    return json.dumps(result, ensure_ascii=False)


def auto_project_for_tags(tags_value: Any, conn: sqlite3.Connection) -> dict[str, Any] | None:
    try:
        tags = json.loads(tags_value or "[]") if isinstance(tags_value, str) else list(tags_value or [])
    except (json.JSONDecodeError, TypeError):
        tags = []
    task_tags = {str(tag).strip().casefold() for tag in tags if str(tag).strip()}
    if not task_tags:
        return None
    rows = conn.execute(
        "SELECT p.*,p.rowid AS _creation_order FROM projects p "
        "WHERE p.deleted_at IS NULL AND p.auto_assign_enabled=1 ORDER BY p.created_at,p.rowid"
    ).fetchall()
    best: dict[str, Any] | None = None
    best_score = 0
    for row in rows:
        project = project_dict(row)
        rule_tags = {str(tag).strip().casefold() for tag in project["auto_tags"] if str(tag).strip()}
        score = len(task_tags & rule_tags)
        if score > best_score:
            best, best_score = project, score
    return best


TASK_STATUS_NAMES = {"todo": "待处理", "doing": "进行中", "current": "当前进行", "done": "已完成", "archived": "已归档"}
TASK_PRIORITY_NAMES = {"low": "低", "medium": "中", "high": "高", "urgent": "紧急"}


def add_task_activity(task_id: str, action: str, content: str, metadata: dict[str, Any] | None = None,
                      conn: sqlite3.Connection | None = None, created_at: str | None = None) -> None:
    values = (
        str(uuid.uuid4()), task_id, str(action)[:60], str(content).strip()[:2000],
        json.dumps(metadata or {}, ensure_ascii=False), created_at or now_iso(),
    )
    sql = "INSERT INTO task_activities(id,task_id,action,content,metadata,created_at) VALUES(?,?,?,?,?,?)"
    if conn is not None:
        conn.execute(sql, values)
        return
    with db() as own_conn:
        own_conn.execute(sql, values)


def task_activity_data(task_id: str) -> list[dict[str, Any]]:
    with db() as conn:
        if not conn.execute("SELECT 1 FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)).fetchone():
            raise APIError(404, "任务不存在")
        rows = conn.execute(
            "SELECT * FROM task_activities WHERE task_id=? ORDER BY created_at DESC,rowid DESC LIMIT 300",
            (task_id,),
        ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        try:
            item["metadata"] = json.loads(item.get("metadata") or "{}")
        except json.JSONDecodeError:
            item["metadata"] = {}
        result.append(item)
    return result


def task_change_description(before: dict[str, Any], changes: dict[str, Any]) -> tuple[str, str] | None:
    descriptions: list[str] = []
    changed_fields: list[str] = []
    for field, value in changes.items():
        if field in {"updated_at", "completed_at"} or before.get(field) == value:
            continue
        changed_fields.append(field)
        if field == "status":
            descriptions.append(f"状态：{TASK_STATUS_NAMES.get(before.get(field), before.get(field))} → {TASK_STATUS_NAMES.get(value, value)}")
        elif field == "priority":
            descriptions.append(f"优先级：{TASK_PRIORITY_NAMES.get(before.get(field), before.get(field))} → {TASK_PRIORITY_NAMES.get(value, value)}")
        elif field == "title":
            descriptions.append(f"标题更新为“{value}”")
        elif field == "description":
            descriptions.append("更新了任务说明")
        elif field == "solution":
            descriptions.append("更新了解决方案或解决过程")
        elif field == "due_date":
            descriptions.append(f"截止时间调整为 {value or '未设置'}")
        elif field == "estimated_minutes":
            descriptions.append(f"预计用时调整为 {value or 0} 分钟")
        elif field == "tags":
            try:
                labels = json.loads(value or "[]")
            except (json.JSONDecodeError, TypeError):
                labels = []
            descriptions.append("标签更新为 " + ("、".join(f"#{tag}" for tag in labels) or "无标签"))
        elif field == "project_id":
            descriptions.append("调整了所属项目")
        elif field == "ai_notes":
            descriptions.append("更新了 AI 备注")
    if not descriptions:
        return None
    action = ("status_changed" if changed_fields == ["status"] else
              "priority_changed" if changed_fields == ["priority"] else "updated")
    return action, "；".join(descriptions)


def normalize_project_id(value: Any) -> str | None:
    project_id = str(value or "").strip()
    if not project_id:
        return None
    with db() as conn:
        exists = conn.execute("SELECT 1 FROM projects WHERE id=? AND deleted_at IS NULL", (project_id,)).fetchone()
    if not exists:
        raise APIError(400, "所选项目不存在")
    return project_id


def validate_task(data: dict[str, Any], partial: bool = False) -> dict[str, Any]:
    clean = {k: v for k, v in data.items() if k in TASK_FIELDS}
    if not partial and not str(clean.get("title", "")).strip():
        raise APIError(400, "任务标题不能为空")
    if "title" in clean:
        clean["title"] = str(clean["title"]).strip()
        if not clean["title"]:
            raise APIError(400, "任务标题不能为空")
    for text_field, limit in (("description", 20_000), ("solution", 50_000)):
        if text_field in clean:
            clean[text_field] = str(clean[text_field] or "").strip()[:limit]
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
    if "project_id" in clean:
        clean["project_id"] = normalize_project_id(clean["project_id"])
    return clean


def create_task_record(data: dict[str, Any]) -> dict[str, Any]:
    clean = validate_task(data)
    task_id, stamp = str(uuid.uuid4()), now_iso()
    defaults = {"description": "", "solution": "", "status": "todo", "priority": "medium", "due_date": None,
                "tags": "[]", "estimated_minutes": None, "ai_notes": "", "completed_at": None,
                "project_id": None}
    values = {**defaults, **clean}
    if values["status"] == "done" and not values["completed_at"]:
        values["completed_at"] = stamp
    with db() as conn:
        auto_project = None
        if not values["project_id"]:
            auto_project = auto_project_for_tags(values["tags"], conn)
            if auto_project:
                values["project_id"] = auto_project["id"]
        conn.execute(
            "INSERT INTO tasks(id,title,description,solution,status,priority,due_date,tags,estimated_minutes,"
            "ai_notes,project_id,created_at,updated_at,completed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (task_id, values["title"], values["description"], values["solution"], values["status"], values["priority"],
             values["due_date"], values["tags"], values["estimated_minutes"], values["ai_notes"],
             values["project_id"], stamp, stamp, values["completed_at"]),
        )
        add_task_activity(task_id, "created", "创建了任务", {"source": "manual_or_api"}, conn, stamp)
        if auto_project:
            add_task_activity(
                task_id, "project_auto_assigned", f"根据标签自动加入项目“{auto_project['name']}”",
                {"project_id": auto_project["id"], "matched_tags": auto_project["auto_tags"]}, conn, stamp,
            )
        row = conn.execute("SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)).fetchone()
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
            "SELECT title,description,solution,status,priority,due_date,estimated_minutes,tags FROM tasks "
            "WHERE deleted_at IS NULL AND status NOT IN ('done','archived') ORDER BY due_date IS NULL,due_date LIMIT 60"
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
        "结构必须为：{summary:string,insights:string[],assumptions:string[],tasks:[{title:string,description:string,solution:string,"
        "priority:'low'|'medium'|'high'|'urgent',due_date:string|null,estimated_minutes:number,tags:string[],"
        "subtasks:string[],acceptance_criteria:string,rationale:string}]}。"
        "每个主任务应是清晰的成果而非空泛方向；solution 给出清晰、可直接执行的推荐方案；子任务使用动词开头、可勾选，通常 2-6 项。"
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


def insert_generated_tasks(
    items: list[dict[str, Any]], project_id: Any = None, shared_tags: Any = None,
) -> list[dict[str, Any]]:
    selected_project_id = normalize_project_id(project_id) if project_id else None
    if shared_tags is None:
        common_tags: list[str] = []
    elif isinstance(shared_tags, list):
        common_tags, seen_tags = [], set()
        for raw_tag in shared_tags[:20]:
            tag = str(raw_tag).strip().lstrip("#")[:40]
            key = tag.casefold()
            if tag and key not in seen_tags:
                seen_tags.add(key)
                common_tags.append(tag)
    else:
        raise APIError(400, "批量标签必须是数组")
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
        if common_tags:
            generated_tags = prepared.get("tags", [])
            if not isinstance(generated_tags, list):
                generated_tags = []
            merged_tags, seen_tags = [], set()
            for raw_tag in [*common_tags, *generated_tags]:
                tag = str(raw_tag).strip().lstrip("#")[:40]
                key = tag.casefold()
                if tag and key not in seen_tags:
                    seen_tags.add(key)
                    merged_tags.append(tag)
            prepared["tags"] = merged_tags[:20]
        if selected_project_id:
            prepared["project_id"] = selected_project_id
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
            "description": "", "solution": "", "status": "todo", "priority": "medium", "due_date": None,
            "tags": "[]", "estimated_minutes": None, "ai_notes": "", "completed_at": None, "project_id": None,
            **clean,
        }
        with db() as conn:
            auto_project = None
            if not values["project_id"]:
                auto_project = auto_project_for_tags(values["tags"], conn)
                if auto_project:
                    values["project_id"] = auto_project["id"]
            conn.execute(
                "INSERT INTO tasks(id,title,description,solution,status,priority,due_date,tags,estimated_minutes,"
                "ai_notes,project_id,created_at,updated_at,completed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, values["title"], values["description"], values["solution"], values["status"], values["priority"],
                 values["due_date"], values["tags"], values["estimated_minutes"], values["ai_notes"],
                 values["project_id"], stamp, stamp, values["completed_at"]),
            )
            add_task_activity(task_id, "created", "由多 Agent 规划创建任务", {"source": "multi_agent"}, conn, stamp)
            if auto_project:
                add_task_activity(
                    task_id, "project_auto_assigned", f"根据标签自动加入项目“{auto_project['name']}”",
                    {"project_id": auto_project["id"], "matched_tags": auto_project["auto_tags"]}, conn, stamp,
                )
            subtasks = raw.get("subtasks", [])
            if isinstance(subtasks, list):
                for position, subtask in enumerate(subtasks[:20]):
                    title = str(subtask.get("title", "") if isinstance(subtask, dict) else subtask).strip()[:240]
                    description = str(subtask.get("description", "") if isinstance(subtask, dict) else "").strip()[:20_000]
                    if not title:
                        continue
                    conn.execute(
                        "INSERT INTO subtasks(id,task_id,title,description,is_completed,position,created_at,updated_at,completed_at) "
                        "VALUES(?,?,?,?,0,?,?,?,NULL)",
                        (str(uuid.uuid4()), task_id, title, description, position, stamp, stamp),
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
    "projects": ("id", "name", "description", "color", "auto_tags", "auto_assign_enabled",
                 "created_at", "updated_at", "deleted_at"),
    "tasks": ("id", "title", "description", "solution", "status", "priority", "due_date", "tags", "estimated_minutes",
              "ai_notes", "project_id", "created_at", "updated_at", "completed_at", "deleted_at"),
    "subtasks": ("id", "task_id", "title", "description", "is_completed", "position", "created_at", "updated_at", "completed_at"),
    "time_entries": ("id", "task_id", "subtask_id", "started_at", "ended_at", "duration_seconds"),
    "task_notes": ("task_id", "content", "updated_at"),
    "attachments": ("id", "task_id", "kind", "name", "mime_type", "size", "content_base64", "url", "created_at"),
    "task_activities": ("id", "task_id", "action", "content", "metadata", "created_at"),
    "daily_summaries": ("summary_date", "manual_notes", "tomorrow_plan", "ai_summary", "updated_at",
                        "confirmed_manual_notes", "confirmed_ai_summary", "confirmed_at"),
    "daily_issues": ("id", "summary_date", "content", "status", "severity", "tags", "follow_up_at",
                     "solution", "ai_analysis", "project_id", "converted_task_id", "resolved_at", "created_at", "updated_at", "deleted_at"),
    "daily_issue_updates": ("id", "issue_id", "content", "created_at"),
    "daily_issue_attachments": ("id", "issue_id", "kind", "name", "mime_type", "size",
                                "content_base64", "url", "created_at"),
    "daily_issue_task_links": ("issue_id", "task_id", "created_at"),
    "period_reports": ("period_type", "period_key", "start_date", "end_date", "ai_report", "updated_at"),
    "tag_library": ("name", "created_at", "last_used_at"),
    "ai_runs": ("id", "objective", "result", "created_at"),
    "knowledge_articles": ("id", "title", "category", "tags", "content", "created_at", "updated_at"),
}

BACKUP_DEFAULTS: dict[str, dict[str, Any]] = {
    "projects": {"auto_tags": "[]", "auto_assign_enabled": 0, "deleted_at": None},
    "tasks": {"solution": "", "project_id": None, "deleted_at": None},
    "subtasks": {"description": ""},
    "time_entries": {"subtask_id": None},
    "daily_summaries": {"confirmed_manual_notes": "", "confirmed_ai_summary": "", "confirmed_at": None},
    "daily_issues": {
        "severity": "medium", "tags": "[]", "follow_up_at": None, "solution": "",
        "ai_analysis": "", "project_id": None, "resolved_at": None, "deleted_at": None,
    },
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
    limits = {
        "tasks": 10000, "subtasks": 100000, "time_entries": 200000, "daily_issues": 50000,
        "daily_issue_updates": 200000, "daily_issue_attachments": 100000,
        "daily_issue_task_links": 100000, "knowledge_articles": 20000,
    }
    for table, limit in limits.items():
        if len(data.get(table, [])) > limit:
            raise APIError(400, f"备份中的 {table} 数量超过限制")

    with LOCK:
        try:
            with db() as conn:
                for table in ("daily_issue_attachments", "daily_issue_updates", "daily_issue_task_links",
                              "daily_issues", "attachments", "task_notes", "time_entries", "subtasks",
                              "task_activities", "tasks", "daily_summaries", "period_reports", "tag_library",
                              "ai_runs", "knowledge_articles", "projects"):
                    conn.execute(f"DELETE FROM {table}")
                for table, columns in BACKUP_TABLES.items():
                    rows = data.get(table, [])
                    placeholders = ",".join("?" for _ in columns)
                    column_sql = ",".join(columns)
                    for row in rows:
                        defaults = BACKUP_DEFAULTS.get(table, {})
                        if not isinstance(row, dict) or any(column not in row and column not in defaults for column in columns):
                            raise APIError(400, f"备份中的 {table} 行缺少字段")
                        conn.execute(
                            f"INSERT INTO {table}({column_sql}) VALUES({placeholders})",
                            tuple(row[column] if column in row else defaults[column] for column in columns),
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
            stamp = now_iso()
            conn.execute(
                f"UPDATE time_entries SET ended_at=?,duration_seconds=MAX(1,CAST((julianday(?) - julianday(started_at))*86400 AS INTEGER)) "
                f"WHERE task_id IN ({placeholders}) AND ended_at IS NULL", (stamp, stamp, *task_ids)
            )
            cur = conn.execute(
                f"UPDATE tasks SET deleted_at=?,updated_at=? WHERE id IN ({placeholders}) AND deleted_at IS NULL",
                (stamp, stamp, *task_ids),
            )
            for task_id in task_ids:
                if conn.execute("SELECT 1 FROM tasks WHERE id=? AND deleted_at=?", (task_id, stamp)).fetchone():
                    add_task_activity(task_id, "deleted", "任务被移入回收站", conn=conn, created_at=stamp)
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
            rows = conn.execute(f"SELECT * FROM tasks WHERE deleted_at IS NULL AND id IN ({placeholders})", task_ids).fetchall()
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
                auto_project = None
                resulting_project_id = item_changes.get("project_id", row["project_id"])
                if "tags" in item_changes and not resulting_project_id:
                    auto_project = auto_project_for_tags(item_changes["tags"], conn)
                    if auto_project:
                        item_changes["project_id"] = auto_project["id"]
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
                activity = task_change_description(dict(row), item_changes)
                if activity:
                    add_task_activity(row["id"], activity[0], "批量操作：" + activity[1], conn=conn, created_at=stamp)
                if auto_project:
                    add_task_activity(
                        row["id"], "project_auto_assigned", f"根据标签自动加入项目“{auto_project['name']}”",
                        {"project_id": auto_project["id"], "matched_tags": auto_project["auto_tags"]}, conn, stamp,
                    )
            updated_rows = conn.execute(f"SELECT * FROM tasks WHERE deleted_at IS NULL AND id IN ({placeholders})", task_ids).fetchall()
    if add_tags:
        remember_tags(json.dumps(add_tags, ensure_ascii=False))
    return {"ok": True, "updated": len(found), "tasks": enrich_tasks(list(updated_rows))}


def save_task_notes(task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    content = str(payload.get("content", "")).strip()[:100_000]
    stamp = now_iso()
    with db() as conn:
        if not conn.execute("SELECT 1 FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)).fetchone():
            raise APIError(404, "任务不存在")
        previous = conn.execute("SELECT content FROM task_notes WHERE task_id=?", (task_id,)).fetchone()
        conn.execute(
            "INSERT INTO task_notes(task_id,content,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(task_id) DO UPDATE SET content=excluded.content,updated_at=excluded.updated_at",
            (task_id, content, stamp),
        )
        if not previous or previous["content"] != content:
            add_task_activity(task_id, "notes_updated", "更新了任务长笔记", conn=conn, created_at=stamp)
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
        if not conn.execute("SELECT 1 FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)).fetchone():
            raise APIError(404, "任务不存在")
        conn.execute(
            "INSERT INTO attachments(id,task_id,kind,name,mime_type,size,content_base64,url,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (attachment_id, task_id, kind, name, mime_type, size, content_base64, url, stamp),
        )
        add_task_activity(
            task_id, "attachment_added", f"添加了{'链接' if kind == 'link' else '附件'}“{name}”",
            {"attachment_id": attachment_id, "kind": kind}, conn, stamp,
        )
    return enriched_task_by_id(task_id)


def delete_attachment(attachment_id: str) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT task_id,name,kind FROM attachments WHERE id=?", (attachment_id,)).fetchone()
        if not row:
            raise APIError(404, "附件不存在")
        conn.execute("DELETE FROM attachments WHERE id=?", (attachment_id,))
        task_id = row["task_id"]
        add_task_activity(task_id, "attachment_deleted", f"删除了{'链接' if row['kind'] == 'link' else '附件'}“{row['name']}”", conn=conn)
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


def normalize_issue_tags(value: Any) -> str:
    if isinstance(value, str):
        source = re.split(r"[,，、]", value)
    elif isinstance(value, list):
        source = value
    else:
        source = []
    tags = list(dict.fromkeys(str(tag).strip()[:40] for tag in source if str(tag).strip()))[:20]
    return json.dumps(tags, ensure_ascii=False)


def normalize_issue_follow_up(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise APIError(400, "跟进时间格式无效") from exc
    return text[:40]


def daily_issue_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    item = dict(row)
    try:
        item["tags"] = json.loads(item.get("tags") or "[]")
    except json.JSONDecodeError:
        item["tags"] = []
    raw_analysis = str(item.get("ai_analysis") or "").strip()
    if raw_analysis:
        try:
            item["ai_analysis"] = json.loads(raw_analysis)
        except json.JSONDecodeError:
            item["ai_analysis"] = {"summary": raw_analysis, "possible_causes": [], "suggestions": [], "missing_info": []}
    else:
        item["ai_analysis"] = None
    item["is_converted"] = bool(item.get("converted_task_id"))
    try:
        created = datetime.fromisoformat(str(item["created_at"]))
        now = datetime.now(created.tzinfo) if created.tzinfo else datetime.now()
        item["age_days"] = max(0, (now.date() - created.date()).days)
    except (ValueError, TypeError, KeyError):
        item["age_days"] = 0
    item["follow_up_due"] = False
    if item.get("follow_up_at") and item.get("status") not in {"resolved", "archived"}:
        try:
            follow = datetime.fromisoformat(str(item["follow_up_at"]).replace("Z", "+00:00"))
            now = datetime.now(follow.tzinfo) if follow.tzinfo else datetime.now()
            item["follow_up_due"] = follow <= now
        except ValueError:
            pass
    item["resolution_seconds"] = None
    if item.get("resolved_at"):
        try:
            started = datetime.fromisoformat(str(item["created_at"]))
            ended = datetime.fromisoformat(str(item["resolved_at"]))
            item["resolution_seconds"] = max(0, int((ended - started).total_seconds()))
        except (ValueError, TypeError):
            pass
    item.setdefault("updates", [])
    item.setdefault("attachments", [])
    item.setdefault("linked_tasks", [])
    return item


def enrich_daily_issues(rows: list[sqlite3.Row] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    items = [daily_issue_dict(row) for row in rows]
    if not items:
        return []
    ids = [item["id"] for item in items]
    project_ids = list({item.get("project_id") for item in items if item.get("project_id")})
    placeholders = ",".join("?" for _ in ids)
    with db() as conn:
        updates = conn.execute(
            f"SELECT * FROM daily_issue_updates WHERE issue_id IN ({placeholders}) ORDER BY created_at DESC", ids
        ).fetchall()
        attachments = conn.execute(
            f"SELECT id,issue_id,kind,name,mime_type,size,url,created_at FROM daily_issue_attachments "
            f"WHERE issue_id IN ({placeholders}) ORDER BY created_at DESC", ids
        ).fetchall()
        links = conn.execute(
            f"SELECT l.issue_id,l.task_id,l.created_at,t.title,t.status,t.priority FROM daily_issue_task_links l "
            f"JOIN tasks t ON t.id=l.task_id WHERE t.deleted_at IS NULL AND l.issue_id IN ({placeholders}) ORDER BY l.created_at DESC", ids
        ).fetchall()
        project_rows = conn.execute(
            f"SELECT * FROM projects WHERE deleted_at IS NULL AND id IN ({','.join('?' for _ in project_ids)})", project_ids
        ).fetchall() if project_ids else []
    by_id = {item["id"]: item for item in items}
    projects = {row["id"]: dict(row) for row in project_rows}
    for row in updates:
        by_id[row["issue_id"]]["updates"].append(dict(row))
    for row in attachments:
        by_id[row["issue_id"]]["attachments"].append(dict(row))
    for row in links:
        by_id[row["issue_id"]]["linked_tasks"].append(dict(row))
    for item in items:
        item["project"] = projects.get(item.get("project_id"))
    return items


def enriched_daily_issue_by_id(issue_id: str) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT * FROM daily_issues WHERE id=? AND deleted_at IS NULL", (issue_id,)).fetchone()
    if not row:
        raise APIError(404, "问题记录不存在")
    return enrich_daily_issues([row])[0]


def daily_issues_data(summary_date: str) -> list[dict[str, Any]]:
    """Return issues relevant to one day's summary, while keeping open issues accessible."""
    summary_date = validate_summary_date(summary_date)
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM daily_issues WHERE deleted_at IS NULL AND (status NOT IN ('resolved','archived') OR summary_date=?) "
            "ORDER BY summary_date DESC,created_at DESC", (summary_date,),
        ).fetchall()
    return enrich_daily_issues(list(rows))


def all_daily_issues(status: str = "all") -> list[dict[str, Any]]:
    if status != "all" and status not in VALID_ISSUE_STATUS:
        raise APIError(400, "问题状态筛选无效")
    where, params = ("WHERE deleted_at IS NULL", ()) if status == "all" else ("WHERE deleted_at IS NULL AND status=?", (status,))
    with db() as conn:
        rows = conn.execute(
            f"SELECT * FROM daily_issues {where} "
            "ORDER BY CASE severity WHEN 'blocking' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,"
            "CASE status WHEN 'open' THEN 0 WHEN 'investigating' THEN 1 WHEN 'waiting' THEN 2 ELSE 3 END,"
            "summary_date DESC,created_at DESC", params,
        ).fetchall()
    return enrich_daily_issues(list(rows))


def create_daily_issue(payload: dict[str, Any]) -> dict[str, Any]:
    summary_date = validate_summary_date(payload.get("date"))
    content = str(payload.get("content", "")).strip()[:5000]
    if not content:
        raise APIError(400, "请输入尚未解决的问题")
    severity = str(payload.get("severity", "medium"))
    if severity not in VALID_ISSUE_SEVERITY:
        raise APIError(400, "问题等级无效")
    tags = normalize_issue_tags(payload.get("tags", []))
    follow_up = normalize_issue_follow_up(payload.get("follow_up_at"))
    project_id = normalize_project_id(payload.get("project_id"))
    issue_id, stamp = str(uuid.uuid4()), now_iso()
    with db() as conn:
        conn.execute(
            "INSERT INTO daily_issues(id,summary_date,content,status,severity,tags,follow_up_at,solution,"
            "ai_analysis,project_id,converted_task_id,resolved_at,created_at,updated_at) "
            "VALUES(?,?,?,'open',?,?,?,'','',?,NULL,NULL,?,?)",
            (issue_id, summary_date, content, severity, tags, follow_up, project_id, stamp, stamp),
        )
    return enriched_daily_issue_by_id(issue_id)


def update_daily_issue(issue_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    with db() as conn:
        current = conn.execute("SELECT * FROM daily_issues WHERE id=? AND deleted_at IS NULL", (issue_id,)).fetchone()
        if not current:
            raise APIError(404, "问题记录不存在")
        changes: dict[str, Any] = {}
        if "content" in payload:
            content = str(payload["content"]).strip()[:5000]
            if not content:
                raise APIError(400, "问题内容不能为空")
            changes["content"] = content
        if "severity" in payload:
            severity = str(payload["severity"])
            if severity not in VALID_ISSUE_SEVERITY:
                raise APIError(400, "问题等级无效")
            changes["severity"] = severity
        if "project_id" in payload:
            changes["project_id"] = normalize_project_id(payload["project_id"])
        if "status" in payload:
            status = str(payload["status"])
            if status not in VALID_ISSUE_STATUS or status == "converted":
                raise APIError(400, "问题状态无效")
            changes["status"] = status
            if status == "resolved" and current["status"] != "resolved":
                changes["resolved_at"] = now_iso()
            elif status != "resolved":
                changes["resolved_at"] = None
        if "tags" in payload:
            changes["tags"] = normalize_issue_tags(payload["tags"])
        if "follow_up_at" in payload:
            changes["follow_up_at"] = normalize_issue_follow_up(payload["follow_up_at"])
        if "solution" in payload:
            changes["solution"] = str(payload["solution"]).strip()[:10_000]
        if not changes:
            return enriched_daily_issue_by_id(issue_id)
        changes["updated_at"] = now_iso()
        conn.execute(
            "UPDATE daily_issues SET " + ",".join(f"{key}=?" for key in changes) + " WHERE id=?",
            (*changes.values(), issue_id),
        )
    return enriched_daily_issue_by_id(issue_id)


def delete_daily_issue(issue_id: str) -> dict[str, Any]:
    stamp = now_iso()
    with db() as conn:
        cur = conn.execute(
            "UPDATE daily_issues SET deleted_at=?,updated_at=? WHERE id=? AND deleted_at IS NULL",
            (stamp, stamp, issue_id),
        )
    if not cur.rowcount:
        raise APIError(404, "问题记录不存在")
    return {"ok": True}


def add_daily_issue_update(issue_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    content = str(payload.get("content", "")).strip()[:5000]
    if not content:
        raise APIError(400, "请输入处理进展")
    stamp, update_id = now_iso(), str(uuid.uuid4())
    with db() as conn:
        if not conn.execute("SELECT 1 FROM daily_issues WHERE id=? AND deleted_at IS NULL", (issue_id,)).fetchone():
            raise APIError(404, "问题记录不存在")
        conn.execute("INSERT INTO daily_issue_updates(id,issue_id,content,created_at) VALUES(?,?,?,?)",
                     (update_id, issue_id, content, stamp))
        conn.execute("UPDATE daily_issues SET updated_at=? WHERE id=?", (stamp, issue_id))
    return enriched_daily_issue_by_id(issue_id)


def delete_daily_issue_update(update_id: str) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT issue_id FROM daily_issue_updates WHERE id=?", (update_id,)).fetchone()
        if not row:
            raise APIError(404, "进展记录不存在")
        conn.execute("DELETE FROM daily_issue_updates WHERE id=?", (update_id,))
        issue_id = row["issue_id"]
    return enriched_daily_issue_by_id(issue_id)


def create_daily_issue_attachment(issue_id: str, payload: dict[str, Any]) -> dict[str, Any]:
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
        if not conn.execute("SELECT 1 FROM daily_issues WHERE id=? AND deleted_at IS NULL", (issue_id,)).fetchone():
            raise APIError(404, "问题记录不存在")
        conn.execute(
            "INSERT INTO daily_issue_attachments(id,issue_id,kind,name,mime_type,size,content_base64,url,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (attachment_id, issue_id, kind, name, mime_type, size, content_base64, url, stamp),
        )
    return enriched_daily_issue_by_id(issue_id)


def daily_issue_attachment_content(attachment_id: str) -> tuple[bytes, str]:
    with db() as conn:
        row = conn.execute(
            "SELECT kind,mime_type,content_base64 FROM daily_issue_attachments WHERE id=?", (attachment_id,)
        ).fetchone()
    if not row:
        raise APIError(404, "附件不存在")
    if row["kind"] != "file":
        raise APIError(400, "链接附件没有本地文件内容")
    try:
        return base64.b64decode(row["content_base64"], validate=True), row["mime_type"] or "application/octet-stream"
    except ValueError as exc:
        raise APIError(500, "附件内容已损坏") from exc


def delete_daily_issue_attachment(attachment_id: str) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT issue_id FROM daily_issue_attachments WHERE id=?", (attachment_id,)).fetchone()
        if not row:
            raise APIError(404, "附件不存在")
        conn.execute("DELETE FROM daily_issue_attachments WHERE id=?", (attachment_id,))
        issue_id = row["issue_id"]
    return enriched_daily_issue_by_id(issue_id)


def link_daily_issue_task(issue_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    task_id = str(payload.get("task_id", "")).strip()
    if not task_id:
        raise APIError(400, "请选择关联任务")
    with db() as conn:
        if not conn.execute("SELECT 1 FROM daily_issues WHERE id=? AND deleted_at IS NULL", (issue_id,)).fetchone():
            raise APIError(404, "问题记录不存在")
        if not conn.execute("SELECT 1 FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)).fetchone():
            raise APIError(404, "关联任务不存在")
        conn.execute("INSERT OR IGNORE INTO daily_issue_task_links(issue_id,task_id,created_at) VALUES(?,?,?)",
                     (issue_id, task_id, now_iso()))
    return enriched_daily_issue_by_id(issue_id)


def unlink_daily_issue_task(issue_id: str, task_id: str) -> dict[str, Any]:
    with db() as conn:
        conn.execute("DELETE FROM daily_issue_task_links WHERE issue_id=? AND task_id=?", (issue_id, task_id))
    return enriched_daily_issue_by_id(issue_id)


def analyze_daily_issue(issue_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    issue = enriched_daily_issue_by_id(issue_id)
    raw = deepseek_chat([
        {"role": "system", "content": (
            "你是问题分析助手，只提供分析，不创建任务。返回严格 JSON，不要 markdown，结构为："
            "{summary:string,possible_causes:string[],suggestions:string[],missing_info:string[]}。"
            "基于已有事实分析根因和可选处理方向，明确不确定性，不虚构。"
        )},
        {"role": "user", "content": json.dumps({
            "problem": issue["content"], "severity": issue["severity"], "tags": issue["tags"],
            "progress": [entry["content"] for entry in issue["updates"]],
            "solution_so_far": issue["solution"],
            "linked_tasks": [task["title"] for task in issue["linked_tasks"]],
        }, ensure_ascii=False)},
    ], payload.get("config"), temperature=0.25).strip()
    cleaned = raw
    if cleaned.startswith("```"):
        try:
            cleaned = cleaned.split("\n", 1)[1].rsplit("```", 1)[0]
        except IndexError:
            cleaned = raw
    try:
        analysis = json.loads(cleaned)
        if not isinstance(analysis, dict):
            raise ValueError("invalid analysis")
    except (json.JSONDecodeError, ValueError):
        analysis = {"summary": raw, "possible_causes": [], "suggestions": [], "missing_info": []}
    def analysis_list(name: str) -> list[str]:
        value = analysis.get(name, [])
        if not isinstance(value, list):
            return []
        return [str(x).strip()[:500] for x in value if str(x).strip()][:10]
    normalized = {
        "summary": str(analysis.get("summary", "")).strip()[:5000],
        "possible_causes": analysis_list("possible_causes"),
        "suggestions": analysis_list("suggestions"),
        "missing_info": analysis_list("missing_info"),
    }
    with db() as conn:
        conn.execute("UPDATE daily_issues SET ai_analysis=?,updated_at=? WHERE id=?",
                     (json.dumps(normalized, ensure_ascii=False), now_iso(), issue_id))
    return enriched_daily_issue_by_id(issue_id)


def convert_daily_issue_to_task(issue_id: str) -> dict[str, Any]:
    """Create a task only after an explicit conversion request from the user."""
    with LOCK:
        with db() as conn:
            issue = conn.execute("SELECT * FROM daily_issues WHERE id=? AND deleted_at IS NULL", (issue_id,)).fetchone()
            if not issue:
                raise APIError(404, "问题记录不存在")
            existing_id = issue["converted_task_id"]
            existing = conn.execute("SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL", (existing_id,)).fetchone() if existing_id else None
        if existing:
            return {"issue": enriched_daily_issue_by_id(issue_id), "task": enrich_tasks([existing])[0], "created": False}
        content = str(issue["content"]).strip()
        first_line = next((line.strip() for line in content.splitlines() if line.strip()), content)
        try:
            issue_tags = json.loads(issue["tags"] or "[]")
        except json.JSONDecodeError:
            issue_tags = []
        priority = {"blocking": "urgent", "high": "high", "medium": "medium", "low": "low"}.get(issue["severity"], "medium")
        task = create_task_record({
            "title": first_line[:200],
            "description": f"来源：{issue['summary_date']} 的问题记录\n\n{content}",
            "status": "todo", "priority": priority,
            "project_id": issue["project_id"],
            "tags": list(dict.fromkeys([*issue_tags, "待解决问题"])),
        })
        stamp = now_iso()
        with db() as conn:
            conn.execute(
                "UPDATE daily_issues SET status='converted',converted_task_id=?,updated_at=? WHERE id=?",
                (task["id"], stamp, issue_id),
            )
            conn.execute("INSERT OR IGNORE INTO daily_issue_task_links(issue_id,task_id,created_at) VALUES(?,?,?)",
                         (issue_id, task["id"], stamp))
    return {"issue": enriched_daily_issue_by_id(issue_id), "task": task, "created": True}


def batch_daily_issues(payload: dict[str, Any]) -> dict[str, Any]:
    ids = list(dict.fromkeys(str(value) for value in payload.get("ids", []) if str(value)))[:500]
    if not ids:
        raise APIError(400, "请先选择问题记录")
    action = str(payload.get("action", "update"))
    if action == "delete":
        placeholders = ",".join("?" for _ in ids)
        with db() as conn:
            stamp = now_iso()
            cur = conn.execute(
                f"UPDATE daily_issues SET deleted_at=?,updated_at=? WHERE id IN ({placeholders}) AND deleted_at IS NULL",
                (stamp, stamp, *ids),
            )
        return {"deleted": cur.rowcount, "updated": 0, "converted": 0, "tasks": []}
    if action == "convert":
        tasks = []
        for issue_id in ids:
            result = convert_daily_issue_to_task(issue_id)
            if result["created"]:
                tasks.append(result["task"])
        return {"deleted": 0, "updated": 0, "converted": len(tasks), "tasks": tasks}
    if action != "update":
        raise APIError(400, "批量操作无效")
    changes = payload.get("changes") if isinstance(payload.get("changes"), dict) else {}
    updated = 0
    for issue_id in ids:
        patch: dict[str, Any] = {}
        for key in ("status", "severity", "follow_up_at"):
            if key in changes and changes[key] not in (None, ""):
                patch[key] = changes[key]
        if changes.get("add_tag"):
            issue = enriched_daily_issue_by_id(issue_id)
            patch["tags"] = [*issue["tags"], str(changes["add_tag"])]
        if patch:
            update_daily_issue(issue_id, patch)
            updated += 1
    return {"deleted": 0, "updated": updated, "converted": 0, "tasks": []}


def structured_daily_summary(value: Any) -> dict[str, Any]:
    """Normalize stored AI output while remaining compatible with older plain-text summaries."""
    raw = str(value or "").strip()
    if not raw:
        return {"outline": [], "details": ""}
    cleaned = raw
    if cleaned.startswith("```"):
        try:
            cleaned = cleaned.split("\n", 1)[1].rsplit("```", 1)[0]
        except IndexError:
            cleaned = raw
    try:
        parsed = json.loads(cleaned)
    except (json.JSONDecodeError, TypeError):
        # Fast models sometimes wrap an otherwise valid JSON object in a short explanation.
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(cleaned[start:end + 1])
            except (json.JSONDecodeError, TypeError):
                parsed = None
        else:
            parsed = None
    if parsed is None:
        # Older releases stored three-section prose. Keep only the factual today section.
        today_text = re.sub(r"^今日成果\s*[：:]\s*", "", raw).strip()
        cut_positions = [position for marker in ("\n做得好的", "\n明日建议", "\n明天")
                         if (position := today_text.find(marker)) >= 0]
        if cut_positions:
            today_text = today_text[:min(cut_positions)].strip()
        outline = [part.strip() for part in re.split(r"[。；\n]+", today_text) if part.strip()][:5]
        return {"outline": outline, "details": today_text}
    if not isinstance(parsed, dict):
        return {"outline": [], "details": raw}
    outline_source = parsed.get("outline", [])
    outline = []
    if isinstance(outline_source, list):
        for item in outline_source:
            if isinstance(item, dict):
                item = next((item.get(key) for key in ("title", "point", "summary", "content")
                             if item.get(key)), "")
            text = str(item).strip()
            if text:
                outline.append(text[:240])
        outline = outline[:8]
    detail_source = parsed.get("details", "")
    if isinstance(detail_source, list):
        paragraphs = []
        for item in detail_source:
            if isinstance(item, dict):
                heading = str(item.get("heading") or item.get("title") or "").strip()
                content = str(item.get("content") or item.get("text") or item.get("detail") or "").strip()
                text = f"【{heading}】\n{content}" if heading and content else heading or content
            else:
                text = str(item).strip()
            if text:
                paragraphs.append(text)
        details = "\n\n".join(paragraphs)
    elif isinstance(detail_source, dict):
        details = "\n\n".join(
            f"【{str(key).strip()}】\n{str(content).strip()}"
            for key, content in detail_source.items() if str(content).strip()
        )
    else:
        details = str(detail_source).strip()
    details = details[:20_000]
    return {"outline": outline, "details": details}


def daily_summary_data(summary_date: str) -> dict[str, Any]:
    """Return completed tasks/subtasks and the saved reflection for one local calendar day."""
    summary_date = validate_summary_date(summary_date)
    with db() as conn:
        tasks = conn.execute(
            "SELECT * FROM tasks WHERE deleted_at IS NULL AND status='done' AND substr(completed_at,1,10)=? "
            "ORDER BY completed_at DESC",
            (summary_date,),
        ).fetchall()
        subtasks = conn.execute(
            "SELECT s.*,t.title AS parent_task_title,t.priority AS parent_priority,"
            "t.tags AS parent_tags,t.project_id,p.name AS project_name,p.color AS project_color "
            "FROM subtasks s JOIN tasks t ON t.id=s.task_id "
            "LEFT JOIN projects p ON p.id=t.project_id AND p.deleted_at IS NULL "
            "WHERE t.deleted_at IS NULL AND s.is_completed=1 AND substr(s.completed_at,1,10)=? "
            "ORDER BY s.completed_at DESC",
            (summary_date,),
        ).fetchall()
        saved = conn.execute(
            "SELECT * FROM daily_summaries WHERE summary_date=?", (summary_date,)
        ).fetchone()
    items = enrich_tasks(list(tasks))
    parent_tasks = {item["id"]: item for item in items}
    missing_parent_ids = list({row["task_id"] for row in subtasks} - set(parent_tasks))
    if missing_parent_ids:
        placeholders = ",".join("?" for _ in missing_parent_ids)
        with db() as conn:
            parent_rows = conn.execute(
                f"SELECT * FROM tasks WHERE deleted_at IS NULL AND id IN ({placeholders})",
                missing_parent_ids,
            ).fetchall()
        parent_tasks.update({item["id"]: item for item in enrich_tasks(list(parent_rows))})
    subtask_items = []
    for row in subtasks:
        item = dict(row)
        item["is_completed"] = bool(item["is_completed"])
        try:
            item["parent_tags"] = json.loads(item.get("parent_tags") or "[]")
        except json.JSONDecodeError:
            item["parent_tags"] = []
        item["project"] = ({"id": item.get("project_id"), "name": item.get("project_name"),
                            "color": item.get("project_color")}
                           if item.get("project_id") and item.get("project_name") else None)
        parent = parent_tasks.get(item["task_id"])
        parent_child = next((child for child in parent.get("subtasks", []) if child["id"] == item["id"]), None) if parent else None
        item["actual_seconds"] = int(parent_child.get("actual_seconds") or 0) if parent_child else 0
        item["active_timer"] = parent_child.get("active_timer") if parent_child else None
        item["parent_context"] = ({
            "description": parent.get("description") or "",
            "solution_or_process": parent.get("solution") or "",
            "notes": parent.get("notes") or "",
            "ai_notes": parent.get("ai_notes") or "",
            "estimated_minutes": parent.get("estimated_minutes"),
            "actual_minutes": round(int(parent.get("actual_seconds") or 0) / 60, 1),
            "attachments": [attachment.get("name") for attachment in parent.get("attachments", [])],
        } if parent else {})
        subtask_items.append(item)
    estimated = sum(int(item.get("estimated_minutes") or 0) for item in items)
    priorities = {name: sum(1 for item in items if item["priority"] == name)
                  for name in ("urgent", "high", "medium", "low")}
    high_priority_subtasks = sum(
        1 for item in subtask_items if item.get("parent_priority") in {"urgent", "high"}
    )
    ai_summary = saved["ai_summary"] if saved else ""
    structured = structured_daily_summary(ai_summary)
    return {
        "date": summary_date,
        "tasks": items,
        "subtasks": subtask_items,
        "stats": {
            "completed_count": len(items),
            "completed_task_count": len(items),
            "completed_subtask_count": len(subtask_items),
            "completed_item_count": len(items) + len(subtask_items),
            "estimated_minutes": estimated,
            "high_priority_count": priorities["urgent"] + priorities["high"] + high_priority_subtasks,
            "priorities": priorities,
        },
        "manual_notes": saved["manual_notes"] if saved else "",
        "issues": daily_issues_data(summary_date),
        "ai_summary": ai_summary,
        "ai_outline": structured["outline"],
        "ai_details": structured["details"],
        "updated_at": saved["updated_at"] if saved else None,
        "confirmed_at": saved["confirmed_at"] if saved else None,
        "has_unconfirmed_changes": bool(saved and saved["confirmed_at"] and (
            saved["manual_notes"] != saved["confirmed_manual_notes"] or
            saved["ai_summary"] != saved["confirmed_ai_summary"]
        )),
    }


def confirmed_daily_summaries(month: str) -> list[dict[str, Any]]:
    """Return calendar records explicitly confirmed for one YYYY-MM month."""
    try:
        parsed = datetime.strptime(str(month), "%Y-%m")
    except ValueError as exc:
        raise APIError(400, "月份格式必须为 YYYY-MM") from exc
    normalized = parsed.strftime("%Y-%m")
    if normalized != str(month):
        raise APIError(400, "月份格式必须为 YYYY-MM")
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM daily_summaries WHERE substr(summary_date,1,7)=? "
            "AND confirmed_at IS NOT NULL ORDER BY summary_date",
            (normalized,),
        ).fetchall()
    records = []
    for row in rows:
        structured = structured_daily_summary(row["confirmed_ai_summary"])
        records.append({
            "date": row["summary_date"],
            "manual_notes": row["confirmed_manual_notes"],
            "ai_outline": structured["outline"],
            "ai_details": structured["details"],
            "updated_at": row["updated_at"],
            "confirmed_at": row["confirmed_at"],
        })
    return records


def save_daily_summary(data: dict[str, Any]) -> dict[str, Any]:
    summary_date = validate_summary_date(data.get("date"))
    current = daily_summary_data(summary_date)
    notes = str(data.get("manual_notes", current["manual_notes"]))[:10_000].strip()
    ai_summary = current["ai_summary"]
    if data.get("generate_ai"):
        today_issues = [issue["content"] for issue in current["issues"]
                        if issue["summary_date"] == summary_date and issue["status"] in {"open", "investigating", "waiting"}]
        if not current["tasks"] and not current["subtasks"] and not notes and not today_issues:
            raise APIError(400, "当天还没有已完成任务或子任务、补充记录或问题记录，暂时无法生成总结")
        completed_task_ids = {task["id"] for task in current["tasks"]}
        source_task_ids = list(completed_task_ids | {subtask["task_id"] for subtask in current["subtasks"]})
        activities_by_task: dict[str, list[str]] = {task_id: [] for task_id in source_task_ids}
        if source_task_ids:
            placeholders = ",".join("?" for _ in source_task_ids)
            with db() as conn:
                activity_rows = conn.execute(
                    f"SELECT task_id,content FROM task_activities WHERE task_id IN ({placeholders}) "
                    "AND substr(created_at,1,10)=? ORDER BY created_at",
                    (*source_task_ids, summary_date),
                ).fetchall()
            for activity in activity_rows:
                if len(activities_by_task[activity["task_id"]]) < 20:
                    activities_by_task[activity["task_id"]].append(activity["content"])
        task_snapshot = [{
            "task_id": task["id"],
            "title": task["title"],
            "description": task.get("description") or "",
            "solution_or_process": task.get("solution") or "",
            "notes": task.get("notes") or "",
            "ai_notes": task.get("ai_notes") or "",
            "priority": task["priority"],
            "tags": task["tags"],
            "project": task.get("project", {}).get("name") if task.get("project") else None,
            "estimated_minutes": task.get("estimated_minutes"),
            "actual_minutes": round(int(task.get("actual_seconds") or 0) / 60, 1),
            "completed_at": task.get("completed_at"),
            "today_activity": activities_by_task.get(task["id"], []),
            "subtasks_completed_today": [{
                "title": child.get("title"),
                "description": child.get("description") or "",
                "actual_minutes": round(int(child.get("actual_seconds") or 0) / 60, 1),
                "completed_at": child.get("completed_at"),
            } for child in task.get("subtasks", [])
                if child.get("is_completed") and str(child.get("completed_at") or "")[:10] == summary_date],
            "attachments": [attachment.get("name") for attachment in task.get("attachments", [])],
        } for task in current["tasks"]]
        subtask_snapshot = [{
            "subtask_id": subtask["id"],
            "parent_task_id": subtask["task_id"],
            "title": subtask["title"],
            "description": subtask.get("description") or "",
            "actual_minutes": round(int(subtask.get("actual_seconds") or 0) / 60, 1),
            "parent_task": subtask["parent_task_title"],
            "parent_priority": subtask["parent_priority"],
            "parent_tags": subtask["parent_tags"],
            "project": subtask["project"]["name"] if subtask.get("project") else None,
            "completed_at": subtask["completed_at"],
            "parent_description": subtask.get("parent_context", {}).get("description", ""),
            "parent_solution_or_process": subtask.get("parent_context", {}).get("solution_or_process", ""),
            "parent_notes": subtask.get("parent_context", {}).get("notes", ""),
            "parent_ai_notes": subtask.get("parent_context", {}).get("ai_notes", ""),
            "parent_actual_minutes": subtask.get("parent_context", {}).get("actual_minutes", 0),
            "parent_attachments": subtask.get("parent_context", {}).get("attachments", []),
            "today_activity": activities_by_task.get(subtask["task_id"], []),
        } for subtask in current["subtasks"] if subtask["task_id"] not in completed_task_ids]
        source_item_count = len(task_snapshot) + len(subtask_snapshot)
        ai_summary = deepseek_chat([
            {
                "role": "system",
                "content": (
                    "你是工作记录编辑，不是评价者。只依据输入整理指定日期当天真实发生和完成的内容。"
                    "completed_tasks 是当天完成的主任务；completed_subtasks 只包含主任务尚未完成、"
                    "但当天已完成的独立阶段成果，两者已经去重，严禁重复计算或重复表述。"
                    "先提取事实，再按项目或工作主题合并同类项。优先使用 solution_or_process、"
                    "parent_solution_or_process 和 today_notes 说明实际采取的步骤、处理方式与结果；"
                    "description 用于理解任务目标；子任务自己的 description 是该步骤的具体详情，必须结合标题读取；"
                    "notes、today_activity、子任务和附件只补充有信息量的事实。"
                    "时间、优先级、标签仅在有助于理解时写入，不要逐字段报数。"
                    "outline 每条必须是具体的‘动作/对象/结果’，避免‘推进相关工作’‘完成既定任务’等套话；"
                    "details 按主题分段，每段以【主题名称】开头，紧接具体成果、关键处理过程和可验证结果。"
                    "不要照抄大纲，不写开场白或结尾套话，不评价做得好坏，不写改进建议和明日计划，"
                    "不把未解决问题转成任务，也不得补充输入中不存在的结论、数据或因果关系。"
                    "若有 unresolved_issues，只在最后增加【尚未解决的问题】一段客观列出。"
                    "返回严格 JSON 且不要 Markdown，格式仅为 {outline:string[],details:string}。"
                    "大纲通常 2-6 条；详细内容随事实量自适应：1-2 项约 100-250 字，3-5 项约 250-500 字，"
                    "6 项以上约 400-800 字。信息少就短写，绝不为了凑字数泛化扩写。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps({
                    "date": summary_date,
                    "source_item_count": source_item_count,
                    "completed_tasks": task_snapshot,
                    "completed_subtasks": subtask_snapshot,
                    "today_notes": notes,
                    "unresolved_issues": today_issues,
                }, ensure_ascii=False),
            },
        ], data.get("config"), temperature=0.35).strip()
        structured = structured_daily_summary(ai_summary)
        if not structured["outline"]:
            completed_titles = ([task["title"] for task in current["tasks"]] +
                                [subtask["title"] for subtask in current["subtasks"]])
            structured["outline"] = completed_titles[:7]
        if not structured["details"]:
            structured["details"] = "；".join(
                [task["title"] for task in current["tasks"]] +
                [f"{subtask['parent_task_title']}：{subtask['title']}" for subtask in current["subtasks"]]
            )
        ai_summary = json.dumps(structured, ensure_ascii=False)
    stamp = now_iso()
    confirm = bool(data.get("confirm"))
    with db() as conn:
        if confirm:
            conn.execute(
                "INSERT INTO daily_summaries(summary_date,manual_notes,tomorrow_plan,ai_summary,updated_at,"
                "confirmed_manual_notes,confirmed_ai_summary,confirmed_at) VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(summary_date) DO UPDATE SET manual_notes=excluded.manual_notes,"
                "tomorrow_plan=excluded.tomorrow_plan,ai_summary=excluded.ai_summary,updated_at=excluded.updated_at,"
                "confirmed_manual_notes=excluded.confirmed_manual_notes,"
                "confirmed_ai_summary=excluded.confirmed_ai_summary,confirmed_at=excluded.confirmed_at",
                (summary_date, notes, "", ai_summary, stamp, notes, ai_summary, stamp),
            )
        else:
            conn.execute(
                "INSERT INTO daily_summaries(summary_date,manual_notes,tomorrow_plan,ai_summary,updated_at) "
                "VALUES(?,?,?,?,?) ON CONFLICT(summary_date) DO UPDATE SET "
                "manual_notes=excluded.manual_notes,tomorrow_plan=excluded.tomorrow_plan,"
                "ai_summary=excluded.ai_summary,updated_at=excluded.updated_at",
                (summary_date, notes, "", ai_summary, stamp),
            )
    return daily_summary_data(summary_date)


def period_bounds(period_type: str, period_key: str) -> tuple[str, str, str]:
    period_type = str(period_type or "").strip()
    period_key = str(period_key or "").strip()
    if period_type == "week":
        match = re.fullmatch(r"(\d{4})-W(\d{2})", period_key)
        if not match:
            raise APIError(400, "周格式必须为 YYYY-Www")
        try:
            start = datetime.fromisocalendar(int(match.group(1)), int(match.group(2)), 1)
        except ValueError as exc:
            raise APIError(400, "所选自然周无效") from exc
        end = start + timedelta(days=6)
        label = f"{start.strftime('%Y年%m月%d日')}—{end.strftime('%m月%d日')}"
    elif period_type == "month":
        try:
            start = datetime.strptime(period_key, "%Y-%m")
        except ValueError as exc:
            raise APIError(400, "月份格式必须为 YYYY-MM") from exc
        if start.strftime("%Y-%m") != period_key:
            raise APIError(400, "所选月份无效")
        next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        end = next_month - timedelta(days=1)
        label = start.strftime("%Y年%m月")
    else:
        raise APIError(400, "报告类型必须为 week 或 month")
    return start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d"), label


def period_report_data(period_type: str, period_key: str) -> dict[str, Any]:
    start_date, end_date, label = period_bounds(period_type, period_key)
    with db() as conn:
        task_rows = conn.execute(
            "SELECT * FROM tasks WHERE deleted_at IS NULL AND status='done' "
            "AND substr(completed_at,1,10) BETWEEN ? AND ? ORDER BY completed_at DESC LIMIT 300",
            (start_date, end_date),
        ).fetchall()
        subtask_rows = conn.execute(
            "SELECT s.*,t.title AS parent_task_title,t.description AS parent_description,t.solution AS parent_solution,"
            "t.priority AS parent_priority,t.tags AS parent_tags,t.project_id,p.name AS project_name "
            "FROM subtasks s JOIN tasks t ON t.id=s.task_id "
            "LEFT JOIN projects p ON p.id=t.project_id AND p.deleted_at IS NULL "
            "WHERE t.deleted_at IS NULL AND s.is_completed=1 AND substr(s.completed_at,1,10) BETWEEN ? AND ? "
            "ORDER BY s.completed_at DESC LIMIT 600",
            (start_date, end_date),
        ).fetchall()
        summary_rows = conn.execute(
            "SELECT * FROM daily_summaries WHERE confirmed_at IS NOT NULL AND summary_date BETWEEN ? AND ? "
            "ORDER BY summary_date LIMIT 62", (start_date, end_date),
        ).fetchall()
        issue_rows = conn.execute(
            "SELECT * FROM daily_issues WHERE deleted_at IS NULL AND (summary_date BETWEEN ? AND ? "
            "OR substr(resolved_at,1,10) BETWEEN ? AND ?) ORDER BY summary_date,created_at LIMIT 300",
            (start_date, end_date, start_date, end_date),
        ).fetchall()
        time_rows = conn.execute(
            "SELECT e.task_id,t.title,t.status,SUM(e.duration_seconds) AS seconds "
            "FROM time_entries e JOIN tasks t ON t.id=e.task_id "
            "WHERE t.deleted_at IS NULL AND e.ended_at IS NOT NULL AND substr(e.ended_at,1,10) BETWEEN ? AND ? "
            "GROUP BY e.task_id,t.title,t.status ORDER BY seconds DESC LIMIT 300",
            (start_date, end_date),
        ).fetchall()
        saved = conn.execute(
            "SELECT * FROM period_reports WHERE period_type=? AND period_key=?", (period_type, period_key)
        ).fetchone()

    tasks = enrich_tasks(list(task_rows))
    time_by_task = {row["task_id"]: int(row["seconds"] or 0) for row in time_rows}
    for task in tasks:
        task["period_actual_seconds"] = time_by_task.get(task["id"], 0)
    subtasks = []
    for row in subtask_rows:
        item = dict(row)
        item["is_completed"] = bool(item["is_completed"])
        try:
            item["parent_tags"] = json.loads(item.get("parent_tags") or "[]")
        except json.JSONDecodeError:
            item["parent_tags"] = []
        subtasks.append(item)
    summaries = []
    for row in summary_rows:
        structured = structured_daily_summary(row["confirmed_ai_summary"])
        summaries.append({
            "date": row["summary_date"], "manual_notes": row["confirmed_manual_notes"],
            "outline": structured["outline"], "details": structured["details"],
        })
    issues = enrich_daily_issues(list(issue_rows))
    ai_report = saved["ai_report"] if saved else ""
    structured = structured_daily_summary(ai_report)
    total_seconds = sum(int(row["seconds"] or 0) for row in time_rows)
    resolved_issues = sum(1 for issue in issues if issue["status"] in {"resolved", "converted", "archived"})
    return {
        "type": period_type, "key": period_key, "label": label,
        "start_date": start_date, "end_date": end_date,
        "tasks": tasks, "subtasks": subtasks, "summaries": summaries, "issues": issues,
        "time_entries": [dict(row) for row in time_rows],
        "stats": {
            "completed_tasks": len(tasks), "completed_subtasks": len(subtasks),
            "completed_items": len(tasks) + len(subtasks), "total_seconds": total_seconds,
            "issue_count": len(issues), "resolved_issues": resolved_issues,
            "summary_count": len(summaries),
        },
        "ai_report": ai_report, "ai_outline": structured["outline"], "ai_details": structured["details"],
        "updated_at": saved["updated_at"] if saved else None,
    }


def save_period_report(data: dict[str, Any]) -> dict[str, Any]:
    period_type = str(data.get("type", "week"))
    period_key = str(data.get("key", ""))
    current = period_report_data(period_type, period_key)
    if not data.get("generate_ai"):
        return current
    if not any((current["tasks"], current["subtasks"], current["summaries"], current["issues"], current["time_entries"])):
        raise APIError(400, "所选周期还没有可用于生成报告的记录")
    task_snapshot = [{
        "title": task["title"], "description": task.get("description") or "",
        "solution_or_process": task.get("solution") or "", "notes": task.get("notes") or "",
        "ai_notes": task.get("ai_notes") or "", "priority": task["priority"], "tags": task["tags"],
        "project": task.get("project", {}).get("name") if task.get("project") else None,
        "estimated_minutes": task.get("estimated_minutes"),
        "period_actual_minutes": round(int(task.get("period_actual_seconds") or 0) / 60, 1),
        "completed_at": task.get("completed_at"),
        "subtasks": [{"title": child["title"], "completed": child["is_completed"]}
                     for child in task.get("subtasks", [])],
        "attachments": [attachment["name"] for attachment in task.get("attachments", [])],
    } for task in current["tasks"]]
    issue_snapshot = [{
        "content": issue["content"], "status": issue["status"], "severity": issue["severity"],
        "solution": issue.get("solution") or "", "progress": [entry["content"] for entry in issue.get("updates", [])],
        "project": issue.get("project", {}).get("name") if issue.get("project") else None,
        "created_date": issue["summary_date"], "resolved_at": issue.get("resolved_at"),
    } for issue in current["issues"]]
    raw = deepseek_chat([
        {"role": "system", "content": (
            "你是严谨、务实的工作周期报告助手。根据给定自然周或月份内的真实记录生成报告，"
            "必须综合任务详细描述、解决方案或解决过程、长笔记、子任务、附件、周期内计时、问题进展与解决方案，"
            "以及已确认的每日总结。只写该周期发生的事实，不虚构，不写空泛表扬。"
            "返回严格 JSON，不要 Markdown，结构为 {outline:string[],details:string}。"
            "outline 用 4-10 条概括主要成果、关键处理过程、投入与问题状态；"
            "details 用清晰分段详细说明完成成果、采用的解决方式、项目推进、时间投入和问题处理情况。"
            "周报建议 600-1200 字，月报建议 900-1800 字；信息不足时按实际内容缩短。"
        )},
        {"role": "user", "content": json.dumps({
            "period": {"type": period_type, "key": period_key, "label": current["label"],
                       "start_date": current["start_date"], "end_date": current["end_date"]},
            "stats": current["stats"], "completed_tasks": task_snapshot,
            "completed_subtasks": [{
                "title": item["title"], "parent_task": item["parent_task_title"],
                "parent_description": item.get("parent_description") or "",
                "parent_solution_or_process": item.get("parent_solution") or "",
                "project": item.get("project_name"), "completed_at": item.get("completed_at"),
            } for item in current["subtasks"]],
            "confirmed_daily_summaries": current["summaries"], "issues": issue_snapshot,
            "time_distribution": [{"task": row["title"], "status": row["status"],
                                   "minutes": round(int(row["seconds"] or 0) / 60, 1)}
                                  for row in current["time_entries"]],
        }, ensure_ascii=False)},
    ], data.get("config"), temperature=0.3).strip()
    structured = structured_daily_summary(raw)
    if not structured["outline"]:
        structured["outline"] = [task["title"] for task in current["tasks"][:10]]
    if not structured["details"]:
        structured["details"] = "；".join(structured["outline"])
    ai_report = json.dumps(structured, ensure_ascii=False)
    stamp = now_iso()
    with db() as conn:
        conn.execute(
            "INSERT INTO period_reports(period_type,period_key,start_date,end_date,ai_report,updated_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(period_type,period_key) DO UPDATE SET "
            "start_date=excluded.start_date,end_date=excluded.end_date,ai_report=excluded.ai_report,updated_at=excluded.updated_at",
            (period_type, period_key, current["start_date"], current["end_date"], ai_report, stamp),
        )
    return period_report_data(period_type, period_key)


def enriched_task_by_id(task_id: str) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)).fetchone()
    if not row:
        raise APIError(404, "任务不存在")
    return enrich_tasks([row])[0]


def create_subtask(task_id: str, data: dict[str, Any]) -> dict[str, Any]:
    title = str(data.get("title", "")).strip()
    if not title:
        raise APIError(400, "子任务标题不能为空")
    if len(title) > 300:
        raise APIError(400, "子任务标题不能超过 300 个字符")
    description = str(data.get("description", "")).strip()
    if len(description) > 20_000:
        raise APIError(400, "子任务详情不能超过 20000 个字符")
    stamp, subtask_id = now_iso(), str(uuid.uuid4())
    with db() as conn:
        if not conn.execute("SELECT 1 FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)).fetchone():
            raise APIError(404, "任务不存在")
        position = conn.execute(
            "SELECT COALESCE(MAX(position),-1)+1 FROM subtasks WHERE task_id=?", (task_id,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO subtasks(id,task_id,title,description,is_completed,position,created_at,updated_at,completed_at) "
            "VALUES(?,?,?,?,0,?,?,?,NULL)",
            (subtask_id, task_id, title, description, position, stamp, stamp),
        )
        add_task_activity(task_id, "subtask_added", f"添加了子任务“{title}”", {"subtask_id": subtask_id}, conn, stamp)
    return enriched_task_by_id(task_id)


def reorder_subtasks(task_id: str, data: dict[str, Any]) -> dict[str, Any]:
    ordered_ids = data.get("ids")
    if not isinstance(ordered_ids, list) or not all(isinstance(item, str) for item in ordered_ids):
        raise APIError(400, "ids 必须是子任务 ID 数组")
    ordered_ids = [item.strip() for item in ordered_ids]
    if any(not item for item in ordered_ids) or len(set(ordered_ids)) != len(ordered_ids):
        raise APIError(400, "子任务顺序中包含空值或重复 ID")

    stamp = now_iso()
    with db() as conn:
        if not conn.execute("SELECT 1 FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)).fetchone():
            raise APIError(404, "任务不存在")
        current_ids = [row["id"] for row in conn.execute(
            "SELECT id FROM subtasks WHERE task_id=? ORDER BY position,created_at,id", (task_id,)
        ).fetchall()]
        if len(ordered_ids) != len(current_ids) or set(ordered_ids) != set(current_ids):
            raise APIError(400, "必须提交该任务的全部子任务，且不能包含其他任务的子任务")
        if ordered_ids != current_ids:
            conn.executemany(
                "UPDATE subtasks SET position=?,updated_at=? WHERE id=? AND task_id=?",
                [(position, stamp, subtask_id, task_id) for position, subtask_id in enumerate(ordered_ids)],
            )
            add_task_activity(
                task_id,
                "subtask_reordered",
                "调整了子任务顺序",
                {"subtask_ids": ordered_ids},
                conn,
                stamp,
            )
    return enriched_task_by_id(task_id)


def update_subtask(subtask_id: str, data: dict[str, Any]) -> dict[str, Any]:
    allowed: dict[str, Any] = {}
    if "title" in data:
        title = str(data["title"]).strip()
        if not title:
            raise APIError(400, "子任务标题不能为空")
        allowed["title"] = title[:300]
    if "description" in data:
        description = str(data["description"]).strip()
        if len(description) > 20_000:
            raise APIError(400, "子任务详情不能超过 20000 个字符")
        allowed["description"] = description
    requested_completed = bool(data["is_completed"]) if "is_completed" in data else None
    if "position" in data:
        try:
            allowed["position"] = max(0, int(data["position"]))
        except (TypeError, ValueError) as exc:
            raise APIError(400, "position 必须是整数") from exc
    if not allowed and requested_completed is None:
        raise APIError(400, "没有可更新字段")
    with db() as conn:
        row = conn.execute(
            "SELECT task_id,title,description,is_completed,completed_at FROM subtasks WHERE id=?", (subtask_id,)
        ).fetchone()
        if not row:
            raise APIError(404, "子任务不存在")
        if requested_completed is not None:
            allowed["is_completed"] = int(requested_completed)
            allowed["completed_at"] = (
                (row["completed_at"] or now_iso()) if requested_completed else None
            )
        stamp = now_iso()
        allowed["updated_at"] = stamp
        assignments = ",".join(f"{key}=?" for key in allowed)
        conn.execute(f"UPDATE subtasks SET {assignments} WHERE id=?", (*allowed.values(), subtask_id))
        task_id = row["task_id"]
        timer_switch_message = ""
        if requested_completed and not bool(row["is_completed"]):
            active_entry = conn.execute(
                "SELECT id,started_at FROM time_entries WHERE subtask_id=? AND ended_at IS NULL",
                (subtask_id,),
            ).fetchone()
            if active_entry:
                duration = max(1, int((datetime.fromisoformat(stamp) -
                                       datetime.fromisoformat(active_entry["started_at"])).total_seconds()))
                conn.execute(
                    "UPDATE time_entries SET ended_at=?,duration_seconds=? WHERE id=?",
                    (stamp, duration, active_entry["id"]),
                )
                next_subtask = _first_incomplete_subtask(conn, task_id)
                conn.execute(
                    "INSERT INTO time_entries(id,task_id,subtask_id,started_at,ended_at,duration_seconds) "
                    "VALUES(?,?,?,?,NULL,0)",
                    (str(uuid.uuid4()), task_id, next_subtask["id"] if next_subtask else None, stamp),
                )
                timer_switch_message = (f"计时已切换到子任务“{next_subtask['title']}”"
                                        if next_subtask else "剩余子任务已完成，继续计入主任务")
        messages = []
        action = "subtask_updated"
        if "title" in allowed and allowed["title"] != row["title"]:
            messages.append(f"子任务“{row['title']}”改名为“{allowed['title']}”")
        if "description" in allowed and allowed["description"] != row["description"]:
            messages.append(f"更新了子任务“{allowed.get('title', row['title'])}”的详情")
        if requested_completed is not None and int(requested_completed) != int(row["is_completed"]):
            action = "subtask_completed" if requested_completed else "subtask_reopened"
            messages.append(f"{'完成' if requested_completed else '重新打开'}了子任务“{allowed.get('title', row['title'])}”")
        if timer_switch_message:
            messages.append(timer_switch_message)
        if messages:
            add_task_activity(task_id, action, "；".join(messages), {"subtask_id": subtask_id}, conn, stamp)
    return enriched_task_by_id(task_id)


def delete_subtask(subtask_id: str) -> dict[str, Any]:
    with db() as conn:
        row = conn.execute("SELECT task_id,title FROM subtasks WHERE id=?", (subtask_id,)).fetchone()
        if not row:
            raise APIError(404, "子任务不存在")
        conn.execute("DELETE FROM subtasks WHERE id=?", (subtask_id,))
        task_id = row["task_id"]
        add_task_activity(task_id, "subtask_deleted", f"删除了子任务“{row['title']}”", {"subtask_id": subtask_id}, conn)
    return enriched_task_by_id(task_id)


def active_timers_data() -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            "SELECT e.*,t.title AS task_title,s.title AS subtask_title "
            "FROM time_entries e JOIN tasks t ON t.id=e.task_id "
            "LEFT JOIN subtasks s ON s.id=e.subtask_id "
            "WHERE t.deleted_at IS NULL AND e.ended_at IS NULL ORDER BY e.started_at"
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


def _paused_timer_task_ids(conn: sqlite3.Connection) -> list[str]:
    row = conn.execute("SELECT value FROM settings WHERE key='paused_timer_task_ids'").fetchone()
    if not row:
        return []
    try:
        values = json.loads(row["value"])
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(str(value) for value in values if str(value).strip()))[:500]


def _save_paused_timer_task_ids(conn: sqlite3.Connection, task_ids: list[str]) -> None:
    value = json.dumps(list(dict.fromkeys(task_ids))[:500], ensure_ascii=False)
    conn.execute(
        "INSERT INTO settings(key,value) VALUES('paused_timer_task_ids',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (value,),
    )


def _first_incomplete_subtask(conn: sqlite3.Connection, task_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id,title FROM subtasks WHERE task_id=? AND is_completed=0 "
        "ORDER BY position,created_at,id LIMIT 1",
        (task_id,),
    ).fetchone()


def timer_state_data() -> dict[str, Any]:
    timers = active_timers_data()
    with db() as conn:
        paused_ids = _paused_timer_task_ids(conn)
        if paused_ids:
            placeholders = ",".join("?" for _ in paused_ids)
            rows = conn.execute(
                f"SELECT id,title,status FROM tasks WHERE deleted_at IS NULL AND id IN ({placeholders})", paused_ids
            ).fetchall()
            by_id = {row["id"]: dict(row) for row in rows}
            paused_tasks = [by_id[task_id] for task_id in paused_ids if task_id in by_id]
        else:
            paused_tasks = []
    return {
        "timers": timers,
        "timer": timers[0] if timers else None,
        "paused_task_ids": [task["id"] for task in paused_tasks],
        "paused_tasks": paused_tasks,
        "can_resume": bool(paused_tasks),
    }


def pause_all_timers() -> dict[str, Any]:
    stamp = now_iso()
    paused_now: list[str] = []
    with LOCK:
        with db() as conn:
            active_rows = conn.execute(
                "SELECT id,task_id,started_at FROM time_entries WHERE ended_at IS NULL ORDER BY started_at"
            ).fetchall()
            paused_ids = _paused_timer_task_ids(conn)
            for active in active_rows:
                duration = max(1, int((datetime.fromisoformat(stamp) -
                                       datetime.fromisoformat(active["started_at"])).total_seconds()))
                conn.execute(
                    "UPDATE time_entries SET ended_at=?,duration_seconds=? WHERE id=?",
                    (stamp, duration, active["id"]),
                )
                conn.execute(
                    "UPDATE tasks SET status='doing',completed_at=NULL,updated_at=? WHERE id=?",
                    (stamp, active["task_id"]),
                )
                add_task_activity(active["task_id"], "timer_stopped", f"总体暂停计时，本次记录 {duration // 60} 分 {duration % 60} 秒", {"duration_seconds": duration}, conn, stamp)
                paused_now.append(active["task_id"])
            if paused_now:
                _save_paused_timer_task_ids(conn, [*paused_ids, *paused_now])
    return {**timer_state_data(), "paused_count": len(paused_now)}


def resume_all_timers() -> dict[str, Any]:
    stamp = now_iso()
    resumed = 0
    with LOCK:
        with db() as conn:
            paused_ids = _paused_timer_task_ids(conn)
            for task_id in paused_ids:
                task = conn.execute("SELECT status FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)).fetchone()
                if not task or task["status"] in {"done", "archived"}:
                    continue
                active = conn.execute(
                    "SELECT 1 FROM time_entries WHERE task_id=? AND ended_at IS NULL", (task_id,)
                ).fetchone()
                if not active:
                    subtask = _first_incomplete_subtask(conn, task_id)
                    conn.execute(
                        "INSERT INTO time_entries(id,task_id,subtask_id,started_at,ended_at,duration_seconds) "
                        "VALUES(?,?,?,?,NULL,0)",
                        (str(uuid.uuid4()), task_id, subtask["id"] if subtask else None, stamp),
                    )
                    resumed += 1
                conn.execute(
                    "UPDATE tasks SET status='current',completed_at=NULL,updated_at=? WHERE id=?",
                    (stamp, task_id),
                )
                message = (f"通过总体继续恢复计时，当前计入子任务“{subtask['title']}”"
                           if not active and subtask else "通过总体继续恢复计时")
                add_task_activity(task_id, "timer_started", message,
                                  {"subtask_id": subtask["id"] if not active and subtask else None}, conn, stamp)
            _save_paused_timer_task_ids(conn, [])
    return {**timer_state_data(), "resumed_count": resumed}


def start_task_timer(task_id: str) -> dict[str, Any]:
    stamp = now_iso()
    with LOCK:
        with db() as conn:
            task = conn.execute("SELECT id,title,status FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)).fetchone()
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
            subtask = _first_incomplete_subtask(conn, task_id)
            conn.execute(
                "INSERT INTO time_entries(id,task_id,subtask_id,started_at,ended_at,duration_seconds) "
                "VALUES(?,?,?,?,NULL,0)",
                (str(uuid.uuid4()), task_id, subtask["id"] if subtask else None, stamp),
            )
            conn.execute(
                "UPDATE tasks SET status='current',completed_at=NULL,updated_at=? WHERE id=?",
                (stamp, task_id),
            )
            message = (f"开始计时，当前计入子任务“{subtask['title']}”"
                       if subtask else "开始计时，任务进入当前进行")
            add_task_activity(task_id, "timer_started", message,
                              {"subtask_id": subtask["id"] if subtask else None}, conn, stamp)
            paused_ids = _paused_timer_task_ids(conn)
            if task_id in paused_ids:
                _save_paused_timer_task_ids(conn, [value for value in paused_ids if value != task_id])
    task = enriched_task_by_id(task_id)
    return {"timer": task["active_timer"], "task": task}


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
            metadata = {"duration_seconds": duration, "subtask_id": running["subtask_id"]}
            add_task_activity(task_id, "timer_stopped", f"停止计时，本次记录 {duration // 60} 分 {duration % 60} 秒", metadata, conn, stamp)
    return {"timer": None, "task": enriched_task_by_id(task_id)}


def knowledge_article_dict(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    item = dict(row)
    try:
        tags = json.loads(item.get("tags") or "[]")
    except (json.JSONDecodeError, TypeError):
        tags = []
    item["tags"] = tags if isinstance(tags, list) else []
    return item


def normalize_knowledge_tags(value: Any) -> str:
    if isinstance(value, str):
        values = re.split(r"[,，]", value)
    elif isinstance(value, list):
        values = value
    else:
        values = []
    tags: list[str] = []
    seen: set[str] = set()
    for raw in values[:30]:
        tag = str(raw).strip().lstrip("#")[:40]
        key = tag.casefold()
        if tag and key not in seen:
            seen.add(key)
            tags.append(tag)
    return json.dumps(tags, ensure_ascii=False)


def knowledge_articles_data() -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            "SELECT * FROM knowledge_articles ORDER BY updated_at DESC,title"
        ).fetchall()
    return [knowledge_article_dict(row) for row in rows]


def save_knowledge_article(payload: dict[str, Any], article_id: str | None = None) -> dict[str, Any]:
    current = None
    if article_id:
        with db() as conn:
            current = conn.execute("SELECT * FROM knowledge_articles WHERE id=?", (article_id,)).fetchone()
        if not current:
            raise APIError(404, "处理方式记录不存在")
    title = str(payload.get("title", current["title"] if current else "")).strip()
    if not title:
        raise APIError(400, "标题不能为空")
    if len(title) > 200:
        raise APIError(400, "标题不能超过 200 个字符")
    category = str(payload.get("category", current["category"] if current else "")).strip()
    if len(category) > 80:
        raise APIError(400, "分类不能超过 80 个字符")
    content = str(payload.get("content", current["content"] if current else ""))
    if len(content) > 300_000:
        raise APIError(400, "内容不能超过 300000 个字符")
    raw_tags = payload.get("tags")
    tags = normalize_knowledge_tags(raw_tags) if raw_tags is not None else (current["tags"] if current else "[]")
    stamp = now_iso()
    with db() as conn:
        if current:
            conn.execute(
                "UPDATE knowledge_articles SET title=?,category=?,tags=?,content=?,updated_at=? WHERE id=?",
                (title, category, tags, content, stamp, article_id),
            )
        else:
            article_id = str(uuid.uuid4())
            conn.execute(
                "INSERT INTO knowledge_articles(id,title,category,tags,content,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (article_id, title, category, tags, content, stamp, stamp),
            )
        row = conn.execute("SELECT * FROM knowledge_articles WHERE id=?", (article_id,)).fetchone()
    return knowledge_article_dict(row)


def delete_knowledge_article(article_id: str) -> dict[str, Any]:
    with db() as conn:
        current = conn.execute("SELECT title FROM knowledge_articles WHERE id=?", (article_id,)).fetchone()
        if not current:
            raise APIError(404, "处理方式记录不存在")
        conn.execute("DELETE FROM knowledge_articles WHERE id=?", (article_id,))
    return {"ok": True, "title": current["title"]}


def project_list_data() -> list[dict[str, Any]]:
    with db() as conn:
        rows = conn.execute(
            "SELECT p.*,"
            "(SELECT COUNT(*) FROM tasks t WHERE t.project_id=p.id AND t.deleted_at IS NULL) AS task_count,"
            "(SELECT COUNT(*) FROM tasks t WHERE t.project_id=p.id AND t.deleted_at IS NULL AND t.status='done') AS done_count,"
            "(SELECT COUNT(*) FROM daily_issues i WHERE i.project_id=p.id AND i.deleted_at IS NULL) AS issue_count,"
            "(SELECT COUNT(*) FROM daily_issues i WHERE i.project_id=p.id AND i.deleted_at IS NULL AND i.status NOT IN ('resolved','archived','converted')) AS open_issue_count,"
            "(SELECT COUNT(*) FROM attachments a JOIN tasks t ON t.id=a.task_id WHERE t.project_id=p.id AND t.deleted_at IS NULL) + "
            "(SELECT COUNT(*) FROM daily_issue_attachments a JOIN daily_issues i ON i.id=a.issue_id WHERE i.project_id=p.id AND i.deleted_at IS NULL) AS attachment_count "
            "FROM projects p WHERE p.deleted_at IS NULL ORDER BY p.updated_at DESC,p.name"
        ).fetchall()
    return [project_dict(row) for row in rows]


def save_project(payload: dict[str, Any], project_id: str | None = None) -> dict[str, Any]:
    current = None
    if project_id:
        with db() as conn:
            current = conn.execute("SELECT * FROM projects WHERE id=? AND deleted_at IS NULL", (project_id,)).fetchone()
        if not current:
            raise APIError(404, "项目不存在")
    name = str(payload.get("name", current["name"] if current else "")).strip()[:120]
    if not name:
        raise APIError(400, "项目名称不能为空")
    description = str(payload.get("description", current["description"] if current else "")).strip()[:2000]
    color = str(payload.get("color", current["color"] if current else "#6366f1")).strip().lower()
    if not re.fullmatch(r"#[0-9a-f]{6}", color):
        raise APIError(400, "项目颜色格式无效")
    auto_tags = (normalize_project_auto_tags(payload["auto_tags"]) if "auto_tags" in payload else
                 (current["auto_tags"] if current else "[]"))
    if "auto_assign_enabled" in payload:
        raw_enabled = payload["auto_assign_enabled"]
        enabled = raw_enabled if isinstance(raw_enabled, bool) else str(raw_enabled).strip().lower() in {"1", "true", "yes", "on"}
        auto_assign_enabled = 1 if enabled else 0
    else:
        auto_assign_enabled = int(current["auto_assign_enabled"] or 0) if current else 0
    stamp = now_iso()
    try:
        with db() as conn:
            if project_id:
                cur = conn.execute(
                    "UPDATE projects SET name=?,description=?,color=?,auto_tags=?,auto_assign_enabled=?,updated_at=? "
                    "WHERE id=? AND deleted_at IS NULL",
                    (name, description, color, auto_tags, auto_assign_enabled, stamp, project_id),
                )
                if not cur.rowcount:
                    raise APIError(404, "项目不存在")
            else:
                project_id = str(uuid.uuid4())
                conn.execute(
                    "INSERT INTO projects(id,name,description,color,auto_tags,auto_assign_enabled,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (project_id, name, description, color, auto_tags, auto_assign_enabled, stamp, stamp),
                )
    except sqlite3.IntegrityError as exc:
        raise APIError(409, "已经存在同名项目") from exc
    return next(project for project in project_list_data() if project["id"] == project_id)


def auto_assign_existing_tasks(project_id: str) -> dict[str, Any]:
    stamp = now_iso()
    assigned_ids: list[str] = []
    with db() as conn:
        row = conn.execute(
            "SELECT * FROM projects WHERE id=? AND deleted_at IS NULL", (project_id,)
        ).fetchone()
        if not row:
            raise APIError(404, "项目不存在")
        project = project_dict(row)
        if not project["auto_assign_enabled"]:
            raise APIError(400, "请先开启项目的标签自动归集")
        rule_tags = {str(tag).strip().casefold() for tag in project["auto_tags"] if str(tag).strip()}
        if not rule_tags:
            raise APIError(400, "请先为项目选择自动归集标签")
        tasks = conn.execute(
            "SELECT id,tags FROM tasks WHERE project_id IS NULL AND deleted_at IS NULL ORDER BY created_at,id"
        ).fetchall()
        for task in tasks:
            try:
                tags = json.loads(task["tags"] or "[]")
            except json.JSONDecodeError:
                tags = []
            task_tags = {str(tag).strip().casefold() for tag in tags if str(tag).strip()}
            if not task_tags & rule_tags:
                continue
            conn.execute("UPDATE tasks SET project_id=?,updated_at=? WHERE id=?", (project_id, stamp, task["id"]))
            add_task_activity(
                task["id"], "project_auto_assigned", f"按项目设置归集到“{project['name']}”",
                {"project_id": project_id, "matched_tags": sorted(task_tags & rule_tags)}, conn, stamp,
            )
            assigned_ids.append(task["id"])
    return {"ok": True, "assigned": len(assigned_ids), "task_ids": assigned_ids}


def delete_project(project_id: str) -> dict[str, Any]:
    stamp = now_iso()
    with db() as conn:
        cur = conn.execute(
            "UPDATE projects SET deleted_at=?,updated_at=? WHERE id=? AND deleted_at IS NULL",
            (stamp, stamp, project_id),
        )
    if not cur.rowcount:
        raise APIError(404, "项目不存在")
    return {"ok": True}


RECYCLE_TABLES = {"task": "tasks", "issue": "daily_issues", "project": "projects"}


def recycle_bin_data() -> dict[str, Any]:
    with db() as conn:
        task_rows = conn.execute(
            "SELECT t.id,t.title,t.status,t.priority,t.project_id,t.deleted_at,t.created_at,p.name AS project_name "
            "FROM tasks t LEFT JOIN projects p ON p.id=t.project_id WHERE t.deleted_at IS NOT NULL "
            "ORDER BY t.deleted_at DESC"
        ).fetchall()
        issue_rows = conn.execute(
            "SELECT i.id,i.content,i.status,i.severity,i.project_id,i.deleted_at,i.created_at,p.name AS project_name "
            "FROM daily_issues i LEFT JOIN projects p ON p.id=i.project_id WHERE i.deleted_at IS NOT NULL "
            "ORDER BY i.deleted_at DESC"
        ).fetchall()
        project_rows = conn.execute(
            "SELECT p.id,p.name,p.description,p.color,p.deleted_at,p.created_at,"
            "(SELECT COUNT(*) FROM tasks t WHERE t.project_id=p.id AND t.deleted_at IS NULL) AS task_count,"
            "(SELECT COUNT(*) FROM daily_issues i WHERE i.project_id=p.id AND i.deleted_at IS NULL) AS issue_count "
            "FROM projects p WHERE p.deleted_at IS NOT NULL ORDER BY p.deleted_at DESC"
        ).fetchall()
    items: list[dict[str, Any]] = []
    for row in task_rows:
        item = dict(row)
        item.update({"type": "task", "name": item.pop("title"), "subtitle": item.get("project_name") or "未分组"})
        items.append(item)
    for row in issue_rows:
        item = dict(row)
        content = str(item.pop("content") or "")
        item.update({"type": "issue", "name": content.splitlines()[0][:120] or "未命名问题", "subtitle": item.get("project_name") or "未分组"})
        items.append(item)
    for row in project_rows:
        item = dict(row)
        item.update({"type": "project", "subtitle": f"{item.get('task_count', 0)} 个任务 · {item.get('issue_count', 0)} 个问题"})
        items.append(item)
    items.sort(key=lambda item: item.get("deleted_at") or "", reverse=True)
    return {
        "items": items,
        "counts": {
            "total": len(items),
            "task": len(task_rows),
            "issue": len(issue_rows),
            "project": len(project_rows),
        },
    }


def restore_recycle_item(item_type: str, item_id: str) -> dict[str, Any]:
    table = RECYCLE_TABLES.get(item_type)
    if not table:
        raise APIError(400, "回收站类型无效")
    stamp = now_iso()
    try:
        with db() as conn:
            cur = conn.execute(
                f"UPDATE {table} SET deleted_at=NULL,updated_at=? WHERE id=? AND deleted_at IS NOT NULL",
                (stamp, item_id),
            )
            if item_type == "task" and cur.rowcount:
                add_task_activity(item_id, "restored", "任务已从回收站恢复", conn=conn, created_at=stamp)
    except sqlite3.IntegrityError as exc:
        raise APIError(409, "恢复失败：存在同名项目") from exc
    if not cur.rowcount:
        raise APIError(404, "回收站记录不存在")
    return {"ok": True, "type": item_type, "id": item_id}


def permanently_delete_recycle_item(item_type: str, item_id: str) -> dict[str, Any]:
    table = RECYCLE_TABLES.get(item_type)
    if not table:
        raise APIError(400, "回收站类型无效")
    with db() as conn:
        cur = conn.execute(f"DELETE FROM {table} WHERE id=? AND deleted_at IS NOT NULL", (item_id,))
    if not cur.rowcount:
        raise APIError(404, "回收站记录不存在")
    return {"ok": True, "type": item_type, "id": item_id}


def empty_recycle_bin() -> dict[str, Any]:
    counts: dict[str, int] = {}
    with db() as conn:
        for item_type, table in (("issue", "daily_issues"), ("task", "tasks"), ("project", "projects")):
            cur = conn.execute(f"DELETE FROM {table} WHERE deleted_at IS NOT NULL")
            counts[item_type] = cur.rowcount
    return {"ok": True, "deleted": counts, "total": sum(counts.values())}


def dashboard_data() -> dict[str, Any]:
    today = now_iso()[:10]
    end_day = datetime.strptime(today, "%Y-%m-%d")
    days = [(end_day - timedelta(days=offset)).strftime("%Y-%m-%d") for offset in range(6, -1, -1)]
    start_day = days[0]
    with db() as conn:
        task_rows = conn.execute(
            "SELECT id,status,priority,tags,project_id,estimated_minutes,completed_at FROM tasks WHERE deleted_at IS NULL"
        ).fetchall()
        issue_rows = conn.execute(
            "SELECT status,severity,tags,project_id,created_at,resolved_at FROM daily_issues WHERE deleted_at IS NULL"
        ).fetchall()
        project_rows = conn.execute(
            "SELECT id,name,color FROM projects WHERE deleted_at IS NULL ORDER BY updated_at DESC"
        ).fetchall()
        time_rows = conn.execute(
            "SELECT e.task_id,e.ended_at,e.duration_seconds FROM time_entries e JOIN tasks t ON t.id=e.task_id "
            "WHERE t.deleted_at IS NULL AND e.ended_at IS NOT NULL"
        ).fetchall()
        subtask_rows = conn.execute(
            "SELECT s.completed_at FROM subtasks s JOIN tasks t ON t.id=s.task_id "
            "WHERE t.deleted_at IS NULL AND s.is_completed=1 AND substr(s.completed_at,1,10)>=?",
            (start_day,),
        ).fetchall()

    tasks = [dict(row) for row in task_rows]
    issues = [dict(row) for row in issue_rows]
    status_counts = {status: sum(1 for task in tasks if task["status"] == status)
                     for status in ("current", "doing", "todo", "done", "archived")}
    open_tasks = [task for task in tasks if task["status"] not in {"done", "archived"}]
    priority_counts = {priority: sum(1 for task in open_tasks if task["priority"] == priority)
                       for priority in ("urgent", "high", "medium", "low")}
    active_issue_statuses = {"open", "investigating", "waiting"}
    project_stats = []
    for project in project_rows:
        project_tasks = [task for task in tasks if task.get("project_id") == project["id"]]
        done = sum(1 for task in project_tasks if task["status"] == "done")
        total = len(project_tasks)
        project_stats.append({
            **dict(project), "task_count": total, "done_count": done,
            "open_issue_count": sum(1 for issue in issues if issue.get("project_id") == project["id"] and issue["status"] in active_issue_statuses),
            "progress": round(done * 100 / total) if total else 0,
        })
    project_stats.sort(key=lambda item: (-item["open_issue_count"], -item["task_count"], item["name"]))

    tag_counts: dict[str, int] = {}
    for row in [*tasks, *issues]:
        try:
            tags = json.loads(row.get("tags") or "[]")
        except json.JSONDecodeError:
            tags = []
        for tag in tags:
            tag_counts[str(tag)] = tag_counts.get(str(tag), 0) + 1

    trend = []
    for day in days:
        completed_tasks = sum(1 for task in tasks if str(task.get("completed_at") or "")[:10] == day)
        completed_subtasks = sum(1 for row in subtask_rows if str(row["completed_at"] or "")[:10] == day)
        seconds = sum(int(row["duration_seconds"] or 0) for row in time_rows if str(row["ended_at"] or "")[:10] == day)
        trend.append({"date": day, "tasks": completed_tasks, "subtasks": completed_subtasks,
                      "completed": completed_tasks + completed_subtasks, "seconds": seconds})

    time_by_task: dict[str, int] = {}
    for row in time_rows:
        time_by_task[row["task_id"]] = time_by_task.get(row["task_id"], 0) + int(row["duration_seconds"] or 0)
    comparable = [task for task in tasks if task.get("estimated_minutes") and time_by_task.get(task["id"], 0) > 0]
    ratios = [time_by_task[task["id"]] / (int(task["estimated_minutes"]) * 60) for task in comparable]
    total_seconds = sum(int(row["duration_seconds"] or 0) for row in time_rows)
    return {
        "generated_at": now_iso(),
        "counts": {
            "tasks": len(tasks), "open_tasks": len(open_tasks),
            "completed_today": status_counts["done"] and sum(1 for task in tasks if str(task.get("completed_at") or "")[:10] == today),
            "open_issues": sum(1 for issue in issues if issue["status"] in active_issue_statuses),
            "projects": len(project_rows), "total_seconds": total_seconds,
        },
        "status": status_counts,
        "priorities": priority_counts,
        "issues": {status: sum(1 for issue in issues if issue["status"] == status)
                   for status in ("open", "investigating", "waiting", "resolved", "converted", "archived")},
        "trend": trend,
        "projects": project_stats[:12],
        "top_tags": [{"name": name, "count": count} for name, count in sorted(tag_counts.items(), key=lambda pair: (-pair[1], pair[0]))[:10]],
        "estimate_accuracy": {
            "sample_count": len(ratios),
            "average_ratio": round(sum(ratios) / len(ratios), 2) if ratios else None,
        },
    }


def export_report_data(project_id: str | None = None) -> dict[str, Any]:
    project = None
    where, args = "WHERE t.deleted_at IS NULL", []
    if project_id:
        with db() as conn:
            row = conn.execute("SELECT * FROM projects WHERE id=? AND deleted_at IS NULL", (project_id,)).fetchone()
        if not row:
            raise APIError(404, "项目不存在")
        project = dict(row)
        where, args = "WHERE t.deleted_at IS NULL AND t.project_id=?", [project_id]
    with db() as conn:
        tasks = [dict(row) for row in conn.execute(
            f"SELECT t.*,p.name AS project_name FROM tasks t LEFT JOIN projects p ON p.id=t.project_id {where} "
            "ORDER BY CASE t.status WHEN 'current' THEN 0 WHEN 'doing' THEN 1 WHEN 'todo' THEN 2 WHEN 'archived' THEN 3 ELSE 4 END,"
            "CASE t.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 ELSE 3 END,t.due_date IS NULL,t.due_date,t.created_at",
            args,
        )]
        issue_where = "WHERE i.deleted_at IS NULL AND i.project_id=?" if project_id else "WHERE i.deleted_at IS NULL"
        issues = [dict(row) for row in conn.execute(
            f"SELECT i.*,p.name AS project_name FROM daily_issues i LEFT JOIN projects p ON p.id=i.project_id {issue_where} "
            "ORDER BY i.summary_date DESC,i.created_at DESC",
            args,
        )]
        if project_id:
            summaries = [dict(row) for row in conn.execute(
                "SELECT s.* FROM daily_summaries s WHERE s.confirmed_at IS NOT NULL AND ("
                "EXISTS(SELECT 1 FROM tasks t WHERE t.deleted_at IS NULL AND t.project_id=? AND substr(t.completed_at,1,10)=s.summary_date) OR "
                "EXISTS(SELECT 1 FROM subtasks st JOIN tasks pt ON pt.id=st.task_id "
                "WHERE pt.deleted_at IS NULL AND pt.project_id=? AND st.is_completed=1 AND substr(st.completed_at,1,10)=s.summary_date)) "
                "ORDER BY s.summary_date DESC",
                (project_id, project_id),
            )]
        else:
            summaries = [dict(row) for row in conn.execute(
                "SELECT * FROM daily_summaries WHERE confirmed_at IS NOT NULL ORDER BY summary_date DESC"
            )]
    for task in tasks:
        try:
            task["tags"] = json.loads(task.get("tags") or "[]")
        except json.JSONDecodeError:
            task["tags"] = []
    for issue in issues:
        try:
            issue["tags"] = json.loads(issue.get("tags") or "[]")
        except json.JSONDecodeError:
            issue["tags"] = []
    for summary in summaries:
        structured = structured_daily_summary(summary.get("confirmed_ai_summary") or "")
        summary["outline"], summary["details"] = structured["outline"], structured["details"]
    return {"project": project, "tasks": tasks, "issues": issues, "summaries": summaries, "exported_at": now_iso()}


def markdown_report(data: dict[str, Any]) -> bytes:
    scope = data["project"]["name"] if data["project"] else "全部数据"
    lines = [f"# 序光待办 - {scope}", "", f"导出时间：{data['exported_at']}", "",
             f"任务 {len(data['tasks'])} 项 · 问题 {len(data['issues'])} 条 · 已确认总结 {len(data['summaries'])} 篇", ""]
    lines += ["## 任务", ""]
    for task in data["tasks"]:
        tags = " ".join(f"#{tag}" for tag in task["tags"])
        meta = " · ".join(part for part in [task.get("project_name") or "未分组", task["status"], task["priority"],
                                              task.get("due_date") or "无截止时间", tags] if part)
        lines += [f"### {task['title']}", "", meta, "", task.get("description") or "无说明", ""]
        if task.get("solution"):
            lines += ["**解决方案**", "", task["solution"], ""]
    lines += ["## 问题记录", ""]
    for issue in data["issues"]:
        lines += [f"### {issue['content'].splitlines()[0][:120]}", "",
                  f"{issue['summary_date']} · {issue['status']} · {issue['severity']} · {issue.get('project_name') or '未分组'}", "",
                  issue.get("solution") or "尚无解决方案", ""]
    lines += ["## 已确认每日总结", ""]
    for summary in data["summaries"]:
        lines += [f"### {summary['summary_date']}", ""]
        lines += [f"- {point}" for point in summary["outline"]]
        lines += ["", summary["details"] or summary.get("confirmed_manual_notes") or "无详细内容", ""]
    return "\n".join(lines).encode("utf-8-sig")


def csv_report(data: dict[str, Any]) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["记录类型", "项目", "标题/日期", "状态", "优先级/等级", "截止/记录日期", "标签", "详细内容", "解决方案"])
    for task in data["tasks"]:
        writer.writerow(["任务", task.get("project_name") or "未分组", task["title"], task["status"], task["priority"],
                         task.get("due_date") or "", ",".join(task["tags"]), task.get("description") or "", task.get("solution") or ""])
    for issue in data["issues"]:
        writer.writerow(["问题", issue.get("project_name") or "未分组", issue["content"], issue["status"], issue["severity"],
                         issue["summary_date"], ",".join(issue["tags"]), issue["content"], issue.get("solution") or ""])
    for summary in data["summaries"]:
        writer.writerow(["每日总结", data["project"]["name"] if data["project"] else "全部", summary["summary_date"], "已确认", "",
                         summary["summary_date"], "", "；".join(summary["outline"]) + "\n" + (summary["details"] or ""), ""])
    return output.getvalue().encode("utf-8-sig")


def pdf_report(data: dict[str, Any]) -> bytes:
    try:
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    except ImportError as exc:
        raise APIError(500, "PDF 组件未安装，请重新构建桌面应用") from exc
    font_name = "XuguangCN"
    font_candidates = [Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / "simhei.ttf"]
    font_path = next((path for path in font_candidates if path.is_file()), None)
    if font_path:
        pdfmetrics.registerFont(TTFont(font_name, str(font_path)))
    else:
        font_name = "STSong-Light"
        pdfmetrics.registerFont(UnicodeCIDFont(font_name))
    buffer = io.BytesIO()
    scope = data["project"]["name"] if data["project"] else "全部数据"
    document = SimpleDocTemplate(buffer, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                                 topMargin=18 * mm, bottomMargin=18 * mm, title=f"序光待办 - {scope}")
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle("CNTitle", parent=styles["Title"], fontName=font_name, fontSize=21,
                                 leading=29, textColor=colors.HexColor("#182033"), alignment=TA_CENTER, spaceAfter=8)
    h1 = ParagraphStyle("CNH1", parent=styles["Heading1"], fontName=font_name, fontSize=15,
                        leading=21, textColor=colors.HexColor("#3f46b8"), spaceBefore=12, spaceAfter=8)
    h2 = ParagraphStyle("CNH2", parent=styles["Heading2"], fontName=font_name, fontSize=11,
                        leading=16, textColor=colors.HexColor("#182033"), spaceBefore=7, spaceAfter=3)
    body = ParagraphStyle("CNBody", parent=styles["BodyText"], fontName=font_name, fontSize=9,
                          leading=14, textColor=colors.HexColor("#4b5568"), spaceAfter=5)
    meta = ParagraphStyle("CNMeta", parent=body, fontSize=8, leading=12, textColor=colors.HexColor("#7c8496"))
    story = [Paragraph(f"序光待办 - {html.escape(scope)}", title_style),
             Paragraph(f"导出时间：{html.escape(data['exported_at'])}", meta), Spacer(1, 5 * mm)]
    stats = [["任务", "问题记录", "已确认总结"], [str(len(data["tasks"])), str(len(data["issues"])), str(len(data["summaries"]))]]
    table = Table(stats, colWidths=[52 * mm] * 3, rowHeights=[9 * mm, 11 * mm])
    table.setStyle(TableStyle([("FONTNAME", (0, 0), (-1, -1), font_name), ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                               ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eef0ff")),
                               ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#555ea8")),
                               ("TEXTCOLOR", (0, 1), (-1, 1), colors.HexColor("#182033")),
                               ("FONTSIZE", (0, 0), (-1, 0), 8), ("FONTSIZE", (0, 1), (-1, 1), 14),
                               ("BOX", (0, 0), (-1, -1), .5, colors.HexColor("#d9dced")),
                               ("INNERGRID", (0, 0), (-1, -1), .3, colors.HexColor("#e3e5f0"))]))
    story += [table, Spacer(1, 6 * mm), Paragraph("任务", h1)]
    status_names = {"current": "当前进行", "doing": "进行中", "todo": "待处理", "archived": "已归档", "done": "已完成"}
    priority_names = {"urgent": "紧急", "high": "高", "medium": "中", "low": "低"}
    for task in data["tasks"]:
        story.append(Paragraph(html.escape(task["title"]), h2))
        task_meta = f"{task.get('project_name') or '未分组'} · {status_names.get(task['status'], task['status'])} · {priority_names.get(task['priority'], task['priority'])}优先级 · {task.get('due_date') or '无截止时间'}"
        story.append(Paragraph(html.escape(task_meta), meta))
        if task.get("description"):
            story.append(Paragraph(html.escape(task["description"]).replace("\n", "<br/>")[:6000], body))
        if task.get("solution"):
            story.append(Paragraph("解决方案", h2))
            story.append(Paragraph(html.escape(task["solution"]).replace("\n", "<br/>")[:12000], body))
    if data["issues"]:
        story.append(PageBreak())
        story.append(Paragraph("问题记录", h1))
        for issue in data["issues"]:
            story.append(Paragraph(html.escape(issue["content"]).replace("\n", "<br/>")[:3000], h2))
            story.append(Paragraph(html.escape(f"{issue['summary_date']} · {issue['status']} · {issue['severity']} · {issue.get('project_name') or '未分组'}"), meta))
            if issue.get("solution"):
                story.append(Paragraph("解决方案：" + html.escape(issue["solution"]).replace("\n", "<br/>")[:5000], body))
    if data["summaries"]:
        story.append(PageBreak())
        story.append(Paragraph("已确认每日总结", h1))
        for summary in data["summaries"]:
            story.append(Paragraph(summary["summary_date"], h2))
            for point in summary["outline"]:
                story.append(Paragraph("- " + html.escape(point), body))
            details = summary["details"] or summary.get("confirmed_manual_notes") or "无详细内容"
            story.append(Paragraph(html.escape(details).replace("\n", "<br/>")[:10000], body))

    def footer(canvas: Any, doc: Any) -> None:
        canvas.saveState()
        canvas.setFont(font_name, 8)
        canvas.setFillColor(colors.HexColor("#8a91a2"))
        canvas.drawString(18 * mm, 10 * mm, "序光待办本地数据报告")
        canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"第 {doc.page} 页")
        canvas.restoreState()

    document.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()


def export_report(format_name: str, project_id: str | None = None) -> tuple[bytes, str, str]:
    data = export_report_data(project_id)
    scope = data["project"]["name"] if data["project"] else "全部数据"
    safe_scope = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", scope).strip("-") or "report"
    date = now_iso()[:10]
    if format_name == "markdown":
        return markdown_report(data), "text/markdown; charset=utf-8", f"序光待办-{safe_scope}-{date}.md"
    if format_name == "csv":
        return csv_report(data), "text/csv; charset=utf-8", f"序光待办-{safe_scope}-{date}.csv"
    if format_name == "pdf":
        return pdf_report(data), "application/pdf", f"序光待办-{safe_scope}-{date}.pdf"
    raise APIError(400, "导出格式仅支持 markdown、csv 或 pdf")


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

    def send_download(self, content: bytes, mime_type: str, filename: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", mime_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(filename)}")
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
            if path == "/api/knowledge" and method == "GET":
                return self.send_json(200, knowledge_articles_data())
            if path == "/api/knowledge" and method == "POST":
                return self.send_json(201, save_knowledge_article(self.body()))
            if len(parts) == 3 and parts[:2] == ["api", "knowledge"]:
                if method == "PATCH":
                    return self.send_json(200, save_knowledge_article(self.body(), parts[2]))
                if method == "DELETE":
                    return self.send_json(200, delete_knowledge_article(parts[2]))
            if path == "/api/projects" and method == "GET":
                return self.send_json(200, project_list_data())
            if path == "/api/projects" and method == "POST":
                return self.send_json(201, save_project(self.body()))
            if (len(parts) == 4 and parts[:2] == ["api", "projects"] and
                    parts[3] == "auto-assign" and method == "POST"):
                return self.send_json(200, auto_assign_existing_tasks(parts[2]))
            if len(parts) == 3 and parts[:2] == ["api", "projects"]:
                if method == "PATCH":
                    return self.send_json(200, save_project(self.body(), parts[2]))
                if method == "DELETE":
                    return self.send_json(200, delete_project(parts[2]))
            if path == "/api/dashboard" and method == "GET":
                return self.send_json(200, dashboard_data())
            if path == "/api/recycle-bin" and method == "GET":
                return self.send_json(200, recycle_bin_data())
            if path == "/api/recycle-bin" and method == "DELETE":
                return self.send_json(200, empty_recycle_bin())
            if (len(parts) == 5 and parts[:2] == ["api", "recycle-bin"] and
                    parts[4] == "restore" and method == "POST"):
                return self.send_json(200, restore_recycle_item(parts[2], parts[3]))
            if len(parts) == 4 and parts[:2] == ["api", "recycle-bin"] and method == "DELETE":
                return self.send_json(200, permanently_delete_recycle_item(parts[2], parts[3]))
            if path == "/api/export" and method == "GET":
                query = parse_qs(parsed.query)
                content, mime_type, filename = export_report(
                    query.get("format", ["markdown"])[0], query.get("project_id", [None])[0]
                )
                return self.send_download(content, mime_type, filename)
            if path == "/api/tasks" and method == "GET":
                return self.list_tasks(parse_qs(parsed.query))
            if path == "/api/tasks" and method == "POST":
                return self.create_task(self.body())
            if path == "/api/tasks/smart" and method == "POST":
                payload = self.body()
                text = str(payload.get("text", "")).strip()
                parsed_task, source, warning = smart_quick_parse(text, payload.get("config"))
                if "project_id" in payload:
                    parsed_task["project_id"] = normalize_project_id(payload.get("project_id"))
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
                return self.send_json(200, timer_state_data())
            if path == "/api/timers/pause-all" and method == "POST":
                return self.send_json(200, pause_all_timers())
            if path == "/api/timers/resume-all" and method == "POST":
                return self.send_json(200, resume_all_timers())
            if len(parts) == 4 and parts[:2] == ["api", "tasks"] and parts[3] == "subtasks":
                if method == "GET":
                    return self.send_json(200, enriched_task_by_id(parts[2])["subtasks"])
                if method == "POST":
                    return self.send_json(201, create_subtask(parts[2], self.body()))
            if (len(parts) == 5 and parts[:2] == ["api", "tasks"] and
                    parts[3:] == ["subtasks", "reorder"] and method == "POST"):
                return self.send_json(200, reorder_subtasks(parts[2], self.body()))
            if len(parts) == 4 and parts[:2] == ["api", "tasks"] and parts[3] == "notes" and method == "PATCH":
                return self.send_json(200, save_task_notes(parts[2], self.body()))
            if len(parts) == 4 and parts[:2] == ["api", "tasks"] and parts[3] == "activities" and method == "GET":
                return self.send_json(200, task_activity_data(parts[2]))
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
            if path == "/api/daily-summaries" and method == "GET":
                requested = parse_qs(parsed.query).get("month", [now_iso()[:7]])[0]
                return self.send_json(200, confirmed_daily_summaries(requested))
            if path == "/api/period-report" and method == "GET":
                query = parse_qs(parsed.query)
                report_type = query.get("type", ["week"])[0]
                report_key = query.get("key", [""])[0]
                return self.send_json(200, period_report_data(report_type, report_key))
            if path == "/api/period-report" and method == "POST":
                return self.send_json(200, save_period_report(self.body()))
            if path == "/api/daily-issues" and method == "POST":
                return self.send_json(201, create_daily_issue(self.body()))
            if path == "/api/daily-issues" and method == "GET":
                requested_status = parse_qs(parsed.query).get("status", ["all"])[0]
                return self.send_json(200, all_daily_issues(requested_status))
            if path == "/api/daily-issues/batch" and method == "POST":
                return self.send_json(200, batch_daily_issues(self.body()))
            if len(parts) == 3 and parts[:2] == ["api", "daily-issues"]:
                if method == "PATCH":
                    return self.send_json(200, update_daily_issue(parts[2], self.body()))
                if method == "DELETE":
                    return self.send_json(200, delete_daily_issue(parts[2]))
            if len(parts) == 4 and parts[:2] == ["api", "daily-issues"] and method == "POST":
                if parts[3] == "convert":
                    return self.send_json(201, convert_daily_issue_to_task(parts[2]))
                if parts[3] == "updates":
                    return self.send_json(201, add_daily_issue_update(parts[2], self.body()))
                if parts[3] == "attachments":
                    return self.send_json(201, create_daily_issue_attachment(parts[2], self.body()))
                if parts[3] == "links":
                    return self.send_json(201, link_daily_issue_task(parts[2], self.body()))
                if parts[3] == "analyze":
                    return self.send_json(200, analyze_daily_issue(parts[2], self.body()))
            if (len(parts) == 5 and parts[:2] == ["api", "daily-issues"] and
                    parts[3] == "links" and method == "DELETE"):
                return self.send_json(200, unlink_daily_issue_task(parts[2], parts[4]))
            if len(parts) == 3 and parts[:2] == ["api", "daily-issue-updates"] and method == "DELETE":
                return self.send_json(200, delete_daily_issue_update(parts[2]))
            if len(parts) == 4 and parts[:2] == ["api", "daily-issue-attachments"] and parts[3] == "content" and method == "GET":
                content, mime_type = daily_issue_attachment_content(parts[2])
                return self.send_binary(200, content, mime_type)
            if len(parts) == 3 and parts[:2] == ["api", "daily-issue-attachments"] and method == "DELETE":
                return self.send_json(200, delete_daily_issue_attachment(parts[2]))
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
                    result["created_tasks"] = insert_generated_tasks(
                        result.get("plan", {}).get("tasks", []),
                        project_id=payload.get("project_id"), shared_tags=payload.get("shared_tags"),
                    )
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
        where, args = ["deleted_at IS NULL"], []
        for key in ("status", "priority"):
            if query.get(key):
                where.append(f"{key}=?")
                args.append(query[key][0])
        if query.get("q"):
            where.append("(title LIKE ? OR description LIKE ? OR solution LIKE ?)")
            term = "%" + query["q"][0] + "%"
            args += [term, term, term]
        sql = "SELECT * FROM tasks" + (" WHERE " + " AND ".join(where) if where else "")
        sql += (
            " ORDER BY CASE status WHEN 'current' THEN 0 WHEN 'doing' THEN 1 WHEN 'todo' THEN 2 "
            "WHEN 'archived' THEN 3 WHEN 'done' THEN 4 ELSE 5 END, "
            "CASE priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END, "
            "due_date IS NULL, due_date ASC, created_at ASC"
        )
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
        with db() as conn:
            before = conn.execute("SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)).fetchone()
            if not before:
                raise APIError(404, "任务不存在")
            auto_project = None
            resulting_project_id = clean.get("project_id", before["project_id"])
            if "tags" in clean and not resulting_project_id:
                auto_project = auto_project_for_tags(clean["tags"], conn)
                if auto_project:
                    clean["project_id"] = auto_project["id"]
            assignments = ",".join(f"{k}=?" for k in clean)
            cur = conn.execute(f"UPDATE tasks SET {assignments} WHERE id=? AND deleted_at IS NULL", (*clean.values(), task_id))
            if not cur.rowcount:
                raise APIError(404, "任务不存在")
            row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
            activity = task_change_description(dict(before), clean)
            if activity:
                add_task_activity(task_id, activity[0], activity[1], conn=conn, created_at=clean["updated_at"])
            if auto_project:
                add_task_activity(
                    task_id, "project_auto_assigned", f"根据标签自动加入项目“{auto_project['name']}”",
                    {"project_id": auto_project["id"], "matched_tags": auto_project["auto_tags"]}, conn,
                    clean["updated_at"],
                )
        if "tags" in clean:
            remember_tags(clean["tags"])
        self.send_json(200, enrich_tasks([row])[0])

    def delete_task(self, task_id: str) -> None:
        stamp = now_iso()
        with db() as conn:
            running = conn.execute(
                "SELECT id,started_at FROM time_entries WHERE task_id=? AND ended_at IS NULL", (task_id,)
            ).fetchall()
            for entry in running:
                duration = max(1, int((datetime.fromisoformat(stamp) - datetime.fromisoformat(entry["started_at"])).total_seconds()))
                conn.execute("UPDATE time_entries SET ended_at=?,duration_seconds=? WHERE id=?", (stamp, duration, entry["id"]))
            cur = conn.execute(
                "UPDATE tasks SET deleted_at=?,updated_at=? WHERE id=? AND deleted_at IS NULL",
                (stamp, stamp, task_id),
            )
            if cur.rowcount:
                add_task_activity(task_id, "deleted", "任务被移入回收站", conn=conn, created_at=stamp)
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
