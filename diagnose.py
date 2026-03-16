"""
diagnose.py
诊断主流程：
  1. 通过 LDAP 或 IP 查找用户 → 处理多会话
  2. 逐步执行 AC 查询命令，收集原始数据
  3. 调用 Claude API 分析，生成结论
  4. 通过 generator yield 步骤进度（供 SSE 推流）
"""
import json
import logging
from typing import Generator

import urllib.request
import os

import boto3

import config

# 加载网络背景知识（knowledge.md），注入到 AI prompt 中
_KNOWLEDGE_FILE = os.path.join(os.path.dirname(__file__), "knowledge.md")
try:
    with open(_KNOWLEDGE_FILE, encoding="utf-8") as _f:
        _NETWORK_KNOWLEDGE = _f.read().strip()
except FileNotFoundError:
    _NETWORK_KNOWLEDGE = ""
from ac_client import (
    ACClient,
    parse_access_user,
    parse_station,
    parse_station_stats,
    parse_radio,
    parse_roam_track,
)

logger = logging.getLogger(__name__)


# ─────────────────────────────────────────────────────────────
# 步骤事件结构
# ─────────────────────────────────────────────────────────────
def _step(title: str, status: str, detail: str = "", raw: str = "") -> str:
    """返回 JSON 字符串，供 SSE 逐行推送。"""
    return json.dumps(
        {"title": title, "status": status, "detail": detail, "raw": raw},
        ensure_ascii=False,
    )


