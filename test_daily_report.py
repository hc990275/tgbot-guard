"""Offline checks for the daily moderation report and log limit handling."""
import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timedelta

TREE = ast.parse(Path(__file__).with_name('app.py').read_text('utf-8'))


def make_formatter(data, stats=None):
    node = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == 'format_daily_report')
    stats = stats if stats is not None else {'2026-11-17': data}
    ns = {
        'beijing_now': lambda: SimpleNamespace(strftime=lambda fmt: '2026-11-17'),
        'DAILY_STATS': stats,
        'datetime': datetime,
        'timedelta': timedelta,
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), '<report>', 'exec'), ns)
    return ns['format_daily_report']


class DailyReportTests(unittest.TestCase):
    def test_no_fake_source_or_channel_lines(self):
        report = make_formatter({
            'intercept_count': 80, 'revoke_count': 3,
            'categories': {'扫除': 42, 'AI深度审查': 5},
        })('2026-11-17')
        for fake in ('规则速断直决', 'AI 判定 0 次', 'AI 通道', '低分抽样', '本地词库/规则秒断'):
            self.assertNotIn(fake, report)
        self.assertIn('拦截 <b>80</b> 条', report)
        self.assertIn('撤销 3 次', report)
        self.assertIn('AI 语义判定', report)

    def test_internal_names_and_percentages(self):
        stats = {'2026-11-17': {
            'intercept_count': 10, 'revoke_count': 0,
            'categories': {'AI深度审查': 4, '扫除': 6},
        }}
        report = make_formatter(stats['2026-11-17'], stats)('2026-11-17')
        self.assertIn('超时封禁', report)          # 扫除 -> 超时封禁
        self.assertNotIn('扫除', report)
        self.assertIn('AI 语义判定', report)
        self.assertIn('60%', report)               # 6/10
        self.assertIn('40%', report)               # 4/10

    def test_empty_day_says_normal(self):
        report = make_formatter({'intercept_count': 0, 'revoke_count': 0, 'categories': {}})('2026-11-17')
        self.assertIn('今日无拦截记录', report)

    def test_all_categories_listed(self):
        report = make_formatter({
            'intercept_count': 3, 'revoke_count': 0,
            'categories': {'杀神黑名单': 2, '博彩/灰产洗钱': 1},
        })('2026-11-17')
        self.assertIn('处置类型', report)
        self.assertIn('杀神黑名单', report)
        self.assertIn('博彩洗钱', report)          # 原名 -> 友好名

    def test_weekday_and_day_over_day_trend(self):
        stats = {
            '2026-11-16': {'intercept_count': 60, 'categories': {}},
            '2026-11-17': {'intercept_count': 80, 'categories': {'扫除': 80}},
        }
        report = make_formatter(stats['2026-11-17'], stats)('2026-11-17')
        self.assertIn('周二', report)              # 2026-11-17 is Tuesday
        self.assertIn('较昨日', report)
        self.assertIn('↑20', report)

    def test_trend_drop_and_flat(self):
        base = {'intercept_count': 50, 'categories': {'扫除': 50}}
        stats = {'2026-11-16': {'intercept_count': 80, 'categories': {}}, '2026-11-17': base}
        self.assertIn('↓30', make_formatter(base, stats)('2026-11-17'))
        stats['2026-11-16']['intercept_count'] = 50
        self.assertIn('与昨日持平', make_formatter(base, stats)('2026-11-17'))

    def test_trend_percentage_and_revoke_rate(self):
        stats = {
            '2026-11-16': {'intercept_count': 50, 'categories': {}},
            '2026-11-17': {'intercept_count': 80, 'revoke_count': 4, 'categories': {'扫除': 80}},
        }
        report = make_formatter(stats['2026-11-17'], stats)('2026-11-17')
        self.assertIn('撤销率 5.0%', report)       # 4/80
        self.assertIn('+60%', report)              # (80-50)/50

    def test_seven_day_series_average_and_peak(self):
        stats = {
            '2026-11-11': {'intercept_count': 10, 'categories': {}},
            '2026-11-12': {'intercept_count': 20, 'categories': {}},
            '2026-11-15': {'intercept_count': 88, 'categories': {}},   # 峰值
            '2026-11-17': {'intercept_count': 2, 'categories': {'扫除': 2}},
            # 11-13, 11-14, 11-16 缺失，按 0 计
        }
        report = make_formatter(stats['2026-11-17'], stats)('2026-11-17')
        self.assertIn('近7日 10 20 0 0 88 0 2', report)
        self.assertIn('峰值 88(11-15)', report)
        self.assertIn('日均 17', report)           # (10+20+88+2)/7 ≈ 17

    def test_category_day_over_day_deltas(self):
        stats = {
            '2026-11-16': {'intercept_count': 10, 'categories': {'扫除': 5, '兼职/刷单诈骗': 3}},
            '2026-11-17': {'intercept_count': 10, 'categories': {'扫除': 8, '兼职/刷单诈骗': 1, '杀神黑名单': 1}},
        }
        report = make_formatter(stats['2026-11-17'], stats)('2026-11-17')
        self.assertIn('超时封禁', report)
        self.assertIn('↑3', report)                # 扫除 5 -> 8
        self.assertIn('↓2', report)                # 兼职 3 -> 1
        self.assertIn('新增', report)              # 杀神黑名单 0 -> 1


class LogLimitTests(unittest.TestCase):
    def test_handler_passes_limit_to_reader(self):
        handler = next(n for n in TREE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'handle_logs')
        source = ast.unparse(handler)
        self.assertIn("query.get('limit'", source)
        self.assertIn('read_recent_logs', source)

    def test_frontend_requests_larger_pool_and_slices(self):
        source = Path(__file__).with_name('app.py').read_text('utf-8')
        self.assertIn("/api/logs?limit=200", source)
        self.assertIn('matched.slice(0, 60)', source)


if __name__ == '__main__':
    unittest.main()


class HideGodTests(unittest.TestCase):
    def test_hide_god_checkbox_and_filter(self):
        source = Path(__file__).with_name('app.py').read_text('utf-8')
        self.assertIn('id="log-hide-god"', source)
        self.assertIn('屏蔽杀神信息', source)
        self.assertIn("record.kind === '杀神'", source)
