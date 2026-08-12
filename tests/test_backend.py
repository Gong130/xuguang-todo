"""Backend regression tests; run with: python -m unittest discover -s tests -v."""

from __future__ import annotations

import json
import gc
import base64
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from urllib.parse import quote
import warnings
from pathlib import Path
from unittest import mock

import backend


class BackendAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.original_db_path = backend.DB_PATH
        backend.DB_PATH = Path(cls.temp_dir.name) / "test.db"
        backend.init_db()
        cls.server = backend.ThreadingHTTPServer(("127.0.0.1", 0), backend.Handler)
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        backend.DB_PATH = cls.original_db_path
        # Ensure any interpreter-owned temporary references are finalized before
        # Windows removes the temporary database directory.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", ResourceWarning)
            gc.collect()
        cls.temp_dir.cleanup()

    def request(self, method: str, path: str, payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=3) as response:
                return response.status, json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_health_and_agents(self) -> None:
        status, health = self.request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["ok"])

        status, agents = self.request("GET", "/api/agents")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(agents), 4)
        self.assertNotIn("prompt", agents[0])

    def test_multi_agent_orchestration_without_external_api(self) -> None:
        call_count = 0
        call_lock = threading.Lock()

        def fake_chat(messages, config=None, temperature=0.3):
            nonlocal call_count
            with call_lock:
                call_count += 1
                current = call_count
            if current <= 3:
                return f"专家意见 {current}"
            return json.dumps({
                "summary": "执行摘要",
                "insights": ["先做关键路径"],
                "tasks": [{
                    "title": "确认范围",
                    "description": "列出验收条件",
                    "priority": "high",
                    "due_date": None,
                    "estimated_minutes": 20,
                    "tags": ["规划"],
                }],
            }, ensure_ascii=False)

        with mock.patch.object(backend, "deepseek_chat", side_effect=fake_chat):
            result = backend.run_multi_agent(
                "发布一个本地应用",
                agent_ids=["decomposer", "prioritizer", "reviewer"],
            )

        self.assertEqual(len(result["agents"]), 3)
        self.assertEqual(result["plan"]["tasks"][0]["title"], "确认范围")
        self.assertEqual(call_count, 4)

        status, runs = self.request("GET", "/api/ai/runs")
        self.assertEqual(status, 200)
        self.assertEqual(runs[0]["result"]["objective"], "发布一个本地应用")

    def test_task_crud_filter_and_completion_timestamp(self) -> None:
        status, created = self.request("POST", "/api/tasks", {
            "title": "编写回归测试",
            "priority": "urgent",
            "tags": ["测试", "后端"],
            "estimated_minutes": 30,
        })
        self.assertEqual(status, 201)
        self.assertEqual(created["status"], "todo")
        self.assertEqual(created["tags"], ["测试", "后端"])

        task_id = created["id"]
        status, updated = self.request("PATCH", f"/api/tasks/{task_id}", {"status": "done"})
        self.assertEqual(status, 200)
        self.assertIsNotNone(updated["completed_at"])

        status, tasks = self.request("GET", "/api/tasks?status=done&q=%E5%9B%9E%E5%BD%92")
        self.assertEqual(status, 200)
        self.assertEqual([task["id"] for task in tasks], [task_id])

        status, result = self.request("DELETE", f"/api/tasks/{task_id}")
        self.assertEqual((status, result), (200, {"ok": True}))

    def test_task_solution_is_persisted_searchable_and_exported(self) -> None:
        solution = "1. 先收集输入资料\n2. 对照验收标准逐项处理\n3. 完成后执行复核"
        status, created = self.request("POST", "/api/tasks", {
            "title": "整理交付材料",
            "description": "准备最终交付",
            "solution": solution,
        })
        self.assertEqual(status, 201)
        self.assertEqual(created["solution"], solution)

        updated_solution = solution + "\n4. 归档结果"
        status, updated = self.request("PATCH", f"/api/tasks/{created['id']}", {"solution": updated_solution})
        self.assertEqual(status, 200)
        self.assertEqual(updated["solution"], updated_solution)

        status, tasks = self.request("GET", "/api/tasks?q=" + quote("验收标准"))
        self.assertEqual(status, 200)
        self.assertEqual([task["id"] for task in tasks], [created["id"]])

        status, backup = self.request("GET", "/api/backup")
        self.assertEqual(status, 200)
        backup_task = next(task for task in backup["data"]["tasks"] if task["id"] == created["id"])
        self.assertEqual(backup_task["solution"], updated_solution)

        report = backend.export_report_data()
        self.assertIn("解决方案", backend.markdown_report(report).decode("utf-8-sig"))
        self.assertIn("归档结果", backend.csv_report(report).decode("utf-8-sig"))

    def test_invalid_task_is_rejected(self) -> None:
        status, result = self.request("POST", "/api/tasks", {"title": "", "priority": "impossible"})
        self.assertEqual(status, 400)
        self.assertIn("error", result)

    def test_tasks_are_placed_by_status_then_time(self) -> None:
        cases = [
            ("已完成", "done", "medium", "2030-06-01T09:00:00+08:00"),
            ("较晚紧急待处理", "todo", "urgent", "2030-06-06T09:00:00+08:00"),
            ("当前进行", "current", "low", "2030-06-10T09:00:00+08:00"),
            ("已归档", "archived", "urgent", "2030-06-02T09:00:00+08:00"),
            ("较早普通待处理", "todo", "medium", "2030-06-03T09:00:00+08:00"),
            ("进行中", "doing", "high", "2030-06-08T09:00:00+08:00"),
            ("较早紧急待处理", "todo", "urgent", "2030-06-04T09:00:00+08:00"),
        ]
        for title, task_status, priority, due_date in cases:
            status, _ = self.request("POST", "/api/tasks", {
                "title": title, "status": task_status, "priority": priority, "due_date": due_date,
            })
            self.assertEqual(status, 201)

        status, tasks = self.request("GET", "/api/tasks")
        self.assertEqual(status, 200)
        sample_titles = {title for title, _, _, _ in cases}
        self.assertEqual(
            [task["title"] for task in tasks if task["title"] in sample_titles],
            ["当前进行", "进行中", "较早紧急待处理", "较晚紧急待处理", "较早普通待处理", "已归档", "已完成"],
        )

    def test_batch_update_and_backup_restore(self) -> None:
        created_ids = []
        for title in ("批量任务甲", "批量任务乙"):
            status, task = self.request("POST", "/api/tasks", {"title": title, "tags": ["原标签"]})
            self.assertEqual(status, 201)
            created_ids.append(task["id"])

        status, result = self.request("POST", "/api/tasks/batch", {
            "ids": created_ids,
            "action": "update",
            "changes": {"priority": "high", "status": "doing", "add_tags": ["批量标签"]},
        })
        self.assertEqual(status, 200)
        self.assertEqual(result["updated"], 2)
        self.assertTrue(all(task["priority"] == "high" for task in result["tasks"]))
        self.assertTrue(all("批量标签" in task["tags"] for task in result["tasks"]))

        status, backup = self.request("GET", "/api/backup")
        self.assertEqual(status, 200)
        self.assertEqual(backup["format"], "xuguang-todo-backup")
        self.assertNotIn("api_key", json.dumps(backup))

        status, deleted = self.request("POST", "/api/tasks/batch", {"ids": created_ids, "action": "delete"})
        self.assertEqual(status, 200)
        self.assertEqual(deleted["deleted"], 2)
        status, restored = self.request("POST", "/api/backup/restore", backup)
        self.assertEqual(status, 200)
        self.assertTrue(restored["ok"])
        status, tasks = self.request("GET", "/api/tasks")
        restored_ids = {task["id"] for task in tasks}
        self.assertTrue(set(created_ids).issubset(restored_ids))

    def test_generated_tasks_include_subtasks_and_ai_notes(self) -> None:
        title = "智能生成任务及验收"
        created = backend.insert_generated_tasks([{
            "title": title,
            "description": "交付可验证成果",
            "priority": "high",
            "estimated_minutes": 60,
            "tags": ["AI规划"],
            "subtasks": ["明确输入", "完成实现", "执行验证"],
            "acceptance_criteria": "三个子任务均可勾选",
            "rationale": "先明确范围再实施",
        }])
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["subtask_progress"]["total"], 3)
        self.assertIn("完成标准", created[0]["ai_notes"])
        duplicate = backend.insert_generated_tasks([{"title": title}])
        self.assertEqual(duplicate, [])

        status, project = self.request("POST", "/api/projects", {
            "name": "多 Agent 统一归组项目", "color": "#7c3aed",
        })
        self.assertEqual(status, 201)
        planned = {
            "objective": "批量归组验证",
            "plan": {"summary": "已拆解", "tasks": [
                {"title": "统一归组任务甲", "tags": ["原标签"]},
                {"title": "统一归组任务乙", "tags": []},
            ]},
            "agents": [], "errors": {},
        }
        with mock.patch.object(backend, "run_multi_agent", return_value=planned):
            status, result = self.request("POST", "/api/ai/plan", {
                "objective": "批量归组验证", "create_tasks": True,
                "project_id": project["id"], "shared_tags": ["同批计划", "#本月"],
            })
        self.assertEqual(status, 200)
        self.assertEqual(len(result["created_tasks"]), 2)
        self.assertTrue(all(task["project_id"] == project["id"] for task in result["created_tasks"]))
        self.assertTrue(all({"同批计划", "本月"}.issubset(task["tags"]) for task in result["created_tasks"]))
        self.assertIn("原标签", result["created_tasks"][0]["tags"])

    def test_smart_quick_add_and_local_fallback(self) -> None:
        parsed = backend.local_quick_parse("明天下午3点完成周报 #工作 高优先级 预计30分钟")
        self.assertEqual(parsed["title"], "完成周报")
        self.assertEqual(parsed["priority"], "high")
        self.assertEqual(parsed["estimated_minutes"], 30)
        self.assertEqual(parsed["tags"], ["工作"])
        self.assertIn("T15:00:00", parsed["due_date"])

        ai_result = json.dumps({
            "title": "联系客户确认方案",
            "description": "确认最终版本",
            "priority": "urgent",
            "due_date": "2030-06-01T10:00:00+08:00",
            "estimated_minutes": 20,
            "tags": ["客户"],
        }, ensure_ascii=False)
        with mock.patch.object(backend, "deepseek_chat", return_value=ai_result):
            status, result = self.request("POST", "/api/tasks/smart", {"text": "帮我安排联系客户"})
        self.assertEqual(status, 201)
        self.assertEqual(result["source"], "deepseek")
        self.assertEqual(result["task"]["title"], "联系客户确认方案")
        self.assertEqual(result["task"]["tags"], ["客户"])

    def test_task_notes_files_and_links(self) -> None:
        status, task = self.request("POST", "/api/tasks", {"title": "整理任务资料"})
        self.assertEqual(status, 201)
        task_id = task["id"]
        status, task = self.request("PATCH", f"/api/tasks/{task_id}/notes", {"content": "这里是一段长期任务笔记。"})
        self.assertEqual(status, 200)
        self.assertEqual(task["notes"], "这里是一段长期任务笔记。")

        payload = b"local attachment content"
        status, task = self.request("POST", f"/api/tasks/{task_id}/attachments", {
            "kind": "file", "name": "说明.txt", "mime_type": "text/plain",
            "data_base64": base64.b64encode(payload).decode("ascii"),
        })
        self.assertEqual(status, 201)
        file_item = task["attachments"][0]
        self.assertEqual(file_item["size"], len(payload))
        with urllib.request.urlopen(self.base_url + f"/api/attachments/{file_item['id']}/content") as response:
            self.assertEqual(response.read(), payload)

        status, task = self.request("POST", f"/api/tasks/{task_id}/attachments", {
            "kind": "link", "name": "参考页面", "url": "https://example.com/reference",
        })
        self.assertEqual(status, 201)
        self.assertEqual(len(task["attachments"]), 2)
        self.assertEqual(task["attachments"][1]["kind"], "link")

        status, backup = self.request("GET", "/api/backup")
        self.assertEqual(status, 200)
        self.assertTrue(any(item["task_id"] == task_id for item in backup["data"]["attachments"]))
        self.assertTrue(any(item["task_id"] == task_id for item in backup["data"]["task_notes"]))

    def test_settings_never_return_secret(self) -> None:
        secret = "test-deepseek-key-1234"
        status, settings = self.request("POST", "/api/settings", {
            "api_key": secret,
            "model": "deepseek-chat",
        })
        self.assertEqual(status, 200)
        self.assertTrue(settings["api_key_configured"])
        self.assertNotIn(secret, json.dumps(settings))
        self.assertTrue(settings["api_key_hint"].endswith("1234"))

    def test_daily_summary_save_and_ai_generation(self) -> None:
        summary_date = "2030-05-18"
        status, task = self.request("POST", "/api/tasks", {
            "title": "完成每日复盘功能",
            "description": "接通今日完成数据、总结生成与日历确认链路。",
            "solution": "先聚合当天任务和子任务，再生成结构化大纲与详细内容。",
            "ai_notes": "注意只总结今日事实",
            "status": "done",
            "priority": "high",
            "estimated_minutes": 45,
            "completed_at": summary_date + "T19:30:00+08:00",
        })
        self.assertEqual(status, 201)
        status, task = self.request("PATCH", f"/api/tasks/{task['id']}/notes", {
            "content": "联调时验证了重复确认会覆盖原记录。",
        })
        self.assertEqual(status, 200)

        status, summary = self.request("GET", f"/api/daily-summary?date={summary_date}")
        self.assertEqual(status, 200)
        self.assertEqual(summary["stats"]["completed_count"], 1)
        self.assertEqual(summary["stats"]["estimated_minutes"], 45)
        self.assertEqual(summary["tasks"][0]["id"], task["id"])

        ai_result = json.dumps({
            "outline": ["完成每日复盘功能", "验证总结数据保存"],
            "details": "今日完成了每日复盘功能的实现，并验证了完成任务统计与总结内容的持久化。",
        }, ensure_ascii=False)
        with mock.patch.object(backend, "deepseek_chat", return_value=ai_result) as chat:
            status, summary = self.request("POST", "/api/daily-summary", {
                "date": summary_date,
                "manual_notes": "补充：完成了接口与页面联调",
                "generate_ai": True,
            })
        self.assertEqual(status, 200)
        self.assertEqual(summary["manual_notes"], "补充：完成了接口与页面联调")
        self.assertEqual(summary["ai_outline"], ["完成每日复盘功能", "验证总结数据保存"])
        self.assertIn("今日完成了", summary["ai_details"])
        self.assertIsNone(summary["confirmed_at"])
        ai_messages = chat.call_args.args[0]
        self.assertNotIn("tomorrow_plan", ai_messages[1]["content"])
        prompt_data = json.loads(ai_messages[1]["content"])
        ai_task = prompt_data["completed_tasks"][0]
        self.assertIn("接通今日完成数据", ai_task["description"])
        self.assertIn("结构化大纲", ai_task["solution_or_process"])
        self.assertIn("重复确认", ai_task["notes"])
        self.assertEqual(ai_task["ai_notes"], "注意只总结今日事实")

        status, saved = self.request("GET", f"/api/daily-summary?date={summary_date}")
        self.assertEqual(status, 200)
        self.assertEqual(saved["ai_outline"], summary["ai_outline"])
        self.assertEqual(saved["ai_details"], summary["ai_details"])

        status, calendar_records = self.request("GET", "/api/daily-summaries?month=2030-05")
        self.assertEqual((status, calendar_records), (200, []))

        status, confirmed = self.request("POST", "/api/daily-summary", {
            "date": summary_date,
            "manual_notes": "第一次确认的总结记录",
            "confirm": True,
        })
        self.assertEqual(status, 200)
        self.assertIsNotNone(confirmed["confirmed_at"])
        status, calendar_records = self.request("GET", "/api/daily-summaries?month=2030-05")
        self.assertEqual(len(calendar_records), 1)
        self.assertEqual(calendar_records[0]["manual_notes"], "第一次确认的总结记录")

        status, reconfirmed = self.request("POST", "/api/daily-summary", {
            "date": summary_date,
            "manual_notes": "重复确认后覆盖的新内容",
            "confirm": True,
        })
        self.assertEqual(status, 200)
        self.assertIsNotNone(reconfirmed["confirmed_at"])
        status, calendar_records = self.request("GET", "/api/daily-summaries?month=2030-05")
        self.assertEqual(len(calendar_records), 1)
        self.assertEqual(calendar_records[0]["manual_notes"], "重复确认后覆盖的新内容")

        status, draft = self.request("POST", "/api/daily-summary", {
            "date": summary_date,
            "manual_notes": "尚未确认的新草稿",
        })
        self.assertEqual(status, 200)
        self.assertTrue(draft["has_unconfirmed_changes"])
        self.assertIsNotNone(draft["confirmed_at"])
        status, calendar_records = self.request("GET", "/api/daily-summaries?month=2030-05")
        self.assertEqual(len(calendar_records), 1)
        self.assertEqual(calendar_records[0]["manual_notes"], "重复确认后覆盖的新内容")

    def test_completed_subtasks_are_included_in_daily_summary(self) -> None:
        summary_date = "2030-05-21"
        status, task = self.request("POST", "/api/tasks", {
            "title": "准备发布版本",
            "description": "完成新版上线前的验证工作",
            "solution": "执行核心流程回归，并核对发布清单中的关键项",
            "priority": "high",
            "tags": ["发布"],
        })
        self.assertEqual(status, 201)
        status, task = self.request("PATCH", f"/api/tasks/{task['id']}/notes", {
            "content": "回归覆盖登录、保存和导出流程",
        })
        self.assertEqual(status, 200)
        status, task = self.request("POST", f"/api/tasks/{task['id']}/subtasks", {
            "title": "完成发布前回归",
        })
        self.assertEqual(status, 201)
        subtask_id = task["subtasks"][0]["id"]
        status, task = self.request("PATCH", f"/api/subtasks/{subtask_id}", {
            "title": "完成发布前回归",
            "description": "逐项验证登录、保存、导出以及异常提示",
        })
        self.assertEqual(status, 200)
        self.assertEqual(task["subtasks"][0]["description"], "逐项验证登录、保存、导出以及异常提示")

        completed_at = summary_date + "T16:20:00+08:00"
        with mock.patch.object(backend, "now_iso", return_value=completed_at):
            status, task = self.request("PATCH", f"/api/subtasks/{subtask_id}", {
                "is_completed": True,
            })
        self.assertEqual(status, 200)
        self.assertEqual(task["subtasks"][0]["completed_at"], completed_at)

        status, summary = self.request("GET", f"/api/daily-summary?date={summary_date}")
        self.assertEqual(status, 200)
        self.assertEqual(summary["tasks"], [])
        self.assertEqual(len(summary["subtasks"]), 1)
        self.assertEqual(summary["subtasks"][0]["title"], "完成发布前回归")
        self.assertIn("异常提示", summary["subtasks"][0]["description"])
        self.assertEqual(summary["subtasks"][0]["parent_task_title"], "准备发布版本")
        self.assertEqual(summary["subtasks"][0]["parent_tags"], ["发布"])
        self.assertEqual(summary["stats"]["completed_task_count"], 0)
        self.assertEqual(summary["stats"]["completed_subtask_count"], 1)
        self.assertEqual(summary["stats"]["completed_item_count"], 1)
        self.assertEqual(summary["stats"]["high_priority_count"], 1)

        ai_result = json.dumps({
            "outline": ["完成发布前回归"],
            "details": "今日完成了准备发布版本任务下的发布前回归子任务。",
        }, ensure_ascii=False)
        with mock.patch.object(backend, "deepseek_chat", return_value=ai_result) as chat:
            status, generated = self.request("POST", "/api/daily-summary", {
                "date": summary_date,
                "generate_ai": True,
            })
        self.assertEqual(status, 200)
        self.assertEqual(generated["ai_outline"], ["完成发布前回归"])
        prompt_data = json.loads(chat.call_args.args[0][1]["content"])
        self.assertEqual(prompt_data["completed_tasks"], [])
        self.assertEqual(prompt_data["completed_subtasks"][0]["parent_task"], "准备发布版本")
        self.assertIn("登录、保存、导出", prompt_data["completed_subtasks"][0]["description"])
        self.assertIn("核心流程回归", prompt_data["completed_subtasks"][0]["parent_solution_or_process"])
        self.assertIn("登录、保存和导出", prompt_data["completed_subtasks"][0]["parent_notes"])
        status, backup = self.request("GET", "/api/backup")
        stored_subtask = next(item for item in backup["data"]["subtasks"] if item["id"] == subtask_id)
        self.assertIn("异常提示", stored_subtask["description"])

        # Re-applying the completed state must not move the original completion into another day.
        with mock.patch.object(backend, "now_iso", return_value="2030-05-22T09:00:00+08:00"):
            status, task = self.request("PATCH", f"/api/subtasks/{subtask_id}", {
                "is_completed": True,
            })
        self.assertEqual(status, 200)
        self.assertEqual(task["subtasks"][0]["completed_at"], completed_at)
        status, next_day = self.request("GET", "/api/daily-summary?date=2030-05-22")
        self.assertEqual(status, 200)
        self.assertEqual(next_day["subtasks"], [])

    def test_daily_issue_stays_separate_until_explicit_conversion(self) -> None:
        issue_date = "2030-05-19"
        status, before = self.request("GET", "/api/tasks")
        self.assertEqual(status, 200)

        status, issue = self.request("POST", "/api/daily-issues", {
            "date": issue_date,
            "content": "客户接口权限仍未开通，需要确认授权范围。",
        })
        self.assertEqual(status, 201)
        self.assertEqual(issue["status"], "open")
        self.assertFalse(issue["is_converted"])

        status, issue_workspace = self.request("GET", "/api/daily-issues?status=open")
        self.assertEqual(status, 200)
        self.assertTrue(any(item["id"] == issue["id"] for item in issue_workspace))

        status, unchanged = self.request("GET", "/api/tasks")
        self.assertEqual(len(unchanged), len(before))
        status, later_summary = self.request("GET", "/api/daily-summary?date=2030-05-22")
        self.assertTrue(any(item["id"] == issue["id"] for item in later_summary["issues"]))

        status, converted = self.request("POST", f"/api/daily-issues/{issue['id']}/convert")
        self.assertEqual(status, 201)
        self.assertTrue(converted["created"])
        self.assertEqual(converted["task"]["status"], "todo")
        self.assertIn("待解决问题", converted["task"]["tags"])
        self.assertIn(issue_date, converted["task"]["description"])
        status, converted_list = self.request("GET", "/api/daily-issues?status=converted")
        self.assertEqual([item["id"] for item in converted_list], [issue["id"]])

        status, repeated = self.request("POST", f"/api/daily-issues/{issue['id']}/convert")
        self.assertEqual(status, 201)
        self.assertFalse(repeated["created"])
        self.assertEqual(repeated["task"]["id"], converted["task"]["id"])

        status, backup = self.request("GET", "/api/backup")
        self.assertTrue(any(item["id"] == issue["id"] for item in backup["data"]["daily_issues"]))

        status, _ = self.request("DELETE", f"/api/tasks/{converted['task']['id']}")
        self.assertEqual(status, 200)
        status, reopened = self.request("GET", "/api/daily-summary?date=2030-05-22")
        reopened_issue = next(item for item in reopened["issues"] if item["id"] == issue["id"])
        self.assertEqual(reopened_issue["status"], "converted")
        self.assertEqual(reopened_issue["converted_task_id"], converted["task"]["id"])
        status, recycle = self.request("GET", "/api/recycle-bin")
        self.assertTrue(any(item["id"] == converted["task"]["id"] for item in recycle["items"]))
        status, _ = self.request("POST", f"/api/recycle-bin/task/{converted['task']['id']}/restore", {})
        self.assertEqual(status, 200)
        status, _ = self.request("DELETE", f"/api/tasks/{converted['task']['id']}")
        status, _ = self.request("DELETE", f"/api/recycle-bin/task/{converted['task']['id']}")
        self.assertEqual(status, 200)
        status, reopened = self.request("GET", "/api/daily-summary?date=2030-05-22")
        reopened_issue = next(item for item in reopened["issues"] if item["id"] == issue["id"])
        self.assertEqual(reopened_issue["status"], "open")
        self.assertIsNone(reopened_issue["converted_task_id"])

        status, result = self.request("DELETE", f"/api/daily-issues/{issue['id']}")
        self.assertEqual((status, result), (200, {"ok": True}))

    def test_projects_group_tasks_issues_summaries_and_export_reports(self) -> None:
        status, project = self.request("POST", "/api/projects", {
            "name": "发布项目", "description": "项目分组回归测试", "color": "#2563eb",
        })
        self.assertEqual(status, 201)
        project_id = project["id"]

        status, task = self.request("POST", "/api/tasks", {
            "title": "完成项目发布", "status": "done", "priority": "high",
            "project_id": project_id, "completed_at": "2031-02-03T18:00:00+08:00",
        })
        self.assertEqual(status, 201)
        self.assertEqual(task["project"]["name"], "发布项目")

        status, tagged_task = self.request("POST", "/api/tasks", {
            "title": "整理发布说明", "tags": ["发布"],
        })
        self.assertEqual(status, 201)
        status, assigned = self.request("POST", "/api/tasks/batch", {
            "ids": [tagged_task["id"]], "action": "update", "changes": {"project_id": project_id},
        })
        self.assertEqual(status, 200)
        self.assertEqual(assigned["updated"], 1)
        self.assertEqual(assigned["tasks"][0]["project_id"], project_id)

        status, issue = self.request("POST", "/api/daily-issues", {
            "date": "2031-02-03", "content": "发布环境仍需确认", "project_id": project_id,
        })
        self.assertEqual(status, 201)
        self.assertEqual(issue["project_id"], project_id)

        status, _ = self.request("POST", "/api/daily-summary", {
            "date": "2031-02-03", "manual_notes": "完成项目发布流程", "confirm": True,
        })
        self.assertEqual(status, 200)
        status, projects = self.request("GET", "/api/projects")
        grouped = next(item for item in projects if item["id"] == project_id)
        self.assertEqual(grouped["task_count"], 2)
        self.assertEqual(grouped["open_issue_count"], 1)

        markdown, markdown_type, markdown_name = backend.export_report("markdown", project_id)
        csv_content, csv_type, _ = backend.export_report("csv", project_id)
        pdf, pdf_type, pdf_name = backend.export_report("pdf", project_id)
        self.assertIn("完成项目发布".encode("utf-8"), markdown)
        self.assertIn("text/markdown", markdown_type)
        self.assertTrue(markdown_name.endswith(".md"))
        self.assertIn("text/csv", csv_type)
        self.assertIn("完成项目发布".encode("utf-8"), csv_content)
        self.assertEqual(pdf_type, "application/pdf")
        self.assertTrue(pdf.startswith(b"%PDF"))
        self.assertTrue(pdf_name.endswith(".pdf"))

        status, converted = self.request("POST", f"/api/daily-issues/{issue['id']}/convert")
        self.assertEqual(status, 201)
        self.assertEqual(converted["task"]["project_id"], project_id)

        status, _ = self.request("DELETE", f"/api/projects/{project_id}")
        self.assertEqual(status, 200)
        status, tasks = self.request("GET", "/api/tasks")
        self.assertEqual(next(item for item in tasks if item["id"] == task["id"])["project_id"], project_id)
        self.assertIsNone(next(item for item in tasks if item["id"] == task["id"])["project"])
        self.assertEqual(next(item for item in tasks if item["id"] == tagged_task["id"])["project_id"], project_id)
        status, issues = self.request("GET", "/api/daily-issues?status=all")
        self.assertEqual(next(item for item in issues if item["id"] == issue["id"])["project_id"], project_id)
        status, recycle = self.request("GET", "/api/recycle-bin")
        self.assertTrue(any(item["type"] == "project" and item["id"] == project_id for item in recycle["items"]))
        status, _ = self.request("POST", f"/api/recycle-bin/project/{project_id}/restore", {})
        self.assertEqual(status, 200)
        status, tasks = self.request("GET", "/api/tasks")
        self.assertEqual(next(item for item in tasks if item["id"] == task["id"])["project"]["name"], "发布项目")
        status, _ = self.request("DELETE", f"/api/projects/{project_id}")
        status, _ = self.request("DELETE", f"/api/recycle-bin/project/{project_id}")
        self.assertEqual(status, 200)
        status, tasks = self.request("GET", "/api/tasks")
        self.assertIsNone(next(item for item in tasks if item["id"] == task["id"])["project_id"])

    def test_project_tag_auto_assignment_toggle_and_existing_collection(self) -> None:
        status, existing = self.request("POST", "/api/tasks", {
            "title": "补充历史文档", "tags": ["文档"],
        })
        self.assertEqual(status, 201)
        self.assertIsNone(existing["project_id"])

        status, broad = self.request("POST", "/api/projects", {
            "name": "发布事项", "color": "#2563eb", "auto_tags": ["发布"],
            "auto_assign_enabled": True,
        })
        self.assertEqual(status, 201)
        self.assertTrue(broad["auto_assign_enabled"])
        self.assertEqual(broad["auto_tags"], ["发布"])
        status, specific = self.request("POST", "/api/projects", {
            "name": "发布文档", "color": "#7c3aed", "auto_tags": ["发布", "文档"],
            "auto_assign_enabled": True,
        })
        self.assertEqual(status, 201)

        status, matched = self.request("POST", "/api/tasks", {
            "title": "编写新版发布说明", "tags": ["发布", "文档"],
        })
        self.assertEqual(status, 201)
        self.assertEqual(matched["project_id"], specific["id"])
        status, activities = self.request("GET", f"/api/tasks/{matched['id']}/activities")
        self.assertEqual(status, 200)
        self.assertTrue(any(item["action"] == "project_auto_assigned" for item in activities))

        status, broad_only = self.request("POST", "/api/tasks", {
            "title": "准备发布检查", "tags": ["发布"],
        })
        self.assertEqual(status, 201)
        self.assertEqual(broad_only["project_id"], broad["id"])

        status, manual = self.request("POST", "/api/tasks", {
            "title": "手动指定项目", "tags": ["发布", "文档"], "project_id": broad["id"],
        })
        self.assertEqual(status, 201)
        self.assertEqual(manual["project_id"], broad["id"])

        status, later_tagged = self.request("POST", "/api/tasks", {"title": "稍后补标签"})
        self.assertEqual(status, 201)
        status, later_tagged = self.request("PATCH", f"/api/tasks/{later_tagged['id']}", {
            "tags": ["发布", "文档"],
        })
        self.assertEqual(status, 200)
        self.assertEqual(later_tagged["project_id"], specific["id"])

        status, specific = self.request("PATCH", f"/api/projects/{specific['id']}", {
            "auto_assign_enabled": False,
        })
        self.assertEqual(status, 200)
        self.assertFalse(specific["auto_assign_enabled"])
        self.assertEqual(specific["auto_tags"], ["发布", "文档"])
        status, while_disabled = self.request("POST", "/api/tasks", {
            "title": "关闭期间新增的文档", "tags": ["文档"],
        })
        self.assertEqual(status, 201)
        self.assertIsNone(while_disabled["project_id"])

        status, specific = self.request("PATCH", f"/api/projects/{specific['id']}", {
            "auto_assign_enabled": True,
        })
        self.assertEqual(status, 200)
        status, collected = self.request("POST", f"/api/projects/{specific['id']}/auto-assign", {})
        self.assertEqual(status, 200)
        self.assertGreaterEqual(collected["assigned"], 2)
        self.assertTrue({existing["id"], while_disabled["id"]}.issubset(set(collected["task_ids"])))
        self.request("PATCH", f"/api/projects/{broad['id']}", {"auto_assign_enabled": False})
        self.request("PATCH", f"/api/projects/{specific['id']}", {"auto_assign_enabled": False})

    def test_issue_management_details_analysis_attachments_links_and_batch(self) -> None:
        status, related_task = self.request("POST", "/api/tasks", {"title": "跟进客户授权"})
        self.assertEqual(status, 201)
        status, before_tasks = self.request("GET", "/api/tasks")

        status, issue = self.request("POST", "/api/daily-issues", {
            "date": "2030-05-20",
            "content": "生产环境接口持续返回 403，需要确认权限链路。",
            "severity": "blocking",
            "tags": ["接口", "客户"],
            "follow_up_at": "2025-05-21T09:00:00+08:00",
        })
        self.assertEqual(status, 201)
        self.assertEqual(issue["severity"], "blocking")
        self.assertEqual(issue["tags"], ["接口", "客户"])
        self.assertTrue(issue["follow_up_due"])
        self.assertEqual(len(before_tasks), len(self.request("GET", "/api/tasks")[1]))

        status, issue = self.request("PATCH", f"/api/daily-issues/{issue['id']}", {
            "status": "investigating",
            "severity": "high",
            "tags": "接口, 客户, 权限",
            "solution": "正在核对网关与账号权限。",
        })
        self.assertEqual(status, 200)
        self.assertEqual(issue["status"], "investigating")
        self.assertIn("权限", issue["tags"])

        status, issue = self.request("POST", f"/api/daily-issues/{issue['id']}/updates", {
            "content": "已确认请求到达网关，正在核对角色配置。",
        })
        self.assertEqual(status, 201)
        self.assertEqual(len(issue["updates"]), 1)
        update_id = issue["updates"][0]["id"]

        image = b"fake-png-content"
        status, issue = self.request("POST", f"/api/daily-issues/{issue['id']}/attachments", {
            "kind": "file", "name": "错误截图.png", "mime_type": "image/png",
            "data_base64": base64.b64encode(image).decode("ascii"),
        })
        self.assertEqual(status, 201)
        attachment = issue["attachments"][0]
        with urllib.request.urlopen(self.base_url + f"/api/daily-issue-attachments/{attachment['id']}/content") as response:
            self.assertEqual(response.read(), image)

        status, issue = self.request("POST", f"/api/daily-issues/{issue['id']}/attachments", {
            "kind": "link", "name": "接口文档", "url": "https://example.com/api-docs",
        })
        self.assertEqual(len(issue["attachments"]), 2)
        status, issue = self.request("POST", f"/api/daily-issues/{issue['id']}/links", {
            "task_id": related_task["id"],
        })
        self.assertEqual(issue["linked_tasks"][0]["task_id"], related_task["id"])

        ai_result = json.dumps({
            "summary": "权限链路可能存在配置缺失。",
            "possible_causes": ["角色未绑定"],
            "suggestions": ["核对网关角色映射"],
            "missing_info": ["账号实际角色"],
        }, ensure_ascii=False)
        with mock.patch.object(backend, "deepseek_chat", return_value=ai_result):
            status, issue = self.request("POST", f"/api/daily-issues/{issue['id']}/analyze", {})
        self.assertEqual(status, 200)
        self.assertIn("权限链路", issue["ai_analysis"]["summary"])
        self.assertEqual(len(before_tasks), len(self.request("GET", "/api/tasks")[1]))
        status, backup = self.request("GET", "/api/backup")
        self.assertTrue(backup["data"]["daily_issue_updates"])
        self.assertTrue(backup["data"]["daily_issue_attachments"])
        self.assertTrue(backup["data"]["daily_issue_task_links"])

        status, issue = self.request("PATCH", f"/api/daily-issues/{issue['id']}", {
            "status": "resolved", "solution": "补齐角色绑定后接口恢复。",
        })
        self.assertEqual(status, 200)
        self.assertIsNotNone(issue["resolved_at"])
        self.assertIsNotNone(issue["resolution_seconds"])

        status, second = self.request("POST", "/api/daily-issues", {
            "date": "2030-05-20", "content": "另一个待确认问题",
        })
        status, batch = self.request("POST", "/api/daily-issues/batch", {
            "ids": [second["id"]], "action": "update",
            "changes": {"status": "waiting", "severity": "high", "add_tag": "外部依赖"},
        })
        self.assertEqual(batch["updated"], 1)
        status, waiting = self.request("GET", "/api/daily-issues?status=waiting")
        updated_second = next(item for item in waiting if item["id"] == second["id"])
        self.assertEqual(updated_second["severity"], "high")
        self.assertIn("外部依赖", updated_second["tags"])

        status, third = self.request("POST", "/api/daily-issues", {
            "date": "2030-05-20", "content": "需要批量转任务的问题", "severity": "high",
        })
        status, converted_batch = self.request("POST", "/api/daily-issues/batch", {
            "ids": [third["id"]], "action": "convert",
        })
        self.assertEqual(converted_batch["converted"], 1)
        self.assertEqual(converted_batch["tasks"][0]["priority"], "high")

        status, issue = self.request("DELETE", f"/api/daily-issue-updates/{update_id}")
        self.assertEqual(issue["updates"], [])
        status, issue = self.request("DELETE", f"/api/daily-issues/{issue['id']}/links/{related_task['id']}")
        self.assertEqual(issue["linked_tasks"], [])
        status, issue = self.request("DELETE", f"/api/daily-issue-attachments/{attachment['id']}")
        self.assertEqual(len(issue["attachments"]), 1)

        status, batch = self.request("POST", "/api/daily-issues/batch", {
            "ids": [second["id"]], "action": "delete",
        })
        self.assertEqual(batch["deleted"], 1)

    def test_recycle_bin_restores_task_details_and_dashboard_aggregates(self) -> None:
        status, task = self.request("POST", "/api/tasks", {
            "title": "回收站完整恢复验证", "description": "保留详细说明", "solution": "保留解决过程",
            "priority": "urgent", "estimated_minutes": 30, "tags": ["回收站验证"],
        })
        self.assertEqual(status, 201)
        task_id = task["id"]
        status, task = self.request("POST", f"/api/tasks/{task_id}/subtasks", {"title": "保留子任务"})
        self.assertEqual(status, 201)
        status, task = self.request("PATCH", f"/api/tasks/{task_id}/notes", {"content": "保留任务笔记"})
        self.assertEqual(status, 200)
        status, task = self.request("POST", f"/api/tasks/{task_id}/attachments", {
            "kind": "link", "name": "保留附件链接", "url": "https://example.com/recycle",
        })
        self.assertEqual(status, 201)

        status, _ = self.request("DELETE", f"/api/tasks/{task_id}")
        self.assertEqual(status, 200)
        status, tasks = self.request("GET", "/api/tasks")
        self.assertFalse(any(item["id"] == task_id for item in tasks))
        status, recycle = self.request("GET", "/api/recycle-bin")
        self.assertEqual(status, 200)
        self.assertTrue(any(item["type"] == "task" and item["id"] == task_id for item in recycle["items"]))

        status, _ = self.request("POST", f"/api/recycle-bin/task/{task_id}/restore", {})
        self.assertEqual(status, 200)
        status, tasks = self.request("GET", "/api/tasks")
        restored = next(item for item in tasks if item["id"] == task_id)
        self.assertEqual(restored["description"], "保留详细说明")
        self.assertEqual(restored["solution"], "保留解决过程")
        self.assertEqual(restored["notes"], "保留任务笔记")
        self.assertEqual(restored["subtasks"][0]["title"], "保留子任务")
        self.assertEqual(restored["attachments"][0]["name"], "保留附件链接")

        status, dashboard = self.request("GET", "/api/dashboard")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(dashboard["counts"]["open_tasks"], 1)
        self.assertEqual(len(dashboard["trend"]), 7)
        self.assertTrue(any(tag["name"] == "回收站验证" for tag in dashboard["top_tags"]))
        self.assertIn("urgent", dashboard["priorities"])

    def test_task_activity_timeline_records_and_restores_history(self) -> None:
        status, task = self.request("POST", "/api/tasks", {"title": "验证任务操作时间线"})
        self.assertEqual(status, 201)
        task_id = task["id"]
        status, task = self.request("PATCH", f"/api/tasks/{task_id}", {"status": "doing", "priority": "high"})
        self.assertEqual(status, 200)
        status, task = self.request("PATCH", f"/api/tasks/{task_id}/notes", {"content": "补充过程记录"})
        status, task = self.request("POST", f"/api/tasks/{task_id}/subtasks", {"title": "检查时间线"})
        subtask_id = task["subtasks"][0]["id"]
        status, task = self.request("PATCH", f"/api/subtasks/{subtask_id}", {"is_completed": True})
        status, task = self.request("POST", f"/api/tasks/{task_id}/attachments", {
            "kind": "link", "name": "时间线参考", "url": "https://example.com/timeline",
        })
        self.assertEqual(status, 201)

        status, activities = self.request("GET", f"/api/tasks/{task_id}/activities")
        self.assertEqual(status, 200)
        actions = {item["action"] for item in activities}
        self.assertTrue({"created", "updated", "notes_updated", "subtask_added", "subtask_completed", "attachment_added"}.issubset(actions))
        self.assertTrue(any("优先级" in item["content"] for item in activities))

        status, _ = self.request("DELETE", f"/api/tasks/{task_id}")
        status, _ = self.request("POST", f"/api/recycle-bin/task/{task_id}/restore", {})
        self.assertEqual(status, 200)
        status, activities = self.request("GET", f"/api/tasks/{task_id}/activities")
        self.assertEqual([item["action"] for item in activities[:2]], ["restored", "deleted"])
        status, backup = self.request("GET", "/api/backup")
        self.assertTrue(any(item["task_id"] == task_id for item in backup["data"]["task_activities"]))

    def test_weekly_and_monthly_reports_use_detailed_task_context(self) -> None:
        report_date = "2032-03-09"
        status, task = self.request("POST", "/api/tasks", {
            "title": "完成周期报告聚合", "description": "聚合任务详细内容与周期数据",
            "solution": "按日期范围读取解决过程、计时和每日总结", "status": "done",
            "completed_at": report_date + "T18:00:00+08:00", "estimated_minutes": 60,
        })
        self.assertEqual(status, 201)
        status, task = self.request("PATCH", f"/api/tasks/{task['id']}/notes", {"content": "验证月报提示词内容完整"})
        status, task = self.request("POST", f"/api/tasks/{task['id']}/subtasks", {"title": "完成聚合测试"})
        with mock.patch.object(backend, "now_iso", return_value=report_date + "T17:30:00+08:00"):
            status, task = self.request("PATCH", f"/api/subtasks/{task['subtasks'][0]['id']}", {"is_completed": True})
        status, issue = self.request("POST", "/api/daily-issues", {
            "date": report_date, "content": "周期报告数据源需确认", "severity": "high",
        })
        status, issue = self.request("PATCH", f"/api/daily-issues/{issue['id']}", {
            "status": "resolved", "solution": "补齐所有数据源后完成验证",
        })
        status, _ = self.request("POST", "/api/daily-summary", {
            "date": report_date, "manual_notes": "确认周期报告聚合完成", "confirm": True,
        })
        with backend.db() as conn:
            conn.execute(
                "INSERT INTO time_entries(id,task_id,started_at,ended_at,duration_seconds) VALUES(?,?,?,?,?)",
                ("report-time-entry", task["id"], report_date + "T15:00:00+08:00",
                 report_date + "T16:00:00+08:00", 3600),
            )

        status, report = self.request("GET", "/api/period-report?type=month&key=2032-03")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(report["stats"]["completed_items"], 2)
        self.assertEqual(report["stats"]["total_seconds"], 3600)
        self.assertTrue(any(item["date"] == report_date for item in report["summaries"]))

        ai_result = json.dumps({
            "outline": ["完成周期报告数据聚合"],
            "details": "本月完成了任务、解决过程、计时、问题和每日总结的统一聚合。",
        }, ensure_ascii=False)
        with mock.patch.object(backend, "deepseek_chat", return_value=ai_result) as chat:
            status, generated = self.request("POST", "/api/period-report", {
                "type": "month", "key": "2032-03", "generate_ai": True,
            })
        self.assertEqual(status, 200)
        self.assertEqual(generated["ai_outline"], ["完成周期报告数据聚合"])
        prompt_data = json.loads(chat.call_args.args[0][1]["content"])
        self.assertIn("按日期范围读取解决过程", prompt_data["completed_tasks"][0]["solution_or_process"])
        self.assertIn("验证月报提示词", prompt_data["completed_tasks"][0]["notes"])
        self.assertEqual(prompt_data["time_distribution"][0]["minutes"], 60.0)
        status, saved = self.request("GET", "/api/period-report?type=month&key=2032-03")
        self.assertEqual(saved["ai_details"], generated["ai_details"])
        self.assertEqual(backend.period_bounds("week", "2032-W11")[:2], ("2032-03-08", "2032-03-14"))

    def test_tag_history_can_be_selected_and_deleted_without_changing_tasks(self) -> None:
        tag_name = "历史候选标签"
        status, task = self.request("POST", "/api/tasks", {
            "title": "验证标签历史",
            "tags": [tag_name],
        })
        self.assertEqual(status, 201)

        status, tags = self.request("GET", "/api/tags")
        self.assertEqual(status, 200)
        saved = next(item for item in tags if item["name"] == tag_name)
        self.assertGreaterEqual(saved["usage_count"], 1)

        status, result = self.request("DELETE", "/api/tags/" + quote(tag_name))
        self.assertEqual((status, result), (200, {"ok": True}))
        status, tags = self.request("GET", "/api/tags")
        self.assertNotIn(tag_name, [item["name"] for item in tags])

        status, tasks = self.request("GET", "/api/tasks")
        unchanged = next(item for item in tasks if item["id"] == task["id"])
        self.assertIn(tag_name, unchanged["tags"])

    def test_knowledge_articles_support_markdown_search_data_and_backup(self) -> None:
        markdown = "# MD5 文件内容获取\n\n| 入参 | 类型 |\n| --- | --- |\n| fileinfo | 数组 |\n\n```text\n主代码 → MD5内容获取\n```"
        status, article = self.request("POST", "/api/knowledge", {
            "title": "MD5 文件内容获取接口使用方式",
            "category": "工作流接口",
            "tags": ["MD5", "文件解析", "接口"],
            "content": markdown,
        })
        self.assertEqual(status, 201)
        self.assertEqual(article["category"], "工作流接口")
        self.assertEqual(article["tags"], ["MD5", "文件解析", "接口"])
        self.assertIn("```text", article["content"])

        status, articles = self.request("GET", "/api/knowledge")
        self.assertEqual(status, 200)
        self.assertTrue(any(item["id"] == article["id"] for item in articles))
        status, updated = self.request("PATCH", f"/api/knowledge/{article['id']}", {
            "content": markdown + "\n\n测试环境与生产环境按 test 参数切换。",
        })
        self.assertEqual(status, 200)
        self.assertIn("test 参数", updated["content"])

        status, backup = self.request("GET", "/api/backup")
        stored = next(item for item in backup["data"]["knowledge_articles"] if item["id"] == article["id"])
        self.assertIn("MD5 文件内容获取", stored["title"])
        status, result = self.request("DELETE", f"/api/knowledge/{article['id']}")
        self.assertEqual((status, result["ok"]), (200, True))

    def test_subtask_order_can_be_changed_and_persists(self) -> None:
        status, task = self.request("POST", "/api/tasks", {"title": "安排上线步骤"})
        self.assertEqual(status, 201)
        task_id = task["id"]
        for title in ("准备发布包", "执行数据库迁移", "检查线上状态"):
            status, task = self.request("POST", f"/api/tasks/{task_id}/subtasks", {"title": title})
            self.assertEqual(status, 201)

        original_ids = [item["id"] for item in task["subtasks"]]
        reordered_ids = [original_ids[2], original_ids[0], original_ids[1]]
        status, task = self.request("POST", f"/api/tasks/{task_id}/subtasks/reorder", {
            "ids": reordered_ids,
        })
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in task["subtasks"]], reordered_ids)
        self.assertEqual([item["position"] for item in task["subtasks"]], [0, 1, 2])

        status, persisted = self.request("GET", f"/api/tasks/{task_id}/subtasks")
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in persisted], reordered_ids)

        status, error = self.request("POST", f"/api/tasks/{task_id}/subtasks/reorder", {
            "ids": reordered_ids[:-1],
        })
        self.assertEqual(status, 400)
        self.assertIn("全部子任务", error["error"])
        status, persisted = self.request("GET", f"/api/tasks/{task_id}/subtasks")
        self.assertEqual([item["id"] for item in persisted], reordered_ids)

        status, activities = self.request("GET", f"/api/tasks/{task_id}/activities")
        self.assertEqual(status, 200)
        self.assertIn("subtask_reordered", {item["action"] for item in activities})

    def test_timer_is_attributed_to_first_ordered_incomplete_subtask(self) -> None:
        status, task = self.request("POST", "/api/tasks", {"title": "执行发布流程"})
        self.assertEqual(status, 201)
        task_id = task["id"]
        for title in ("准备环境", "执行发布", "验证结果"):
            status, task = self.request("POST", f"/api/tasks/{task_id}/subtasks", {"title": title})
            self.assertEqual(status, 201)
        by_title = {item["title"]: item["id"] for item in task["subtasks"]}
        status, task = self.request("PATCH", f"/api/subtasks/{by_title['准备环境']}", {"is_completed": True})
        self.assertEqual(status, 200)
        ordered_ids = [by_title["验证结果"], by_title["准备环境"], by_title["执行发布"]]
        status, task = self.request("POST", f"/api/tasks/{task_id}/subtasks/reorder", {"ids": ordered_ids})
        self.assertEqual(status, 200)

        with mock.patch.object(backend, "now_iso", return_value="2033-06-01T09:00:00+08:00"):
            status, started = self.request("POST", f"/api/tasks/{task_id}/timer/start")
        self.assertEqual(status, 200)
        self.assertEqual(started["task"]["active_timer"]["subtask_id"], by_title["验证结果"])
        active_subtask = next(item for item in started["task"]["subtasks"] if item["id"] == by_title["验证结果"])
        self.assertIsNotNone(active_subtask["active_timer"])

        with mock.patch.object(backend, "now_iso", return_value="2033-06-01T09:01:15+08:00"):
            status, switched = self.request("PATCH", f"/api/subtasks/{by_title['验证结果']}", {
                "is_completed": True,
            })
        self.assertEqual(status, 200)
        switched_subtasks = {item["title"]: item for item in switched["subtasks"]}
        self.assertEqual(switched_subtasks["验证结果"]["actual_seconds"], 75)
        self.assertIsNotNone(switched_subtasks["执行发布"]["active_timer"])
        self.assertEqual(switched["active_timer"]["subtask_id"], by_title["执行发布"])

        with mock.patch.object(backend, "now_iso", return_value="2033-06-01T09:02:00+08:00"):
            status, stopped = self.request("POST", f"/api/tasks/{task_id}/timer/stop")
        self.assertEqual(status, 200)
        self.assertEqual(stopped["task"]["actual_seconds"], 120)
        subtasks = {item["title"]: item for item in stopped["task"]["subtasks"]}
        self.assertEqual(subtasks["验证结果"]["actual_seconds"], 75)
        self.assertEqual(subtasks["执行发布"]["actual_seconds"], 45)
        self.assertIsNone(subtasks["验证结果"]["active_timer"])

        status, backup = self.request("GET", "/api/backup")
        entries = [item for item in backup["data"]["time_entries"] if item["task_id"] == task_id]
        self.assertEqual({entry["subtask_id"] for entry in entries}, {by_title["验证结果"], by_title["执行发布"]})

    def test_subtasks_progress_and_persistent_timer(self) -> None:
        status, task = self.request("POST", "/api/tasks", {"title": "实现桌面功能"})
        self.assertEqual(status, 201)
        task_id = task["id"]

        status, task = self.request("POST", f"/api/tasks/{task_id}/subtasks", {"title": "完成托盘入口"})
        self.assertEqual(status, 201)
        self.assertEqual(task["subtask_progress"], {"completed": 0, "total": 1})
        subtask_id = task["subtasks"][0]["id"]

        status, task = self.request("PATCH", f"/api/subtasks/{subtask_id}", {"is_completed": True})
        self.assertEqual(status, 200)
        self.assertEqual(task["subtask_progress"], {"completed": 1, "total": 1})

        status, result = self.request("POST", f"/api/tasks/{task_id}/timer/start")
        self.assertEqual(status, 200)
        self.assertEqual(result["task"]["status"], "current")
        self.assertIsNotNone(result["task"]["active_timer"])

        status, second = self.request("POST", "/api/tasks", {"title": "并行处理另一个任务"})
        self.assertEqual(status, 201)
        second_id = second["id"]
        status, second_result = self.request("POST", f"/api/tasks/{second_id}/timer/start")
        self.assertEqual(status, 200)
        self.assertEqual(second_result["task"]["status"], "current")

        status, active = self.request("GET", "/api/timers/active")
        self.assertEqual(status, 200)
        self.assertEqual(active["timer"]["task_id"], task_id)
        self.assertEqual({item["task_id"] for item in active["timers"]}, {task_id, second_id})

        status, paused = self.request("POST", "/api/timers/pause-all")
        self.assertEqual(status, 200)
        self.assertEqual(paused["paused_count"], 2)
        self.assertEqual(paused["timers"], [])
        self.assertEqual(set(paused["paused_task_ids"]), {task_id, second_id})
        self.assertTrue(paused["can_resume"])
        status, paused_state = self.request("GET", "/api/timers/active")
        self.assertEqual(paused_state["timers"], [])
        self.assertEqual(set(paused_state["paused_task_ids"]), {task_id, second_id})

        status, resumed = self.request("POST", "/api/timers/resume-all")
        self.assertEqual(status, 200)
        self.assertEqual(resumed["resumed_count"], 2)
        self.assertEqual({item["task_id"] for item in resumed["timers"]}, {task_id, second_id})
        self.assertEqual(resumed["paused_task_ids"], [])
        self.assertFalse(resumed["can_resume"])

        status, result = self.request("POST", f"/api/tasks/{task_id}/timer/stop")
        self.assertEqual(status, 200)
        self.assertIsNone(result["task"]["active_timer"])
        self.assertEqual(result["task"]["status"], "doing")
        self.assertGreaterEqual(result["task"]["actual_seconds"], 1)

        status, active = self.request("GET", "/api/timers/active")
        self.assertEqual([item["task_id"] for item in active["timers"]], [second_id])
        status, second_result = self.request("POST", f"/api/tasks/{second_id}/timer/stop")
        self.assertEqual(status, 200)
        self.assertEqual(second_result["task"]["status"], "doing")

        status, task = self.request("DELETE", f"/api/subtasks/{subtask_id}")
        self.assertEqual(status, 200)
        self.assertEqual(task["subtask_progress"]["total"], 0)


