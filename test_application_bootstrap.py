"""Import the complete application and register handlers without Telegram I/O."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parent
DEPENDENCIES = '/tmp/opencode/tgbot-audit-test-deps'


class ApplicationBootstrapTests(unittest.TestCase):
    def test_complete_source_imports_and_registers_handlers_offline(self):
        with tempfile.TemporaryDirectory(dir='/tmp/opencode' if Path('/tmp/opencode').is_dir() else None) as work:
            for source in ROOT.glob('*.py'):
                if not source.name.startswith('test_'):
                    shutil.copy2(source, Path(work) / source.name)
            script = (
                'import app\n'
                'application = app.Application.builder().token("123456:FAKE_TEST_TOKEN_NOT_VALID").build()\n'
                'app.register_handlers(application)\n'
                'assert sum(map(len, application.handlers.values())) >= 20\n'
                'commands = {name for group in application.handlers.values() for handler in group '
                'for name in getattr(handler, "commands", ())}\n'
                'assert {"ban", "unban"} <= commands\n'
                'assert not ({"spam", "query", "check"} & commands)\n'
                'from telegram import Update\n'
                'from telegram.ext import ApplicationHandlerStop\n'
                'from types import SimpleNamespace as NS\n'
                'from unittest.mock import AsyncMock, Mock\n'
                'import asyncio\n'
                'raw = {"update_id": 42, "message": {"message_id": 7, "date": 1, '
                '"chat": {"id": -1001, "type": "supergroup", "title": "Fixture"}, '
                '"from": {"id": 99, "is_bot": False, "first_name": "Manager"}, '
                '"text": "瞅瞅 42"}}\n'
                'update = Update.de_json(raw, application.bot)\n'
                'matches = [h for h in application.handlers[0] if h.check_update(update)]\n'
                'look = [h for h in matches if h.callback is app.cmd_look_look]\n'
                'assert look, "必须由瞅瞅接管严格匹配的消息"\n'
                'app.is_manager = AsyncMock(return_value=True)\n'
                'app.admin_cmd_reply = AsyncMock()\n'
                'app.query_user_risk_profile = AsyncMock(return_value=("card", None))\n'
                'group_review = AsyncMock()\n'
                'for handler in application.handlers[1]: handler.callback = group_review\n'
                'application._initialized = True\n'
                'asyncio.run(application.process_update(update))\n'
                'app.query_user_risk_profile.assert_called_once()\n'
                'assert app.query_user_risk_profile.call_args[0][0] == 42\n'
                'group_review.assert_not_awaited()\n'
                'assert app.admin_cmd_reply.await_count > 0\n'
                'app.is_manager.return_value = False\n'
                'asyncio.run(application.process_update(update))\n'
                'assert app.query_user_risk_profile.call_count == 2\n'
                'group_review.assert_not_awaited()\n'
                'raw["edited_message"] = raw.pop("message")\n'
                'edited = Update.de_json(raw, application.bot)\n'
                'assert not look[0].check_update(edited)\n'
                'from telegram import User\n'
                'from action_result import ActionResult\n'
                'object.__setattr__(application.bot, "_bot_user", '
                'User(id=9, is_bot=True, first_name="Fixture", username="fixture_bot"))\n'
                '# A mention and a direct reply still pass moderation and feed the daily digest only.\n'
                'from unittest.mock import patch\n'
                'app.group_control.enabled = lambda cid: cid == -1001\n'
                'app.chat_log.record = Mock()\n'
                'app.generate_digest_text = AsyncMock()\n'
                'note = dict(raw["edited_message"], text="@fixture_bot 你好")\n'
                'reply = dict(note, message_id=8, text="继续", reply_to_message=dict(note, **{\n'
                '    "from": {"id": 9, "is_bot": True, "first_name": "Fixture"}}))\n'
                'with patch.object(type(application.bot), "send_message", new_callable=AsyncMock) as send:\n'
                '    for n, message in enumerate((note, reply), 90):\n'
                '        asyncio.run(application.process_update(Update.de_json({"update_id": n, "message": message}, application.bot)))\n'
                '    send.assert_not_awaited()\n'
                'app.generate_digest_text.assert_not_awaited()\n'
                'assert group_review.await_count == app.chat_log.record.call_count == 2\n'
                'result = ActionResult("unban", [{"chat_id": -1001, "status": "unknown"}])\n'
                'result.state_committed = False\n'
                'app.unban_user_everywhere = AsyncMock(return_value=result)\n'
                'app.blacklist_user = AsyncMock(return_value=result)\n'
                'app.record_audit = AsyncMock()\n'
                'app.reply_action_receipt = AsyncMock()\n'
                'app.is_manager.return_value = True\n'
                'async def command_routing():\n'
                '  for number, command in enumerate(("unban", "forgive", "pardon", "ban"), 100):\n'
                '    text = "/" + command + " 42"\n'
                '    incoming = {"update_id": number, "message": {"message_id": number, "date": 1, '
                '"chat": {"id": -1001, "type": "supergroup", "title": "Fixture"}, '
                '"from": {"id": 99, "is_bot": False, "first_name": "Manager"}, '
                '"text": text, "entities": [{"type": "bot_command", "offset": 0, "length": len(command)+1}]}}\n'
                '    await application.process_update(Update.de_json(incoming, application.bot))\n'
                '  assert app.unban_user_everywhere.await_count == 3\n'
                '  assert app.blacklist_user.await_count == 1\n'
                '  assert app.record_audit.await_count == 3\n'
                '  assert app.reply_action_receipt.await_count == 4\n'
                'asyncio.run(command_routing())\n'
            )
            env = {
                'HOME': work,
                'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
                'PYTHONPATH': DEPENDENCIES,
                'PYTHONDONTWRITEBYTECODE': '1',
                'TZ': 'UTC',
            }
            result = subprocess.run([sys.executable, '-B', '-c', script], cwd=work, env=env,
                                    text=True, capture_output=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr[-4000:])


if __name__ == '__main__':
    unittest.main()
