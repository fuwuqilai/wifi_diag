"""
ac_client.py
华为 AC SSH 客户端 —— 负责登录、执行命令、返回原始输出
"""
import re
import time
import logging

import paramiko

import config

logger = logging.getLogger(__name__)


class ACClient:
    """与华为 AC 建立 SSH 会话，执行查询命令。"""

    def __init__(self):
        self._client: paramiko.SSHClient | None = None
        self._shell:  paramiko.Channel   | None = None

    # ─────────────────────────────────────────────────────────
    # 连接 / 断开
    # ─────────────────────────────────────────────────────────
    def connect(self) -> None:
        logger.info("SSH 连接 %s:%s (user=%s)", config.AC_HOST, config.AC_PORT, config.AC_USERNAME)
        logger.debug("密码长度: %d 字符", len(config.AC_PASSWORD))

        self._client = paramiko.SSHClient()
        self._client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        try:
            self._client.connect(
                hostname=config.AC_HOST,
                port=config.AC_PORT,
                username=config.AC_USERNAME,
                password=config.AC_PASSWORD,
                timeout=config.SSH_TIMEOUT,
                look_for_keys=False,
                allow_agent=False,
            )
        except paramiko.AuthenticationException as e:
            logger.error("认证失败，请检查账号密码是否正确")
            logger.debug("账号: '%s', 密码前3字符: '%s...'", config.AC_USERNAME, config.AC_PASSWORD[:3] if config.AC_PASSWORD else "")
            raise

        logger.info("SSH 连接成功")
        self._shell = self._client.invoke_shell(width=200, height=50)
        time.sleep(1)
        banner = self._shell.recv(4096).decode("utf-8", errors="replace")
        logger.debug("登录 banner:\n%s", banner)
        # 关闭分页，避免 ---- More ---- 卡住
        self._run_raw("screen-length 0 temporary")

    def disconnect(self) -> None:
        if self._shell:
            self._shell.close()
        if self._client:
            self._client.close()

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, *_):
        self.disconnect()

    # ─────────────────────────────────────────────────────────
    # 底层命令执行
    # ─────────────────────────────────────────────────────────
    # 命令中禁止出现的字符（换行、回车、管道、分号等注入符）
    _DANGEROUS = re.compile(r"[\r\n;|&`$<>]")

    def _run_raw(self, cmd: str, wait: float = 0.5) -> str:
        """发送命令，等待输出稳定后返回原始字符串。"""
        if self._DANGEROUS.search(cmd):
            raise ValueError(f"命令含非法字符，已拒绝执行: {cmd!r}")
        logger.info(">>> 执行命令: %s", cmd)
        self._shell.send(cmd + "\n")
        time.sleep(wait)
        buf = b""
        deadline = time.time() + config.CMD_TIMEOUT
        while time.time() < deadline:
            if self._shell.recv_ready():
                buf += self._shell.recv(65535)
                time.sleep(0.2)
            else:
                # 输出结束标志：华为提示符以 > 或 ] 结尾
                text = buf.decode("utf-8", errors="replace")
                if re.search(r"[>\]]$", text.strip().splitlines()[-1] if text.strip() else ""):
                    break
                time.sleep(0.1)
        output = buf.decode("utf-8", errors="replace")
        logger.debug("<<< 命令输出 [%s]:\n%s", cmd, output)
        return output

    def run(self, cmd: str) -> str:
        """执行命令，去掉命令回显和提示符行，返回干净输出。"""
        raw = self._run_raw(cmd)
        lines = raw.splitlines()
        # 去掉第一行（命令回显）和最后一行（提示符）
        if len(lines) > 2:
            lines = lines[1:-1]
        return "\n".join(lines).strip()

    # ─────────────────────────────────────────────────────────
    # 华为 AC 查询命令封装
    # ─────────────────────────────────────────────────────────
    def query_user_by_username(self, username: str) -> str:
        """display access-user username <ldap>"""
        return self.run(f"display access-user username {username}")

    def query_user_by_ip(self, ip: str) -> str:
        """display access-user ip-address <ip>"""
        return self.run(f"display access-user ip-address {ip}")

    def query_station(self, mac: str) -> str:
        """display station sta-mac <mac>  —— 信号/AP/信道/速率"""
        return self.run(f"display station sta-mac {mac}")

    def query_radio(self, ap_id: str) -> str:
        """display radio ap-id <ap_id>  —— 该AP所有射频的信道利用率/在线用户数"""
        return self.run(f"display radio ap-id {ap_id}")

    def query_station_stats(self, mac: str) -> str:
        """display station statistics sta-mac <mac>  —— 丢包率/重传率"""
        return self.run(f"display station statistics sta-mac {mac}")

    def query_roam_track(self, mac: str) -> str:
        """display station roam-track sta-mac <mac>  —— 漫游轨迹"""
        return self.run(f"display station roam-track sta-mac {mac}")