# ─────────────────────────────────────────────────────────────
# 主诊断流程（Generator）
# ─────────────────────────────────────────────────────────────
def run_diagnosis(
    query_type: str,    # "username" | "ip"
    query_value: str,
    description: str,   # 员工描述的故障现象
    ai_provider: str = "qwen",  # "bedrock" | "deepseek" | "qwen"
) -> Generator[str, None, None]:
    """
    逐步 yield JSON 事件字符串，前端通过 SSE 接收实时进度。
    最后一条事件 status="done" 包含完整 AI 分析结论。
    """
    collected: dict = {
        "query_type":   query_type,
        "query_value":  query_value,
        "description":  description,
        "users":        [],
        "station":      {},
        "station_verbose": "",
        "ap_info":      "",
        "radio_2g":     {},
        "radio_5g":     {},
        "sta_count_raw": "",
        "auth_verbose": "",
        "raw_outputs":  {},
    }

    try:
        with ACClient() as ac:

            # ── Step 1: 查用户基本信息 ──────────────────────
            yield _step("查询用户信息", "running",
                        f"{'LDAP' if query_type == 'username' else 'IP'}: {query_value}")

            if query_type == "username":
                raw = ac.query_user_by_username(query_value)
            else:
                raw = ac.query_user_by_ip(query_value)

            collected["raw_outputs"]["access_user"] = raw
            users = parse_access_user(raw)

            if not users:
                yield _step("查询用户信息", "error",
                            "未找到在线用户，请确认 LDAP/IP 是否正确，或用户已离线。", raw)
                return

            # 多会话提示
            if len(users) > 1:
                sessions = "、".join(f"{u['ip']}({u['mac']})" for u in users)
                yield _step("查询用户信息", "warn",
                            f"发现 {len(users)} 个在线会话：{sessions}，将逐一诊断。", raw)
            else:
                u = users[0]
                yield _step("查询用户信息", "ok",
                            f"用户在线  IP: {u['ip']}  MAC: {u['mac']}  状态: {u['status']}", raw)

            collected["users"] = users

            # ── 逐会话诊断 ──────────────────────────────────
            for idx, user in enumerate(users):
                mac     = user["mac"]
                ip      = user["ip"]
                prefix  = f"[会话{idx+1} {ip}] " if len(users) > 1 else ""

                # Step 2: 无线站点基本信息
                yield _step(f"{prefix}无线站点信息", "running", f"MAC: {mac}")
                raw_sta = ac.query_station(mac)
                collected["raw_outputs"][f"station_{mac}"] = raw_sta
                sta = parse_station(raw_sta)
                user["station"] = sta

                if not sta:
                    yield _step(f"{prefix}无线站点信息", "warn",
                                "未获取到站点信息，可能已切换 AP 或断线。", raw_sta)
                    continue

                rssi     = int(sta.get("rssi", 0) or 0)
                tx_rate  = float(sta.get("tx_rate", 0) or 0)
                ap_id    = sta.get("ap_id", "")
                radio_id = sta.get("radio_id", "0")
                band     = sta.get("band", "")
                channel  = sta.get("channel", "")

                rssi_note = (
                    "信号很差 ⚠" if rssi < config.THRESHOLDS["rssi_bad"]
                    else "信号偏弱 ⚠" if rssi < config.THRESHOLDS["rssi_warn"]
                    else "信号正常 ✓"
                )
                rate_note = (
                    "速率偏低 ⚠" if 0 < tx_rate < config.THRESHOLDS["tx_rate_warn"]
                    else "速率正常 ✓"
                )
                yield _step(
                    f"{prefix}无线站点信息", "ok",
                    f"AP: {ap_id}({sta.get('ap_name','')})  频段: {band}  信道: {channel}  "
                    f"RSSI: {rssi}dBm({rssi_note})  TxRate: {tx_rate}Mbps({rate_note})",
                    raw_sta,
                )

                # Step 3: 射频信道利用率（一次拉取所有射频，按 radio_id 过滤）
                if ap_id:
                    yield _step(f"{prefix}射频信息", "running", f"AP {ap_id}")
                    raw_radio = ac.query_radio(ap_id)
                    collected["raw_outputs"][f"radio_{ap_id}"] = raw_radio
                    all_radios = parse_radio(raw_radio)
                    user["radio"] = all_radios

                    # 当前用户所在射频
                    cur_radio = all_radios.get(radio_id, {})
                    util = int(cur_radio.get("channel_util", 0) or 0)
                    util_note = (
                        "信道严重拥塞 ⚠" if util > config.THRESHOLDS["channel_util_bad"]
                        else "信道偏忙 ⚠" if util > config.THRESHOLDS["channel_util_warn"]
                        else "信道正常 ✓"
                    )
                    sta_cnt = cur_radio.get("sta_count", "?")
                    total_sta = sum(int(r.get("sta_count", 0) or 0) for r in all_radios.values())
                    cur_sta = int(cur_radio.get("sta_count", 0) or 0)
                    sta_note = (
                        "过载 ⚠" if cur_sta > config.THRESHOLDS.get("sta_count_bad", 50)
                        else "偏多 ⚠" if cur_sta > config.THRESHOLDS.get("sta_count_warn", 30)
                        else "正常 ✓"
                    )
                    detail_lines = [
                        f"用户所在射频 radio-id {radio_id}：信道利用率 {util}%({util_note})  "
                        f"在线用户 {sta_cnt}({sta_note})  AP合计 {total_sta}"
                    ]
                    for rid, rinfo in all_radios.items():
                        if rid != radio_id:
                            detail_lines.append(
                                f"  radio-id {rid} ({rinfo.get('band','')})："
                                f"信道利用率 {rinfo.get('channel_util','?')}%  "
                                f"在线用户 {rinfo.get('sta_count','?')}"
                            )
                    yield _step(f"{prefix}射频信息", "ok", "\n".join(detail_lines), raw_radio)

                    # Step 4: 在线用户数直接从 radio 数据读取（STA 列），无需额外命令
                    user["sta_count"] = cur_sta

                # Step 5: 无线质量统计（丢包/重传）
                yield _step(f"{prefix}无线质量统计", "running", f"MAC: {mac}")
                raw_stats = ac.query_station_stats(mac)
                collected["raw_outputs"][f"stats_{mac}"] = raw_stats
                stats = parse_station_stats(raw_stats)
                user["stats"] = stats
                if not stats:
                    yield _step(f"{prefix}无线质量统计", "warn", "未获取到统计数据", raw_stats)
                else:
                    tx_pkts = stats.get("tx_packets", "?")
                    rx_pkts = stats.get("rx_packets", "?")
                    roam_total  = stats.get("roam_total", "0")
                    roam_failed = stats.get("roam_failed", "0")
                    power_save  = stats.get("power_save_pct", "?")
                    roam_note = (
                        f"漫游触发 {roam_total} 次，失败 {roam_failed} 次 ⚠" if roam_failed != "0"
                        else f"漫游触发 {roam_total} 次 ✓"
                    )
                    yield _step(
                        f"{prefix}无线质量统计", "ok",
                        f"收发包: Tx {tx_pkts} / Rx {rx_pkts}  {roam_note}  省电模式: {power_save}%",
                        raw_stats,
                    )

                # Step 6: 漫游轨迹
                yield _step(f"{prefix}漫游轨迹", "running", f"MAC: {mac}")
                raw_roam = ac.query_roam_track(mac)
                collected["raw_outputs"][f"roam_{mac}"] = raw_roam
                roam_records = parse_roam_track(raw_roam)
                user["roam_track"] = roam_records

                if not roam_records:
                    yield _step(f"{prefix}漫游轨迹", "warn", "无漫游记录", raw_roam)
                else:
                    last = roam_records[-1]
                    detail_lines = [f"共 {len(roam_records)} 条漫游记录，最近一次："]
                    detail_lines.append(
                        f"  {last['time']}  {last['ap_name']}(radio {last['radio_id']})  "
                        f"RSSI 进/出: {last['in_rssi']}/{last['out_rssi']}dBm  "
                        f"速率: {last['rx_rate']}/{last['tx_rate']}Mbps"
                    )
                    # 统计频繁漫游（最近10条内同一时间段切换超过3次）
                    if len(roam_records) >= 5:
                        recent = roam_records[-10:]
                        ap_switches = len(set(r["ap_name"] for r in recent))
                        if ap_switches >= 4:
                            detail_lines.append(f"  ⚠ 最近 {len(recent)} 次漫游涉及 {ap_switches} 个不同AP，存在频繁漫游")
                    yield _step(f"{prefix}漫游轨迹", "ok", "\n".join(detail_lines), raw_roam)


    except Exception as e:
        logger.exception("AC 查询异常")
        yield _step("连接AC异常", "error", str(e))
        return

    # ── Step 最终: Claude AI 分析 ─────────────────────────
    yield _step("AI 分析中", "running", "正在综合所有数据进行分析...")

    try:
        conclusion = _ai_analyze(collected, ai_provider)
    except Exception as e:
        logger.exception("AI 分析异常")
        yield _step("AI 分析", "error", f"AI 分析失败：{e}")
        return

    yield _step("诊断完成", "done", conclusion)


