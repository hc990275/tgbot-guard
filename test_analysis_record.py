"""Synthetic parser/attribution tests for #分析 records; no model or Telegram calls."""
import json
import unittest

import analysis_record as ar


def sample(**overrides):
    data = {
        "record": "manual_submit",
        "account": "s5_tgbot_guard",
        "chat_id": -1002697986573,
        "message_id": 1007145,
        "user_id": 9147964179,
        "full_name": "简介免费群发器",
        "username": "b_zzyzufbot",
        "bio": "光头强访客机器人：@gtqnbbot\n群发器破解版： @xcmpj",
        "bio_status": "已读取",
        "entities": [
            {"type": "MessageEntityMention", "offset": 51, "length": 6, "text": "@c043c"},
            {"type": "MessageEntityMention", "offset": 110, "length": 6, "text": "@c043c"},
            {"type": "MessageEntityBold", "offset": 0, "length": 33, "text": "一手黑U"},
        ],
        "text": "一手、黒、U 比例1:3 进了解：@c043c",
        "buttons": ["点击进入了解", "日赚30000 U"],
        "media_type": "text",
        "rich_blocks": 0,
        "source": "manual_submit",
    }
    data.update(overrides)
    return data


def wire(data, prefix="#分析\n"):
    return prefix + json.dumps(data, ensure_ascii=False)


def validate(evidence, source, min_chars=4):
    if not isinstance(evidence, str) or len("".join(evidence.split())) < min_chars:
        return False
    return "".join(evidence.split()) in "".join(str(source or "").split())


class ParseTests(unittest.TestCase):
    def test_full_record_is_normalized(self):
        record = ar.parse(wire(sample()))
        self.assertEqual(record["user_id"], 9147964179)
        self.assertEqual(record["username"], "b_zzyzufbot")
        self.assertEqual(record["bio_status"], "ok")
        self.assertEqual(record["entities"], [{"type": "mention", "text": "@c043c"}])
        self.assertEqual(record["buttons"], ["点击进入了解", "日赚30000 U"])
        self.assertEqual(ar.record_key(record), "-1002697986573:1007145")
        source = ar.text_source(record)
        self.assertIn("@c043c", source)
        self.assertIn("点击进入了解", source)

    def test_non_manual_or_missing_user_is_rejected(self):
        self.assertIsNone(ar.parse(wire(sample(record="auto", source="auto"))))
        self.assertIsNone(ar.parse(wire(sample(user_id=0))))
        self.assertIsNone(ar.parse(wire(sample(message_id=0))))
        self.assertIsNone(ar.parse("普通聊天 #分析 没有 JSON"))
        self.assertIsNone(ar.parse(wire(sample(), prefix="随便聊聊\n")))

    def test_chinese_bio_status_is_normalized(self):
        self.assertEqual(ar.parse(wire(sample(bio_status="空简介", bio="")))["bio_status"], "empty")
        self.assertEqual(ar.parse(wire(sample(bio_status="读取失败")))["bio_status"], "failed")
        self.assertEqual(ar.parse(wire(sample(bio_status="已读取")))["bio_status"], "ok")
        self.assertEqual(ar.parse(wire(sample(bio_status=None)))["bio_status"], "ok")

    def test_legacy_entities_use_utf16_offsets_and_drop_formatting(self):
        text = "😀hello @abc"
        record = ar.parse(wire(sample(
            text=text,
            entities=[
                {"type": "MessageEntityMention", "offset": 8, "length": 4},
                {"type": "MessageEntityBold", "offset": 0, "length": 2, "text": "😀h"},
                {"type": "MessageEntityTextUrl", "offset": 0, "length": 3, "url": "https://x"},
                {"type": "MessageEntityTextUrl", "offset": 0, "length": 3},
                {"type": "MessageEntityMentionName", "offset": 8, "length": 4,
                 "user": {"id": 12345}},
            ])))
        self.assertEqual(record["entities"], [
            {"type": "mention", "text": "@abc"},
            {"type": "text_link", "text": "😀h", "url": "https://x"},
            {"type": "text_mention", "text": "@abc", "user_id": 12345},
        ])

    def test_text_is_truncated_at_1500_and_flagged(self):
        record = ar.parse(wire(sample(text="长" * 1800, text_truncated=False)))
        self.assertEqual(len(record["text"]), 1500)
        self.assertTrue(record["text_truncated"])

    def test_none_media_without_content_is_unsupported(self):
        record = ar.parse(wire(sample(text="", buttons=[], media_type="none", entities=[],
                                 full_name="", bio="", bio_status="empty")))
        self.assertEqual(record["media_type"], "unsupported")
        self.assertFalse(ar.is_actionable(record))

    def test_rich_media_is_marked(self):
        record = ar.parse(wire(sample(media_type="rich", rich_blocks=1)))
        self.assertEqual(record["media_type"], "rich")
        self.assertEqual(record["rich_blocks"], 1)


