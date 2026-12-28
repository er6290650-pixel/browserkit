"""CLI parser 共享选项助手（由 cli.py 与 cli_commands 共享）。"""
import argparse


def add_profile_opt(p):
    p.add_argument("-p", "--profile", default="default", help="profile 名称，默认 default")
    return p


def add_confirm_opts(p):
    """v1.16：不可逆动作确认选项（--risk irreversible / --confirm-token ct-...）。"""
    p.add_argument("--risk", choices=["normal", "irreversible"], default=None,
                   help="风险标记：irreversible 强制走确认刹车（也可由目标文案启发式触发）")
    p.add_argument("--confirm-token", dest="confirm_token", default=None,
                   help="bk confirm <id> --yes 返回的一次性 confirm_token")
    return p
