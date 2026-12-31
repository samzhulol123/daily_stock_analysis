"""Configuration for the sector brief. Values come from env or config.json next to this file."""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"

# Focus concepts to track daily even when they are not in the top/bottom lists.
DEFAULT_FOCUS = [
    # 科技线：AI/算力/机器人/半导体/消费电子/元件
    "人形机器人", "机器人执行器概念", "减速器", "丝杠", "汽车零部件概念",
    "AI算力芯片", "东数西算/算力", "华为算力",
    "共封装光模块(CPO）", "液冷概念", "高带宽存储器HBM", "存储器", "半导体设备概念",
    "半导体产业", "半导体材料概念", "人工智能", "DeepSeek概念股", "AIGC", "AI应用", "AI眼镜",
    "消费电子产业", "消费电子代工", "被动元件概念", "PCB概念",
    # 科技线：软件/通信/游戏传媒
    "国产软件", "信创", "网络安全", "软件开发", "IT服务", "网络游戏", "数据中心",
    # 科技线：高端制造/新能源/军工/商业航天/医药
    "自动化设备", "电机", "固态电池", "锂电池概念", "光伏概念", "稀土永磁",
    "军工", "低空经济", "商业航天", "卫星互联网", "航天装备概念", "军工电子",
    "创新药", "医疗器械概念", "医疗服务", "CRO", "生物医药",
    # 消费/内需（每天必看）
    "大消费", "服务消费", "消费精选", "休闲食品概念", "食品饮料概念", "白酒概念", "啤酒概念", "乳业",
    "旅游概念", "在线旅游", "免税店概念", "酒店餐饮", "白色家电", "预制菜", "宠物经济", "家居概念", "智能家居",
    "纺织服装概念", "电商概念", "网红直播", "体育产业", "养老概念", "教育信息化", "化妆品概念", "汽车零部件概念",
]


# Consumer / domestic-demand boards: always reported as a dedicated data block.
CONSUMER_KEYWORDS = (
    "食品", "饮料", "白酒", "啤酒", "乳", "调味", "预制菜", "零食", "餐饮", "酒店", "旅游", "免税",
    "零售", "百货", "商贸", "电商", "家电", "家居", "纺织", "服装", "美妆", "美容", "化妆", "宠物", "教育",
    "体育", "养老", "婴童", "消费", "啤酒", "茶", "烘焙", "水产", "种植", "养殖", "饲料", "渔业",
    "汽车整车", "新能源车", "跨境电商", "直播",
)

# Resource / commodity boards: oil, coal, gold, base & minor metals, lithium, steel, chemicals.
# Always reported as a dedicated block (08 大宗与资源) so commodity moves are never missed.
COMMODITY_KEYWORDS = (
    "石油", "油气", "炼化", "油服", "煤炭", "焦炭", "贵金属", "黄金", "白银", "工业金属", "铜", "铝", "铅锌",
    "小金属", "稀土", "能源金属", "锂", "钴", "镍", "钨", "钼", "锑", "锡", "镁", "钛", "钢铁", "特钢", "普钢",
    "冶钢", "化学原料", "化学制品", "化学纤维", "化工", "磷", "氟", "纯碱", "烧碱", "钛白粉", "橡胶", "塑料",
    "航运", "油运", "天然气", "燃气", "水泥", "玻璃", "造纸", "稀有", "稀缺资源", "铜概念", "铝概念", "黄金概念",
    "白银概念", "锂矿", "盐湖提锂", "磷酸铁锂", "煤化工", "油改", "镍概念", "钴概念", "稀土永磁", "有色",
)

# Major-tech sub-branches for 05 主线: a real mainline (主线) has to sit on one of these
# or on a clearly-scaled growth theme; satellite sectors (电力/小金属/银行) are 轮动/附属,
# not mainlines.
TECH_SECTORS = (
    "半导体", "芯片", "存储", "HBM", "光模块", "CPO", "光通信", "通信设备", "元件", "PCB", "消费电子",
    "光学光电子", "电子化学品", "计算机设备", "IT服务", "软件开发", "软件", "AI应用", "人工智能", "AIGC",
    "算力", "数据中心", "液冷", "人形机器人", "机器人", "减速器", "丝杠", "执行器", "自动化设备", "电机",
    "汽车零部件", "游戏", "传媒", "影视",
    "军工", "航天", "卫星", "低空经济", "医药", "创新药", "医疗器械", "医疗服务", "电池", "光伏", "储能",
)

# Satellite / derivative boards that are never the mainline on their own: they move
# with AI capex or rotation, not as the core narrative.
SATELLITE_SECTORS = (
    "电力", "小金属", "银行", "保险", "证券", "红利", "煤炭", "航运", "建筑", "水泥",
    "房地产", "钢铁", "石化", "炼化", "燃气", "公用",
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
    # Per-role model override: keep the main model for writer/judge, optionally use a
    # cheaper model for the round-1 researchers and the round-2/3 debate roles.
    # Env: LLM_MODEL_RESEARCH / LLM_MODEL_DEBATE / LLM_MODEL_JUDGE / LLM_MODEL_WRITER
    # (or config.json "models": {"research": "...", "debate": "...", "judge": "...", "writer": "..."})
    file_models = file_cfg.get("models") if isinstance(file_cfg.get("models"), dict) else {}

    def role_model(role: str, env_key: str) -> str:
        return (os.environ.get(env_key) or str(file_models.get(role) or "") or model).strip()

    model_research = role_model("research", "LLM_MODEL_RESEARCH")
    model_debate = role_model("debate", "LLM_MODEL_DEBATE")
    model_judge = role_model("judge", "LLM_MODEL_JUDGE")
    model_writer = role_model("writer", "LLM_MODEL_WRITER")

    # Optional thinking switch for Qwen-style models (enable_thinking boolean).
    thinking_env = os.environ.get("LLM_ENABLE_THINKING") or file_cfg.get("enable_thinking")
    enable_thinking = None
    if thinking_env not in (None, ""):
        enable_thinking = str(thinking_env).lower() in ("1", "true", "yes", "on")

    return {
        "provider": provider,
        "api_key": api_key,
        "base_url": base.rstrip("/"),
        "model": model,
        "models": {
            "research": model_research,
            "debate": model_debate,
            "judge": model_judge,
            "writer": model_writer,
        },
        "enable_thinking": enable_thinking,
        "focus_concepts": file_cfg.get("focus_concepts") or DEFAULT_FOCUS,
        "email_sender": os.environ.get("EMAIL_SENDER") or file_cfg.get("email_sender", ""),
        "email_password": os.environ.get("EMAIL_PASSWORD") or os.environ.get("SMTP_PASSWORD") or file_cfg.get("email_password", ""),
        "email_receivers": os.environ.get("EMAIL_RECEIVERS") or file_cfg.get("email_receivers", ""),
        "news_hours": int(os.environ.get("NEWS_HOURS") or file_cfg.get("news_hours") or 24),
        # Policy items older than this many days are dropped before they reach the model.
        "policy_max_age_days": int(os.environ.get("POLICY_MAX_AGE_DAYS") or file_cfg.get("policy_max_age_days") or 21),
        "skip_email": os.environ.get("SKIP_EMAIL", "").lower() in ("1", "true", "yes"),
    }