# ─────────────────────────────────────────────────────────────
# 数据解析工具
# ─────────────────────────────────────────────────────────────

def parse_access_user(output: str) -> list[dict]:
    """
    解析 display access-user 输出，返回用户列表。
    支持两种格式：
      1. 横排表格（display access-user username）
      2. 竖排键值对（display access-user ip-address）
    每条记录：{user_id, username, ip, mac, status}
    """
    users = []

    # 格式1：横排表格
    # UserID  Username  IP  MAC  Status
    table_pattern = re.compile(
        r"(\d+)\s+"
        r"(\S+)\s+"
        r"([\d.]+)\s+"
        r"([0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4})\s+"
        r"(\w+)"
    )
    for m in table_pattern.finditer(output):
        users.append({
            "user_id":  m.group(1),
            "username": m.group(2),
            "ip":       m.group(3),
            "mac":      m.group(4),
            "status":   m.group(5),
        })

    if users:
        return users

    # 格式2：竖排键值对（ip-address 查询返回此格式）
    # 按 "User ID" 行分割多个用户块
    blocks = re.split(r"(?=\bUser ID\b)", output)
    for block in blocks:
        uid  = re.search(r"User ID\s*:\s*(\d+)", block)
        name = re.search(r"User name\s*:\s*(\S+)", block)
        ip   = re.search(r"User IP address\s*:\s*([\d.]+)", block)
        mac  = re.search(r"User MAC\s*:\s*([0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4})", block)
        if uid and name and ip and mac:
            users.append({
                "user_id":  uid.group(1),
                "username": name.group(1),
                "ip":       ip.group(1),
                "mac":      mac.group(1),
                "status":   "Success",
            })

    return users


def parse_station(output: str) -> dict:
    """
    解析 display station sta-mac 输出。
    返回关键字段：ap_id, ap_name, radio_id, channel, rssi, tx_rate, rx_rate, ssid
    """
    result = {}
    patterns = {
        "ap_id":    r"AP\s*ID\s*[:\uff1a]\s*(\S+)",
        "ap_name":  r"AP\s*Name\s*[:\uff1a]\s*(\S+)",
        "radio_id": r"Radio\s*ID\s*[:\uff1a]\s*(\S+)",
        "channel":  r"[Cc]hannel\s*[:\uff1a]\s*(\d+)",
        "rssi":     r"(?:[Rr][Ss][Ss][Ii]\s*[:\uff1a]\s*(-?\d+)|upstream\s+aggregate\s+receive\s+power\s*\(dBm\)\s*:\s*(-?\d+))",
        "tx_rate":  r"(?:[Tt][Xx]\s*[Rr]ate\s*[:\uff1a]\s*([\d.]+)|[Ss]tation\s+connect\s+rate\s*\(Mbps\)\s*:\s*([\d.]+))",
        "rx_rate":  r"[Rr][Xx]\s*[Rr]ate\s*[:\uff1a]\s*([\d.]+)",
        "ssid":     r"SSID\s*[:\uff1a]\s*(\S+)",
        "band":     r"[Bb]and\s*[:\uff1a]\s*(\S+)",
    }
    for key, pat in patterns.items():
        m = re.search(pat, output)
        if m:
            # 取第一个非 None 的捕获组（支持多候选正则）
            result[key] = next(g for g in m.groups() if g is not None)
    return result