class ValidationTests(unittest.TestCase):
    def test_structured_daily_summary_accepts_fast_model_variants(self) -> None:
        result = backend.structured_daily_summary(
            '以下是结果：{"outline":[{"title":"完成接口联调"}],'
            '"details":[{"heading":"接口联调","content":"完成保存与查询验证。"}]}'
        )
        self.assertEqual(result["outline"], ["完成接口联调"])
        self.assertEqual(result["details"], "【接口联调】\n完成保存与查询验证。")

    def test_legacy_daily_summary_only_keeps_today_content(self) -> None:
        result = backend.structured_daily_summary(
            "今日成果：完成接口和页面联调。\n做得好的：沟通顺畅。\n明日建议：继续测试。"
        )
        self.assertEqual(result["details"], "完成接口和页面联调。")
        self.assertNotIn("明日", json.dumps(result, ensure_ascii=False))

    def test_estimate_and_tags_are_normalized(self) -> None:
        clean = backend.validate_task({
            "title": "  整理收件箱  ",
            "estimated_minutes": "15",
            "tags": ["工作"],
        })
        self.assertEqual(clean["title"], "整理收件箱")
        self.assertEqual(clean["estimated_minutes"], 15)
        self.assertEqual(json.loads(clean["tags"]), ["工作"])


if __name__ == "__main__":
    unittest.main()