class MergeTests(unittest.TestCase):
    def setUp(self):
        self.record = ar.parse(wire(sample()))

    def test_fields_are_independent_and_one_field_cannot_borrow_another(self):
        merged = ar.merge_verdicts(self.record, {
            "name_is_ad": True, "name_evidence": "简介免费群发器", "name_keyword": "群发器",
            "bio_is_ad": True, "bio_evidence": "简介免费群发器", "bio_keyword": "群发器",
            "text_is_ad": True, "text_evidence": "点击进入了解", "text_keyword": "进了解",
            "reason": "fixture",
        }, validate)
        self.assertTrue(merged["fields"]["name"]["ad"])
        self.assertEqual(merged["fields"]["name"]["source"], "ai")
        self.assertFalse(merged["fields"]["bio"]["ad"])
        self.assertIn("bio", merged["invalid"])
        self.assertTrue(merged["fields"]["text"]["ad"])
        self.assertNotIn("text", merged["invalid"])

    def test_local_hit_survives_missing_model_answer(self):
        merged = ar.merge_verdicts(self.record, None, validate,
                                   {"name": "命中违规昵称词库「群发器」"})
        self.assertTrue(merged["fields"]["name"]["ad"])
        self.assertEqual(merged["fields"]["name"]["source"], "local")
        self.assertFalse(merged["ai_ok"])
        self.assertFalse(merged["fields"]["text"]["ad"])

    def test_failed_bio_is_never_judged(self):
        record = ar.parse(wire(sample(bio_status="failed")))
        merged = ar.merge_verdicts(record, {
            "bio_is_ad": True, "bio_evidence": "群发器破解版",
            "name_is_ad": False, "text_is_ad": False,
        }, validate)
        self.assertFalse(merged["fields"]["bio"]["ad"])
        self.assertIn("bio", merged["invalid"])

    def test_explicit_clear_flag_is_checked_not_violation(self):
        merged = ar.merge_verdicts(self.record, {
            "name_is_ad": False, "bio_is_ad": False, "text_is_ad": False,
        }, validate)
        for kind in ("name", "bio", "text"):
            self.assertTrue(merged["fields"][kind]["checked"])
            self.assertFalse(merged["fields"][kind]["ad"])
        self.assertEqual(ar.violations(merged), [])


class AliasTests(unittest.TestCase):
    def test_flat_alias_is_mapped_to_text_verdict(self):
        data = ar.normalize_ai_verdict({"is_ad": True, "\u539f\u56e0": "\u6536\u76ca\u627f\u8bfa",
                                        "evidence": "\u65e5\u8d5a30000"})
        self.assertIs(data["text_is_ad"], True)
        self.assertEqual(data["reason"], "\u6536\u76ca\u627f\u8bfa")
        self.assertTrue(ar.ai_response_ok(data))

    def test_nested_fields_are_flattened(self):
        data = ar.normalize_ai_verdict({"fields": {
            "\u6635\u79f0": {"is_ad": True, "evidence": "\u7fa4\u53d1\u5668", "keyword": "\u7fa4\u53d1\u5668"},
            "text": {"is_ad": False}}})
        self.assertIs(data["name_is_ad"], True)
        self.assertIs(data["text_is_ad"], False)
        self.assertEqual(data["name_keyword"], "\u7fa4\u53d1\u5668")
        self.assertTrue(ar.ai_response_ok(data))

    def test_garbage_is_not_accepted(self):
        self.assertFalse(ar.ai_response_ok(ar.normalize_ai_verdict({"reason": "x"})))
        self.assertFalse(ar.ai_response_ok(None))
        self.assertFalse(ar.ai_response_ok({"text_is_ad": "true"}))
        self.assertEqual(ar.normalize_ai_verdict("x"), {})


if __name__ == "__main__":
    unittest.main()
