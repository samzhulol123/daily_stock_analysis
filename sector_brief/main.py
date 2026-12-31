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
    parser.add_argument("--session", default="", choices=["", "auto", "premarket", "midday", "postmarket", "evening", "intraday"],
                        help="时段：premarket/midday/postmarket/evening/intraday 强制指定；auto 或留空按当前北京时间判断")
    parser.add_argument("--slot", default="", help="盘中档位 t1000/t1030/...（用于标题/去重，可选）")
    parser.add_argument("--require-trading-day", action="store_true",
                        help="非交易日直接退出（cron 不补跑）")
    args = parser.parse_args()

    if args.require_trading_day and not build.is_trading_day(build.now_cst()):
        print("[skip] non-trading day")
        return 0

    result = build.build({"no_llm": args.no_llm, "no_news": args.no_news,
                          "no_global": args.no_global, "mode": args.mode,
                          "session": "" if args.session == "auto" else args.session,
                          "slot": args.slot})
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
                                          session_cn=result.get("session_cn", "盘前"),
                                          volume_tracker=result.get("volume_tracker"))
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
    warning = ""
    if not result.get("llm_used"):
        labels = sorted({str(e).split(":", 1)[0].strip() for e in result.get("errors") or []})
        warning = "模板兜底" + ("（" + "、".join(labels[:3]) + "）" if labels else "")
        subject = "[模板兜底] " + subject
        print("[warn]", warning, file=sys.stderr)
    send_ok = False
    send_err = ""
    try:
        send_email.send(cfg, subject, result["report"],
                        date=result["date"], board_date=result.get("board_date", ""),
                        session_cn=result.get("session_cn", "盘前"),
                        volume_tracker=result.get("volume_tracker"))
        print("[email] sent to", cfg.get("email_receivers"))
        send_ok = True
    except Exception as exc:  # noqa: BLE001
        send_err = str(exc)[:180]
        print("[email] failed:", exc, file=sys.stderr)
    if not send_ok:
        # Delivery failed: best-effort alert so a broken SMTP config does not fail silently.
        try:
            notice = send_email.build_alert(
                title=f"板块简报发送失败：{result['date']} {result.get('session_cn', '')}",
                lines=[
                    "发送状态：邮件发送失败，本时段未收到简报",
                    "异常摘要：" + (send_err or "SMTP 发送异常"),
                    "数据缺口：" + ("；".join(str(e)[:120] for e in (result.get("errors") or [])) or "无"),
                ],
            )
            send_email.send_raw(cfg, f"【异常提醒】A股板块简报 {result['date']}", notice)
        except Exception as exc:  # noqa: BLE001
            print("[alert] failed:", exc, file=sys.stderr)
    return 0 if send_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