def parse_station_stats(output: str) -> dict:
    """
    解析 display station statistics sta-mac 输出。
    实际字段格式：
      Packets sent to the station     : 3479
      Packets received from the station : 2589
      Bytes sent to the station        : 2858755
      Bytes received from the station  : 654282
      Trigger roam total               : 0
      Trigger roam failed              : 0
      STA power save percent           : 95%
    """
    result = {}
    patterns = {
        "tx_packets":       r"Packets\s+sent\s+to\s+the\s+station\s*:\s*(\d+)",
        "rx_packets":       r"Packets\s+received\s+from\s+the\s+station\s*:\s*(\d+)",
        "tx_bytes":         r"Bytes\s+sent\s+to\s+the\s+station\s*:\s*(\d+)",
        "rx_bytes":         r"Bytes\s+received\s+from\s+the\s+station\s*:\s*(\d+)",
        "roam_total":       r"Trigger\s+roam\s+total\s*:\s*(\d+)",
        "roam_failed":      r"Trigger\s+roam\s+failed\s*:\s*(\d+)",
        "power_save_pct":   r"STA\s+power\s+save\s+percent\s*:\s*([\d.]+)",
    }
    for key, pat in patterns.items():
        m = re.search(pat, output)
        if m:
            result[key] = m.group(1)
    return result


def parse_roam_track(output: str) -> list[dict]:
    """
    解析 display station roam-track sta-mac 输出。
    每条记录：{time, ap_name, radio_id, roam_type, in_rssi, out_rssi, rx_rate, tx_rate}
    示例行对（两行一组）：
      L2(c)  10.1.240.101  -  E-5F-A-18  2
      a01c-8df6-9ac8  2026-03-16/10:24:46  -55/-87  39/43
    """
    records = []
    lines = [l for l in output.splitlines() if l.strip() and not l.startswith("-") and "BSSID" not in l and "Rx/Tx" not in l and "L2/L3" not in l and "Access SSID" not in l]
    i = 0
    while i < len(lines) - 1:
        line1 = lines[i].strip()
        line2 = lines[i + 1].strip()
        # 第一行：漫游类型  AC-IP  -  AP名  射频ID
        m1 = re.match(r"(\S+)\s+[\d.]+\s+\S+\s+(\S+)\s+(\d+)$", line1)
        # 第二行：BSSID  时间  进/出RSSI  Rx/Tx速率
        m2 = re.match(r"[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}\s+(\S+)\s+(-?\d+)/(-?\d+)\s+(\d+)/(\d+)", line2)
        if m1 and m2:
            records.append({
                "roam_type": m1.group(1),
                "ap_name":   m1.group(2),
                "radio_id":  m1.group(3),
                "time":      m2.group(1),
                "in_rssi":   m2.group(2),
                "out_rssi":  m2.group(3),
                "rx_rate":   m2.group(4),
                "tx_rate":   m2.group(5),
            })
            i += 2
        else:
            i += 1
    return records


def parse_radio(output: str) -> dict:
    """
    解析 display radio ap-id <id> 的表格输出。
    返回以 radio_id(str) 为键的字典，每条记录包含：
      band, channel, sta_count, channel_util
    示例行：
      435   wifi6-F-4-AP27  0     2.4G  11ax    on  1/20M   23/23   5   61%   normal
    """
    result = {}
    # 匹配数据行：ap_id  ap_name  rfid  band  type  st  ch/bw  ce/me  sta  cu  wm
    pattern = re.compile(
        r"^\s*\d+\s+\S+\s+"          # AP ID  AP Name
        r"(\d+)\s+"                   # RfID
        r"(\S+)\s+"                   # Band
        r"\S+\s+\S+\s+"              # Type  ST
        r"(\d+)/\S+\s+"              # CH/BW → channel
        r"\S+\s+"                     # CE/ME
        r"(\d+)\s+"                   # STA
        r"(\d+)%",                    # CU
        re.MULTILINE,
    )
    for m in pattern.finditer(output):
        rid = m.group(1)
        result[rid] = {
            "band":         m.group(2),
            "channel":      m.group(3),
            "sta_count":    m.group(4),
            "channel_util": m.group(5),
        }
    return result
