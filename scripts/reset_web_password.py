"""Reset a WebUI account password from the console.

Useful when the only administrator locked themselves out (the panel cannot
reset the account you are not logged in as).

    uv run python scripts/reset_web_password.py --username admin
    uv run python scripts/reset_web_password.py --username admin --password newpass
    uv run python scripts/reset_web_password.py --list

Stop the main program first (it caches nothing, but a running turn should not be
interrupted), or run it any time — the file store is atomic either way.
"""

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import web_accounts  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Reset a WebUI account password")
    parser.add_argument("--username", "-u", help="account to reset")
    parser.add_argument("--password", "-p", help="new password (prompted when omitted)")
    parser.add_argument("--list", action="store_true", help="list accounts and exit")
    args = parser.parse_args()

    store = web_accounts.get_store()

    if args.list:
        accounts = store.list_accounts()
        if not accounts:
            print("还没有任何账号（首次打开 WebUI 时会要求创建管理员）。")
            return 0
        for account in accounts:
            flag = " (已禁用)" if account["disabled"] else ""
            print(f"{account['username']:<24} {account['role']:<6}{flag}")
        return 0

    if not args.username:
        parser.error("--username is required (or use --list)")

    account = store.find_by_name(args.username)
    if account is None:
        print(f"找不到账号: {args.username}", file=sys.stderr)
        return 1

    password = args.password
    if not password:
        password = getpass.getpass("新密码（至少 6 位）：")
        confirm = getpass.getpass("再输入一次：")
        if password != confirm:
            print("两次输入不一致", file=sys.stderr)
            return 1

    try:
        store.set_password(account["uid"], password)
    except web_accounts.AccountError as exc:
        print(f"失败: {exc}", file=sys.stderr)
        return 1

    print(f"已重置 {account['username']} 的密码；该账号所有已登录的浏览器需要重新登录。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
