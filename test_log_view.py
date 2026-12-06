"""Offline web-log regressions; never import or start the production bot."""

import ast
import asyncio
from contextvars import ContextVar
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from log_view import LOG_RECORD_LIMIT, parse_recent_logs, read_recent_logs


def line(message, stamp="2026-11-14 09:00:00,123", level="INFO"):
    return f"{stamp} {level} __main__: {message}"


class LogParserTests(unittest.TestCase):
    def test_compact_review_columns(self):
        record = parse_recent_logs(line("发言 | 测试昵称 | 正常 | provider/model | 0.123s"))["records"][0]
        self.assertEqual([record[key] for key in ("timestamp", "kind", "nickname", "verdict", "detail", "elapsed")],
                         ["2026-11-14 09:00:00,123", "发言", "测试昵称", "正常", "provider/model", "0.123s"])
        self.assertTrue(record["audit"])
        self.assertEqual(record["content"], "")
        self.assertEqual(record["tone"], "success")
        self.assertEqual((record["group"], record["group_id"]), ("", ""))

    def test_group_context_fields_and_original_are_preserved(self):
        context = {"id": "-1001234567890", "name": "测试群组"}
        raw = line("发言 | 测试昵称 | 正常 | provider/model | 0.123s | 群组=" + json.dumps(context, ensure_ascii=False))
        record = parse_recent_logs(raw)["records"][0]
        self.assertEqual((record["group"], record["group_id"]), (context["name"], context["id"]))
        self.assertEqual((record["kind"], record["nickname"], record["elapsed"]), ("发言", "测试昵称", "0.123s"))
        self.assertEqual(record["raw"], raw)

    def test_appended_trace_token_does_not_hide_group_name(self):
        # CorrelationFilter appends trace_id to the whole record; with no 内容=
        # suffix the token landed inside the 群组= JSON and json.loads failed,
        # so the web log showed "未记录" even though the log carried a group.
        context = {"id": "-1002678342338", "name": "公益代理群"}
        trace = "a1b2c3d4e5f60718293a4b5c"
        for message in (
            f"进群 | 新成员 | 待复核 | - | 1.945s | 群组={json.dumps(context, ensure_ascii=False)} trace_id={trace}",
            f"发言 | 老成员 | 跳过审核 | - | 0.000s | 群组={json.dumps(context, ensure_ascii=False)} trace_id={trace}",
            f"发言 | 成员 | 广告 | - | 3.140s | 群组={json.dumps(context, ensure_ascii=False)} | 内容=招募兼职 trace_id={trace}",
        ):
            with self.subTest(message=message):
                record = parse_recent_logs(line(message))["records"][0]
                self.assertEqual(record["group"], context["name"])
                self.assertEqual(record["group_id"], context["id"])
                self.assertIn(f"trace_id={trace}", record["raw"])

    def test_correlation_token_strip_is_precise_and_preserves_raw(self):
        context = {"id": "-100123", "name": "群组 trace_id=nothex 保留"}
        raw = line(f'进群 | 昵称 | 正常 | - | 0.200s | 群组={json.dumps(context, ensure_ascii=False)} trace_id=a1b2c3d4e5f60718293a4b5c')
        record = parse_recent_logs(raw)["records"][0]
        self.assertEqual(record["group"], context["name"])
        self.assertIn("trace_id=nothex", record["group"])
        self.assertIn("trace_id=a1b2c3d4e5f60718293a4b5c", record["raw"])

    def test_multiline_review_keeps_group_with_appended_trace(self):
        raw = line('进群 | 昵称\n第二行 | 待复核 | - | 2.747s | 群组={"id":"-100","name":"群A"} trace_id=a1b2c3d4e5f60718293a4b5c') + "\n额外详情"
        record = parse_recent_logs(raw)["records"][0]
        self.assertEqual(record["group"], "群A")
        self.assertEqual(record["group_id"], "-100")
        self.assertEqual(record["nickname"], "昵称\n第二行")
        self.assertIn("trace_id=a1b2c3d4e5f60718293a4b5c", record["raw"])

    def test_group_name_quotes_pipes_newlines_and_hostile_text(self):
        name = '<img src=x onerror="window.injected=1"> & "引号" \' | 群组=测试\\\n第二行\r\n末行'
        raw = line("进群 | 昵称 | 广告 | 模型 | 0.200s | 群组=" + json.dumps({"id": -100123, "name": name}, ensure_ascii=False))
        records = parse_recent_logs(raw)["records"]
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0]["group"], records[0]["group_id"]), (name, "-100123"))
        self.assertEqual(records[0]["raw"], raw)

    def test_invalid_group_metadata_does_not_hide_the_review(self):
        for context in ('{bad JSON}', '{"id":', '[]', 'null', 'true', 'not JSON', ''):
            with self.subTest(context=context):
                raw = line("进群 | 昵称 | 正常 | 模型 | 0.200s | 群组=" + context)
                record = parse_recent_logs(raw)["records"][0]
                self.assertEqual((record["kind"], record["verdict"], record["elapsed"]), ("进群", "正常", "0.200s"))
                self.assertTrue(record["audit"])
                self.assertEqual((record["group"], record["group_id"]), ("", ""))
                self.assertEqual(record["raw"], raw)

    def test_group_field_types_and_id_validation(self):
        cases = [("-100123", "-100123"), (-100123, "-100123"), (123, "123"), (0, "0"),
                 (None, ""), (True, ""), (1.25, ""), ([], ""), ({}, ""), ("123x", ""),
                 ("１２３", ""), ("1" * 21, ""), ("-1\n23", "")]
        for group_id, expected in cases:
            with self.subTest(group_id=group_id):
                raw = line("发言 | 昵称 | 正常 | 模型 | 0.200s | 群组=" + json.dumps({"id": group_id, "name": 123}))
                record = parse_recent_logs(raw)["records"][0]
                self.assertEqual(record["group_id"], expected)
                self.assertEqual(record["group"], "")
        record = parse_recent_logs(line('发言 | 昵称 | 正常 | 模型 | 0.200s | 群组={"name":"只记录群名"}'))["records"][0]
        self.assertEqual((record["group"], record["group_id"]), ("只记录群名", ""))

    def test_historical_groups_are_not_guessed_from_neighbors(self):
        raw = "\n".join((line('发言 | 同名昵称 | 正常 | 模型 | 0.200s | 群组={"id":"-100123","name":"群A"}'),
                         line("发言 | 同名昵称 | 正常 | 模型 | 0.200s", "2026-11-14 09:00:01,123"),
                         line("scheduler started", "2026-11-14 09:00:02,123")))
        records = parse_recent_logs(raw)["records"]
        self.assertEqual([(record["group"], record["group_id"]) for record in records], [("", ""), ("", ""), ("群A", "-100123")])

    def test_group_suffix_keeps_multiline_continuations_attached(self):
        raw = line('进群 | 昵称\n第二行 | 待复核 | 模型 | 0.200s | 群组={"id":"-100123","name":"群A"}') + "\n额外详情\n最终结尾"
        records = parse_recent_logs(raw)["records"]
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["nickname"], "昵称\n第二行")
        self.assertEqual(records[0]["group"], "群A")
        self.assertEqual(records[0]["raw"], raw)

    def test_latest_sixty_group_records_keep_descending_order(self):
        lines = [line(f'发言 | 昵称{i} | 正常 | 模型 | 0.200s | 群组={{"id":"-100{i}","name":"群{i}"}}',
                      f"2026-11-14 09:{i // 60:02d}:{i % 60:02d},123") for i in range(63)]
        data = parse_recent_logs("\n".join(lines))
        self.assertEqual([record["group"] for record in data["records"]], [f"群{i}" for i in range(62, 2, -1)])
        self.assertEqual(data["logs"], "\n".join(lines[-60:]))

    def test_all_compact_kinds_and_verdicts(self):
        for kind in ("进群", "发言", "杀神"):
            for verdict in ("正常", "广告", "待复核", "白名单", "白名单人", "白名单词", "跳过审核", "拦截"):
                with self.subTest(kind=kind, verdict=verdict):
                    record = parse_recent_logs(line(f"{kind} | 张三 | {verdict} | 原因 | 1.234s"))["records"][0]
                    self.assertEqual(record["kind"], kind)
                    self.assertEqual(record["verdict"], verdict)
                    self.assertTrue(record["audit"])

    def test_pipes_multiline_and_hostile_nickname_are_preserved(self):
        nickname = '<img src=x onerror="window.injected=1"> | 测试\n第二行'
        raw = line(f"进群 | {nickname} | 广告 | 模型 | 0.200s")
        record = parse_recent_logs(raw)["records"][0]
        self.assertEqual(record["nickname"], nickname)
        self.assertEqual(record["raw"], raw)

    def test_local_reasons_only_change_presentation(self):
        for detail, expected in (("-/whitelist", "白名单完全匹配"), ("-/history>5", "发言记录 > 5，跳过审核"),
                                 ("-/命中杀神", "命中杀神")):
            raw = line(f"发言 | 昵称 | 白名单 | {detail} | 0.000s")
            record = parse_recent_logs(raw)["records"][0]
            self.assertEqual(record["detail"], expected)
            self.assertEqual(record["raw"], raw)

    def test_newest_first_with_last_written_tie_break(self):
        raw = "\n".join([line("later", "2026-11-14 00:00:01,001"),
                         line("older", "2026-11-13 23:59:59,999"),
                         line("last written", "2026-11-14 00:00:01,001")])
        data = parse_recent_logs(raw)
        self.assertEqual([record["detail"] for record in data["records"]], ["last written", "later", "older"])
        self.assertEqual(data["logs"], raw)
        self.assertEqual(data["order"], "desc")

    def test_console_format_and_fractional_seconds(self):
        raw = "\n".join([line("one", "2026-11-14 00:00:01.1"),
                         "2026-11-14 00:00:01,011 - telegram.ext - WARNING - two",
                         line("three", "2026-11-14 00:00:01")])
        records = parse_recent_logs(raw)["records"]
        self.assertEqual([record["detail"] for record in records], ["one", "two", "three"])
        self.assertEqual(records[1]["module"], "telegram.ext")
        self.assertEqual(records[1]["severity"], "warning")

    def test_record_limit_does_not_cut_or_reverse_tracebacks(self):
        trace = line("请求失败", level="ERROR") + "\nTraceback (most recent call last):\n" + "\n".join(
            f'  File "test.py", line {index}' for index in range(80)) + "\nRuntimeError: 完整结尾"
        raw = line("older") + "\n" + trace + "\n" + line("newest", "2026-11-14 09:00:01,123")
        data = parse_recent_logs(raw, limit=2)
        self.assertEqual(len(data["records"]), 2)
        self.assertEqual(data["records"][1]["raw"], trace)
        self.assertEqual(data["records"][1]["detail"], "请求失败")
        self.assertEqual(data["records"][1]["severity"], "error")
        self.assertEqual(data["logs"], trace + "\n" + line("newest", "2026-11-14 09:00:01,123"))

    def test_error_and_legacy_audit_classification(self):
        for message, level, expected in (("审核 verdict=clear", "INFO", "info"),
                                         ("封禁黑名单用户", "WARNING", "warning"),
                                         ("请求失败\nValueError: 无效", "INFO", "error")):
            record = parse_recent_logs(line(message, level=level))["records"][0]
            self.assertEqual(record["severity"], expected)
        self.assertTrue(parse_recent_logs(line("审核 verdict=clear"))["records"][0]["audit"])
        self.assertFalse(parse_recent_logs(line("scheduler started"))["records"][0]["audit"])

    def test_god_sync_system_logs_mapped_to_god_identity(self):
        line = "2026-11-14 12:14:17,385 INFO __main__: ✅ 杀神黑名单同步完成: 成功拉取 100 条，新增 62 人，现有杀神黑名单总数: 13594 人"
        records = parse_recent_logs(line)["records"]
        self.assertEqual(len(records), 1)
        r = records[0]
        self.assertEqual(r["kind"], "杀神")
        self.assertEqual(r["nickname"], "杀神")
        self.assertEqual(r["group"], "杀神云端")
        self.assertTrue(r["audit"])

    def test_unstructured_record_remains_readable(self):
        raw = "old unstructured record\ncontinued detail"
        record = parse_recent_logs(raw)["records"][0]
        self.assertEqual(record["timestamp"], "")
        self.assertEqual(record["kind"], "系统")
        self.assertEqual(record["raw"], raw)

    def test_duplicate_ids_are_unique_and_stable_on_append(self):
        raw = line("same") + "\n" + line("same")
        ids = [record["id"] for record in parse_recent_logs(raw)["records"]]
        self.assertEqual(len(set(ids)), 2)
        appended = parse_recent_logs(raw + "\n" + line("new", "2026-11-14 09:01:00,000"))
        self.assertEqual([record["id"] for record in appended["records"]][1:], ids)

    def test_empty_and_limits(self):
        self.assertEqual(parse_recent_logs("\n  \n")["records"], [])
        self.assertEqual(parse_recent_logs("")["limit"], LOG_RECORD_LIMIT)
        for limit in (0, -1, 201):
            with self.assertRaises(ValueError):
                parse_recent_logs("", limit=limit)

    def test_reader_is_read_only_and_replaces_invalid_utf8(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "runtime.log"
            before = (line("first") + "\n").encode() + b"bad byte: \xff\n"
            path.write_bytes(before)
            data = read_recent_logs(path)
            self.assertIn("\ufffd", data["records"][0]["raw"])
            self.assertEqual(path.read_bytes(), before)


class ReviewLogFormatterTests(unittest.TestCase):
    def setUp(self):
        self.tree = ast.parse(Path(__file__).with_name("app.py").read_text("utf-8"))
        formatter = next(node for node in self.tree.body if isinstance(node, ast.FunctionDef) and node.name == "format_review_log")
        self.trace = ContextVar("offline_log_trace", default={"provider": "provider", "model": "model"})
        namespace = {"json": json, "AI_TRACE": self.trace}
        exec(compile(ast.Module(body=[formatter], type_ignores=[]), "<production formatter>", "exec"), namespace)
        self.format = namespace["format_review_log"]
        self.user = SimpleNamespace(id=123456, full_name="测试昵称", username="test_user")

    def test_no_chat_keeps_the_original_format_and_positional_trace(self):
        for kind in ("进群", "发言", "杀神"):
            with self.subTest(kind=kind):
                self.assertEqual(self.format(kind, self.user, "正常", 0.123), f"{kind} | 测试昵称 | 正常 | provider/model | 0.123s")
                self.assertEqual(self.format(kind, self.user, "正常", 0.0, {"provider": "-", "model": "whitelist"}),
                                 f"{kind} | 测试昵称 | 正常 | -/whitelist | 0.000s")

    def test_group_suffix_roundtrips_and_does_not_change_review_fields(self):
        chat = SimpleNamespace(id=-1001234567890, title='群组 "引号" | \' & \\ \n第二行\r\n末行')
        message = self.format("进群", self.user, "广告", 1.234, chat=chat)
        self.assertEqual(len(message.splitlines()), 1)
        group = json.loads(message.split(" | 群组=", 1)[1])
        self.assertEqual(group, {"id": str(chat.id), "name": chat.title})
        record = parse_recent_logs(line(message))["records"][0]
        self.assertEqual((record["group"], record["group_id"]), (chat.title, str(chat.id)))
        self.assertEqual((record["kind"], record["verdict"], record["detail"], record["elapsed"]), ("进群", "广告", "provider/model", "1.234s"))

    def test_unicode_line_separators_stay_in_one_log_record(self):
        chat = SimpleNamespace(id=-100123, title="群组\u0085下一行\u2028再一行\u2029结尾")
        message = self.format("发言", self.user, "正常", 0.0, chat=chat)
        self.assertEqual(len(message.splitlines()), 1)
        record = parse_recent_logs(line(message))["records"][0]
        self.assertEqual(record["group"], chat.title)

    def test_missing_chat_fields_are_empty_not_guessed(self):
        for chat, expected in ((SimpleNamespace(id=-100123, title=None), ("", "-100123")),
                               (SimpleNamespace(title="只有群名"), ("只有群名", "")),
                               (SimpleNamespace(), ("", ""))):
            with self.subTest(chat=chat):
                record = parse_recent_logs(line(self.format("发言", self.user, "正常", 0.0, chat=chat)))["records"][0]
                self.assertEqual((record["group"], record["group_id"]), expected)

    def test_each_event_uses_its_own_explicit_chat(self):
        for chat_id, title in ((-1001, "群A"), (-1002, "群B"), (-1001, "群A改名")):
            record = parse_recent_logs(line(self.format("发言", self.user, "正常", 0.0,
                                                       chat=SimpleNamespace(id=chat_id, title=title))))["records"][0]
            self.assertEqual((record["group"], record["group_id"]), (title, str(chat_id)))
        self.assertEqual(parse_recent_logs(line(self.format("发言", self.user, "正常", 0.0)))["records"][0]["group"], "")

    def test_all_review_logging_sites_pass_the_event_chat(self):
        calls = [node for node in ast.walk(self.tree) if isinstance(node, ast.Call) and
                 isinstance(node.func, ast.Name) and node.func.id == "format_review_log"]
        self.assertEqual(len(calls), 9)
        self.assertEqual(sorted(ast.literal_eval(call.args[0]) for call in calls), ["发言", "发言", "发言", "发言", "发言", "发言", "发言", "杀神", "进群"])
        for call in calls:
            with self.subTest(line=call.lineno):
                chat = next((keyword.value for keyword in call.keywords if keyword.arg == "chat"), None)
                self.assertIsInstance(chat, ast.Name)
                self.assertEqual(chat.id, "chat")


class LogEndpointTests(unittest.TestCase):
    def setUp(self):
        source = Path(__file__).with_name("app.py").read_text("utf-8")
        tree = ast.parse(source)
        handler = next(node for node in tree.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "handle_logs")
        self.reader = Mock(return_value=parse_recent_logs(line("offline fixture")))
        self.namespace = {
            "asyncio": asyncio, "read_recent_logs": self.reader, "LOG_RECORD_LIMIT": LOG_RECORD_LIMIT,
            "LOG_PATH": Path("not-a-real-log"), "is_authed": lambda request: True,
            "logger": SimpleNamespace(warning=Mock()),
            "web": SimpleNamespace(json_response=lambda body, status=200, headers=None: (body, status, headers)),
        }
        exec(compile(ast.Module(body=[handler], type_ignores=[]), "<production>", "exec"), self.namespace)

    def call(self):
        return asyncio.run(self.namespace["handle_logs"](object()))

    def test_session_required_before_reading(self):
        self.namespace["is_authed"] = lambda request: False
        body, status, _ = self.call()
        self.assertEqual(status, 401)
        self.assertEqual(body, {"error": "unauthorized"})
        self.reader.assert_not_called()

    def test_successful_structured_response_and_no_cache(self):
        body, status, headers = self.call()
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertEqual(body["order"], "desc")
        self.assertEqual(len(body["records"]), 1)
        self.assertEqual(headers["Cache-Control"], "no-store")
        json.dumps(body, ensure_ascii=False)

    def test_missing_and_empty_logs(self):
        for missing in (True, False):
            with self.subTest(missing=missing):
                self.reader.side_effect = FileNotFoundError() if missing else None
                self.reader.return_value = parse_recent_logs("")
                body, status, _ = self.call()
                self.assertEqual(status, 200)
                self.assertEqual(body["records"], [])
                self.assertIn("开启日志记录", body["msg"])

    def test_failure_does_not_leak_exception_details(self):
        self.reader.side_effect = RuntimeError("fake-sensitive-details")
        body, status, _ = self.call()
        self.assertEqual(status, 500)
        self.assertFalse(body["ok"])
        self.assertNotIn("fake-sensitive-details", json.dumps(body))


if __name__ == "__main__":
    unittest.main()


class SystemNoiseTests(unittest.TestCase):
    def test_system_action_log_is_not_an_audit_record(self):
        raw = "2026-11-16 23:20:11,085 INFO __main__: 已确保用户永久封禁 chat=-1002678342338 user=9134902955"
        record = parse_recent_logs(raw)["records"][0]
        self.assertFalse(record["audit"])
        self.assertTrue(record["system"])
        self.assertEqual(record["kind"], "系统")

    def test_real_review_still_audit_and_non_system(self):
        raw = "2026-11-16 23:20:11,093 INFO __main__: 发言 | Jena K11 | 广告 | -/命中关键词 | 1.324s"
        record = parse_recent_logs(raw)["records"][0]
        self.assertTrue(record["audit"])
        self.assertFalse(record["system"])
        self.assertEqual(record["kind"], "发言")


class GodSyncNoiseTests(unittest.TestCase):
    def test_only_completion_summary_becomes_god_record(self):
        raws = [
            "2026-11-16 23:29:38,409 INFO __main__: 🔄 VPS 开始向 Cloudflare Worker 发起杀神黑名单增量同步调度: https://tggod.example",
            "2026-11-16 23:29:39,935 INFO __main__: ✅ 杀神黑名单同步完成: 成功拉取 100 条，新增 69 人，现有杀神黑名单总数: 22099 人",
            "2026-11-16 23:29:39,938 INFO __main__: 🕒 [Cron] 杀神黑名单定时增量同步结果: 成功拉取 100 条，新增 69 人，现有杀神黑名单总数: 22099 人",
        ]
        records = parse_recent_logs("\n".join(raws))["records"]
        god = [r for r in records if r["kind"] == "杀神"]
        self.assertEqual(len(god), 1)
        self.assertIn("新增 69 人", god[0]["detail"])
        self.assertEqual(sum(1 for r in records if r["system"]), 2)


class ContentAndWhitelistTests(unittest.TestCase):
    def test_content_field_parsed_and_keeps_group(self):
        raw = line('发言 | 张三 | 广告 | 广告词库 | 0.123s | 群组={"id":"-1","name":"测试群"} | 内容=加我领福利日赚8000')
        r = parse_recent_logs(raw)["records"][0]
        self.assertEqual(r["content"], "加我领福利日赚8000")
        self.assertEqual(r["group"], "测试群")
        self.assertEqual(r["raw"], raw)

    def test_whitelist_person_and_word_are_distinct_audits(self):
        for verdict, expected_tone in (("白名单人", "success"), ("白名单词", "success")):
            r = parse_recent_logs(line(f"发言 | 用户 | {verdict} | -/说明 | 0.000s"))["records"][0]
            self.assertEqual(r["verdict"], verdict)
            self.assertTrue(r["audit"])
            self.assertEqual(r["tone"], expected_tone)

    def test_formatter_appends_content_after_group(self):
        import ast
        from contextvars import ContextVar
        from types import SimpleNamespace
        tree = ast.parse(Path(__file__).with_name("app.py").read_text("utf-8"))
        formatter = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "format_review_log")
        ns = {"json": json, "AI_TRACE": ContextVar("t", default={"provider": "p", "model": "m"}), "re": __import__("re")}
        exec(compile(ast.Module(body=[formatter], type_ignores=[]), "<f>", "exec"), ns)
        chat = SimpleNamespace(id=-1, title="群")
        msg = ns["format_review_log"]("发言", SimpleNamespace(full_name="张三", username=""), "广告", 1.0, chat=chat, content="加我  领福利")
        self.assertIn(' | 内容=加我 领福利', msg)
        r = parse_recent_logs(line(msg))["records"][0]
        self.assertEqual(r["content"], "加我 领福利")
        self.assertEqual(r["group"], "群")
