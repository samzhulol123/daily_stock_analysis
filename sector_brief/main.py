"""Entry point: python main.py [--no-email] [--no-llm] [--mode auto|llm|template] [--dry-run]"""
from __future__ import annotations

import argparse
import json
import sys

import build
import config
import send_email


def main() -> int:
    parser = argparse.ArgumentParser(description="A股板块每日简报（板块资金+消息面+AI）")
    parser.add_argument("--no-email", action="store_true", help="只生成报告，不发邮件")
    parser.add_argument("--no-llm", action="store_true", help="不调用模型，输出模板版")
    parser.add_argument("--no-news", action="store_true", help="不抓新闻")
    parser.add_argument("--no-global", action="store_true", help="不抓隔夜外盘")
    parser.add_argument("--mode", choices=["auto", "llm", "template"], default="auto")
    parser.add_argument("--dry-run", action="store_true", help="生成并打印，不发邮件")
    parser.add_argument("--subject-date", default="", help="覆盖标题日期，便于测试")
    args = parser.parse_args()

    result = build.build({"no_llm": args.no_llm, "no_news": args.no_news,
                          "no_global": args.no_global, "mode": args.mode})
    print(result["report"])
    print(f"\n[stats] {json.dumps(result['stats'], ensure_ascii=False)} llm={result['llm_used']}")
    if result["errors"]:
        print("[errors]", "; ".join(e[:160] for e in result["errors"]), file=sys.stderr)

    cfg = config.load()
    # Always save a local HTML preview so the layout can be checked without opening the mailbox.
    html_path = result["path"].rsplit(".", 1)[0] + ".html"
    try:
        html_body = send_email.build_html(result["report"], date=result["date"],
                                          board_date=result.get("board_date", ""),
                                          session_cn=result.get("session_cn", "盘前"))
        with open(html_path, "w", encoding="utf-8") as fh:
            fh.write(html_body)
        print(f"[preview] {html_path}")
    except Exception as exc:  # noqa: BLE001
        print("[preview] failed:", exc, file=sys.stderr)

    if args.no_email or args.dry_run:
        print(f"[email] skipped (report: {result['path']})")
        return 0
    if cfg.get("skip_email"):
        print("[email] skipped by config")
        return 0
    subject = send_email.subject_for(result["report"], result["date"], result.get("board_date", ""),
                                     session_cn=result.get("session_cn", "盘前"))
    try:
        send_email.send(cfg, subject, result["report"],
                        date=result["date"], board_date=result.get("board_date", ""),
                        session_cn=result.get("session_cn", "盘前"))
        print("[email] sent to", cfg.get("email_receivers"))
    except Exception as exc:  # noqa: BLE001
        print("[email] failed:", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
