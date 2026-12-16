"""Configuration for the sector brief. Values come from env or config.json next to this file."""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"

# Focus concepts to track daily even when they are not in the top/bottom lists.
DEFAULT_FOCUS = [
    "人形机器人", "机器人执行器概念", "AI算力芯片", "东数西算/算力", "华为算力",
    "共封装光模块(CPO）", "液冷概念", "高带宽存储器HBM", "存储器",
    "半导体设备概念", "半导体产业", "人工智能", "DeepSeek概念股", "AIGC", "AI应用",
    "消费电子产业", "AI眼镜", "消费电子代工",
    "休闲食品概念", "旅游概念", "免税店概念", "白酒概念", "食品饮料概念",
    "银行概念", "保险概念", "证券IT",
    "创新药", "黄金概念", "军工", "低空经济", "商业航天", "固态电池",
    "锂电池概念", "稀土永磁", "光伏概念", "国产软件", "网络游戏", "数据中心",
    # 消费/内需（每天必看，避免只盯科技）
    "大消费", "服务消费", "消费精选", "休闲食品概念", "食品饮料概念", "白酒概念", "啤酒概念", "乳业",
    "旅游概念", "在线旅游", "免税店概念", "酒店餐饮", "预制菜", "宠物经济", "家居概念", "智能家居",
    "纺织服装概念", "电商概念", "网红直播", "体育产业", "养老概念", "教育信息化",
]


# Consumer / domestic-demand boards: always reported as a dedicated data block.
CONSUMER_KEYWORDS = (
    "食品", "饮料", "白酒", "啤酒", "乳", "调味", "预制菜", "零食", "餐饮", "酒店", "旅游", "免税",
    "零售", "百货", "商贸", "电商", "家电", "家居", "纺织", "服装", "美妆", "美容", "宠物", "教育",
    "体育", "养老", "婴童", "消费", "啤酒", "茶", "烘焙", "水产", "种植", "养殖", "饲料", "渔业",
    "汽车整车", "新能源车", "跨境电商", "直播",
)


def _load_file() -> dict:
    if CONFIG_PATH.exists():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return {}
    return {}


def load() -> dict:
    file_cfg = _load_file()
    env = os.environ
    provider = env.get("LLM_PROVIDER") or file_cfg.get("llm_provider") or "deepseek"
    # Channel-style names used by daily_stock_analysis in GitHub Actions:
    #   LLM_CHANNELS / LLM_DASHSCOPE_API_KEY / LLM_DASHSCOPE_MODELS / LLM_DASHSCOPE_BASE_URL
    channels = (env.get("LLM_CHANNELS") or "").lower()
    if "dashscope" in channels or "qwen" in channels or provider in ("qwen", "dashscope"):
        provider = "qwen"
        api_key = (
            env.get("DASHSCOPE_API_KEY")
            or env.get("LLM_DASHSCOPE_API_KEY")
            or env.get("LLM_API_KEY")
            or file_cfg.get("api_key", "")
        )
        base = (
            env.get("LLM_BASE_URL")
            or env.get("LLM_DASHSCOPE_BASE_URL")
            or file_cfg.get("base_url")
            or "https://dashscope.aliyuncs.com/compatible-mode/v1"
        )
        # sk-sp- keys belong to Qianwen Token Plan and must use its dedicated endpoint.
        # Override a stale DashScope base_url left over from the DSA setup.
        if api_key.startswith("sk-sp-") and "token-plan" not in base:
            base = "https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1"
        model = (
            env.get("LLM_MODEL")
            or (env.get("LLM_DASHSCOPE_MODELS") or "").split(",")[0].strip()
            or file_cfg.get("model")
            or "qwen-plus"
        )
    else:
        provider = "deepseek"
        api_key = env.get("DEEPSEEK_API_KEY") or env.get("LLM_API_KEY") or file_cfg.get("api_key", "")
        base = env.get("LLM_BASE_URL") or file_cfg.get("base_url") or "https://api.deepseek.com/v1"
        model = env.get("LLM_MODEL") or file_cfg.get("model") or "deepseek-chat"
    return {
        "provider": provider,
        "api_key": api_key,
        "base_url": base.rstrip("/"),
        "model": model,
        "focus_concepts": file_cfg.get("focus_concepts") or DEFAULT_FOCUS,
        "email_sender": os.environ.get("EMAIL_SENDER") or file_cfg.get("email_sender", ""),
        "email_password": os.environ.get("EMAIL_PASSWORD") or os.environ.get("SMTP_PASSWORD") or file_cfg.get("email_password", ""),
        "email_receivers": os.environ.get("EMAIL_RECEIVERS") or file_cfg.get("email_receivers", ""),
        "news_hours": int(os.environ.get("NEWS_HOURS") or file_cfg.get("news_hours") or 24),
        # Policy items older than this many days are dropped before they reach the model.
        "policy_max_age_days": int(os.environ.get("POLICY_MAX_AGE_DAYS") or file_cfg.get("policy_max_age_days") or 21),
        "skip_email": os.environ.get("SKIP_EMAIL", "").lower() in ("1", "true", "yes"),
    }
