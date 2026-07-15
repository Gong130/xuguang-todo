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

    def test_invalid_task_is_rejected(self) -> None:
        status, result = self.request("POST", "/api/tasks", {"title": "", "priority": "impossible"})
        self.assertEqual(status, 400)
        self.assertIn("error", result)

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
        secret = "sk-test-secret-1234"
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
            "status": "done",
            "priority": "high",
            "estimated_minutes": 45,
            "completed_at": summary_date + "T19:30:00+08:00",
        })
        self.assertEqual(status, 201)

        status, summary = self.request("GET", f"/api/daily-summary?date={summary_date}")
        self.assertEqual(status, 200)
        self.assertEqual(summary["stats"]["completed_count"], 1)
        self.assertEqual(summary["stats"]["estimated_minutes"], 45)
        self.assertEqual(summary["tasks"][0]["id"], task["id"])

        with mock.patch.object(backend, "deepseek_chat", return_value="今日成果：完成总结功能。\n做得好的：专注。\n明日建议：继续测试。"):
            status, summary = self.request("POST", "/api/daily-summary", {
                "date": summary_date,
                "manual_notes": "实现过程顺利",
                "tomorrow_plan": "继续完善体验",
                "generate_ai": True,
            })
        self.assertEqual(status, 200)
        self.assertEqual(summary["manual_notes"], "实现过程顺利")
        self.assertIn("今日成果", summary["ai_summary"])

        status, saved = self.request("GET", f"/api/daily-summary?date={summary_date}")
        self.assertEqual(status, 200)
        self.assertEqual(saved["tomorrow_plan"], "继续完善体验")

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
