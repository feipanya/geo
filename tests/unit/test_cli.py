"""运维命令行：帮助文字能正常输出（argparse 会对帮助做 % 格式化，裸的「1%」直接让 --help 崩溃）。"""

import pytest

from app.cli import COMMANDS, build_parser


def test_help_renders_for_every_command():
    text = build_parser().format_help()
    assert "差异超 1% 告警" in text and "publish-reminders" in text
    for name in COMMANDS:
        with pytest.raises(SystemExit) as exc:
            build_parser().parse_args([name, "--help"])
        assert exc.value.code == 0
