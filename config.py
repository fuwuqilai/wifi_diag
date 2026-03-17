import os

# ── 自动加载 secrets 文件（如果存在） ──────────────────────────
_SECRETS_FILE = os.path.join(os.path.dirname(__file__), "secrets")
if os.path.isfile(_SECRETS_FILE):
    with open(_SECRETS_FILE, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            # 跳过注释和空行
            if not line or line.startswith("#"):
                continue
            # 解析 KEY=VALUE 格式
            if "=" in line:
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip()
                # secrets 文件的值强制覆盖环境变量（优先级最高）
                if key:
                    os.environ[key] = value

# ── 华为 AC 连接配置 ──────────────────────────────────────────
AC_HOST     = os.environ.get("AC_HOST", "")        # AC 管理IP
AC_PORT     = int(os.environ.get("AC_PORT", "22"))
AC_USERNAME = os.environ.get("AC_USERNAME", "")
AC_PASSWORD = os.environ.get("AC_PASSWORD", "")

# ── Anthropic via AWS Bedrock ─────────────────────────────────
AWS_AK        = os.environ.get("AWS_AK", "")
AWS_SK        = os.environ.get("AWS_SK", "")
AWS_REGION    = os.environ.get("AWS_REGION", "us-west-2")
CLAUDE_MODEL  = os.environ.get("CLAUDE_MODEL_ARN", "")

# ── DeepSeek ──────────────────────────────────────────────────
DEEPSEEK_API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")
DEEPSEEK_MODEL   = os.environ.get("DEEPSEEK_MODEL", "deepseek-chat")

# ── 通义千问 (Qwen) ───────────────────────────────────────────
QWEN_API_KEY = os.environ.get("QWEN_API_KEY", "")
QWEN_MODEL   = os.environ.get("QWEN_MODEL", "qwen-plus")

# ── Django ────────────────────────────────────────────────────
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "dev-secret-key-change-in-prod")
DEBUG      = os.environ.get("DEBUG", "true").lower() == "true"

# ── 诊断阈值 ──────────────────────────────────────────────────
THRESHOLDS = {
    "rssi_warn":          -70,   # dBm，低于此值信号偏弱
    "rssi_bad":           -80,   # dBm，低于此值信号很差
    "channel_util_warn":   60,   # %，高于此值信道拥塞
    "channel_util_bad":    80,
    "sta_count_warn":      30,   # 同AP在线用户数
    "sta_count_bad":       50,
    "tx_rate_warn":        24,   # Mbps，低于此值速率偏低
}

# SSH 超时（秒）
SSH_TIMEOUT    = 15
CMD_TIMEOUT    = 10
