"""
app/views.py
Django 视图：
  - index  : 返回诊断页面
  - diagnose: SSE 流，实时推送诊断步骤
"""
import json
import logging
import re

from django.http import HttpRequest, StreamingHttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from diagnose import run_diagnosis

logger = logging.getLogger(__name__)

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