# ─────────────────────────────────────────────────────────────
# AI 分析（多厂商）
# ─────────────────────────────────────────────────────────────
def _build_prompt(data: dict) -> str:
    raw_summary   = "\n\n".join(f"[{k}]\n{v}" for k, v in data["raw_outputs"].items())
    users_summary = json.dumps(data["users"], ensure_ascii=False, indent=2)
    knowledge_section = f"\n## 本公司网络背景知识\n{_NETWORK_KNOWLEDGE}\n" if _NETWORK_KNOWLEDGE else ""
    return f"""你是一位资深的华为无线网络工程师，请根据以下从华为AC控制器收集到的诊断数据，对用户的网络问题进行专业分析。{knowledge_section}

## 用户反映的问题
{data['description']}

## 用户会话信息
{users_summary}

## AC 控制器原始输出数据
{raw_summary}

## 诊断阈值参考
- 信号强度：> -70dBm 正常，-70 ~ -80dBm 偏弱，< -80dBm 很差
- 信道利用率：< 60% 正常，60~80% 偏忙，> 80% 拥塞
- AP 在线用户数：< 30 正常，30~50 偏多，> 50 过载
- 协商速率：> 54Mbps 正常，< 24Mbps 偏低
- 漫游分析：漫游时 RSSI 进/出反映切换前后信号；同一时间段频繁切换多个AP说明覆盖重叠或信号边缘；漫游时间与报障时间吻合说明漫游切换是故障触发点
- 无线统计：Trigger roam failed > 0 说明漫游切换失败，可能导致短暂断线；STA power save percent 高说明终端省电积极，可能影响响应速度

## 要求
严格按以下格式输出，不要添加多余文字：

### 数据概览
每行一项，格式：「指标名：数值（参考范围）| 评级」，评级用 ✅正常 / ⚠️偏弱 / ❌异常
包含：AP名称、频段/信道、RSSI（>-70正常/-70~-80偏弱/<-80很差）、Tx速率（>54Mbps正常/<24Mbps偏低）、信道利用率（<60%正常/60~80%偏忙/>80%拥塞）、在线用户数（<30正常/30~50偏多/>50过载）
漫游记录：每条一行「时间 → AP名(radioX) 进/出RSSI: x/xdBm」，最多展示最近5条

### 问题分析
最多3条，每条格式：「🔴/🟡/🟢 原因（一句话）」

### 建议
- 若所有指标正常：只给员工1条优化建议（如换个位置/重连/靠近AP等）
- 若有异常指标：给工程师1-2条处理建议，不需要告知员工

### 结论
一句话
"""


def _ai_analyze(data: dict, provider: str = "bedrock") -> str:
    prompt = _build_prompt(data)

    if provider == "deepseek":
        return _call_openai_compat(
            api_key=config.DEEPSEEK_API_KEY,
            base_url="https://api.deepseek.com/v1",
            model=config.DEEPSEEK_MODEL,
            prompt=prompt,
        )

    if provider == "qwen":
        return _call_openai_compat(
            api_key=config.QWEN_API_KEY,
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            model=config.QWEN_MODEL,
            prompt=prompt,
        )

    # 默认：AWS Bedrock (Claude)
    bedrock = boto3.client(
        service_name="bedrock-runtime",
        region_name=config.AWS_REGION,
        aws_access_key_id=config.AWS_AK,
        aws_secret_access_key=config.AWS_SK,
    )
    body = json.dumps({
        "anthropic_version": "bedrock-2023-05-31",
        "max_tokens": 2000,
        "messages": [{"role": "user", "content": prompt}],
    })
    response = bedrock.invoke_model(modelId=config.CLAUDE_MODEL, body=body)
    result = json.loads(response["body"].read())
    return result["content"][0]["text"]


def _call_openai_compat(api_key: str, base_url: str, model: str, prompt: str) -> str:
    """通用 OpenAI 兼容接口调用（DeepSeek / Qwen 均支持）。"""
    payload = json.dumps({
        "model": model,
        "max_tokens": 2000,
        "messages": [{"role": "user", "content": prompt}],
    }).encode()
    req = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        result = json.loads(resp.read())
    return result["choices"][0]["message"]["content"]


# ── 避免 re 重复 import ──────────────────────────────────────
import re  # noqa: E402  (已在顶部逻辑中用到，此处补全)
