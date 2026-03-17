"""
app/views.py
Django 视图：
  - index  : 返回诊断页面
  - diagnose: SSE 流，实时推送诊断步骤
  - knowledge_view: 显示 knowledge.md 编辑器
  - knowledge_save: 保存 knowledge.md
"""
import json
import logging
import os
import re

from django.http import HttpRequest, StreamingHttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from diagnose import run_diagnosis

logger = logging.getLogger(__name__)

# knowledge.md 文件路径
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KNOWLEDGE_FILE = os.path.join(BASE_DIR, "knowledge.md")

# 允许的输入格式
_RE_USERNAME = re.compile(r"^[a-zA-Z0-9._@-]{1,64}$")
_RE_IP       = re.compile(r"^(\d{1,3}\.){3}\d{1,3}$")
_ALLOWED_AI  = {"bedrock", "deepseek", "qwen"}


def index(request: HttpRequest):
    return render(request, "index.html")


@csrf_exempt
@require_http_methods(["POST"])
def diagnose(request: HttpRequest):
    try:
        body = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"error": "请求格式错误"}, status=400)

    query_type  = body.get("query_type", "").strip()
    query_value = body.get("query_value", "").strip()
    description = body.get("description", "").strip()
    ai_provider = body.get("ai_provider", "qwen").strip()

    if query_type not in ("username", "ip"):
        return JsonResponse({"error": "query_type 无效"}, status=400)
    if not query_value:
        return JsonResponse({"error": "query_value 不能为空"}, status=400)

    # 严格校验输入格式，防止命令注入
    if query_type == "username" and not _RE_USERNAME.match(query_value):
        return JsonResponse({"error": "账号格式无效，仅允许字母、数字、. _ @ -"}, status=400)
    if query_type == "ip" and not _RE_IP.match(query_value):
        return JsonResponse({"error": "IP 地址格式无效"}, status=400)

    if ai_provider not in _ALLOWED_AI:
        ai_provider = "qwen"
    if not description:
        description = "用户反映网络卡顿"

    def event_stream():
        for event_json in run_diagnosis(query_type, query_value, description, ai_provider):
            # SSE 格式：data: <json>\n\n
            yield f"data: {event_json}\n\n"

    response = StreamingHttpResponse(
        event_stream(),
        content_type="text/event-stream; charset=utf-8",
    )
    response["Cache-Control"]  = "no-cache"
    response["X-Accel-Buffering"] = "no"   # 关闭 nginx 缓冲
    return response


def knowledge_view(request: HttpRequest):
    """显示 knowledge.md 编辑页面"""
    try:
        with open(KNOWLEDGE_FILE, encoding="utf-8") as f:
            content = f.read()
    except FileNotFoundError:
        content = ""
    return render(request, "knowledge.html", {"content": content})


@csrf_exempt
@require_http_methods(["POST"])
def knowledge_save(request: HttpRequest):
    """保存 knowledge.md"""
    try:
        body = json.loads(request.body)
    except json.JSONDecodeError:
        return JsonResponse({"ok": False, "error": "请求格式错误"}, status=400)

    content = body.get("content", "")

    # 校验：非空，长度限制 50000 字符
    if not content.strip():
        return JsonResponse({"ok": False, "error": "内容不能为空"}, status=400)
    if len(content) > 50000:
        return JsonResponse({"ok": False, "error": "内容过长（最多 50000 字符）"}, status=400)

    try:
        with open(KNOWLEDGE_FILE, "w", encoding="utf-8") as f:
            f.write(content)
        logger.info("knowledge.md 已更新，长度: %d 字符", len(content))
        return JsonResponse({"ok": True})
    except Exception as e:
        logger.exception("保存 knowledge.md 失败")
        return JsonResponse({"ok": False, "error": str(e)}, status=500)
