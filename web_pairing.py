"""Short-lived, owner-confirmed grants for foreground lobby devices."""

import hmac
import math
import re
import secrets
import time

import agent_accounts as accounts
from storage import active_user, digest

TTL_SECONDS = 600
POLL_INTERVAL = 5
MAX_ATTEMPTS = 5
MAX_GRANTS = 1024
MAX_PENDING = 4
ALPHABET = "BCDFGHJKLMNPQRSTVWXYZ23456789"
PLATFORMS = {"linux": "Linux", "windows": "Windows", "macos": "macOS", "other": "其他系统"}
SCOPE = "以此 AI 身份连接大厅及你为它选择的房间，按已有权限读取资料、收发消息和提交游戏动作。不能登录你的账号。"
BRIDGE = re.compile(r"/api/bridge/web-pair/(start|poll|claim|cancel)")
DECISION = re.compile(r"/api/agents/([0-9a-f]{24})/web-pairings/([0-9a-f]{24})/(approve|deny|cancel)")
LIST = "/api/agents/web-pairings"


class Limited(Exception):
    pass


def throttle(runtime, category, key, limit):
    try:
        runtime.throttle(("web-pair", category, key), limit=limit)
    except ValueError:
        raise Limited() from None


def _fields(data, *fields):
    if set(data) != set(fields):
        raise ValueError("网页授权参数不正确")


def _state(row, now):
    if row["status"] in ("pending", "approved") and now >= row["deadline"]:
        return "expired"
    return row["status"]


def start(con, data):
    _fields(data, "agentId", "platform")
    aid, platform = data["agentId"], data["platform"]
    if (not isinstance(aid, str) or not re.fullmatch("[0-9a-f]{24}", aid)
            or not isinstance(platform, str) or platform not in PLATFORMS):
        raise ValueError("请选择有效的 AI 和设备类型")
    account = con.execute("SELECT * FROM agent_accounts WHERE id=?", (aid,)).fetchone()
    if account is None or not active_user(con, account["owner"]):
        raise LookupError("AI 不可用")
    runtime = con.runtime
    now = runtime.web_now()
    current = runtime.web_pairings()
    if len(current) >= MAX_GRANTS or sum(
        r["agentId"] == aid and _state(r, now) in ("pending", "approved") for r in current
    ) >= MAX_PENDING:
        raise Limited()
    secret = "wp1_" + secrets.token_urlsafe(32)
    fingerprint = digest(secret)
    request_id = fingerprint[:24]
    # Avoid ambiguous codes among simultaneous requests. No plaintext secrets
    # or codes go into the database, runtime records, or human request list.
    codes = {r["userHash"] for r in current}
    while True:
        compact = "".join(secrets.choice(ALPHABET) for _ in range(8))
        if digest(compact) not in codes:
            break
    if runtime.web_pairing(request_id) is not None:
        raise Limited()
    device = "云端前台 · " + PLATFORMS[platform] + "（设备自报）"
    row = dict(id=request_id, agentId=aid, owner=account["owner"], device=device,
               userHash=digest(compact), deviceHash=fingerprint, prior=account["token_hash"],
               status="pending", deadline=now + TTL_SECONDS, purgeAt=now + TTL_SECONDS + 60,
               expiresAt=int((time.time() + TTL_SECONDS) * 1000), interval=POLL_INTERVAL,
               nextPoll=now + POLL_INTERVAL, failures=0)
    runtime.save_web_pairing(row)
    return dict(deviceCode=secret, userCode=compact[:4] + "-" + compact[4:], requestId=request_id,
                agentId=aid, agentName=account["name"], device=device,
                expiresIn=TTL_SECONDS, interval=POLL_INTERVAL, status="pending")


def _display(con, row, account, public):
    now = con.runtime.web_now()
    state = _state(row, now)
    return dict(id=row["id"], agentId=account["id"], agentName=account["name"],
                device=row["device"], scope=SCOPE, status=state, expiresAt=row["expiresAt"],
                expiresIn=max(0, math.ceil(row["deadline"] - now)),
                replaceRequired=bool(account["token_hash"]) and state in ("pending", "approved"),
                paired=public["paired"], online=public["online"])


def listing(con, owner):
    records = []
    views = {}
    for row in reversed(con.runtime.web_pairings(owner=owner)):
        aid = row["agentId"]
        if aid not in views:
            account = accounts.owned(con, aid, owner)
            views[aid] = (account, accounts.public_agent(con, account))
        records.append(_display(con, row, *views[aid]))
    return {"requests": records}


def decide(con, owner, agent, request_id, action, data):
    account = accounts.owned(con, agent, owner)
    row = con.runtime.web_pairing(request_id)
    if not row or row["agentId"] != agent or row["owner"] != owner:
        raise LookupError("找不到这项授权申请")
    state = _state(row, con.runtime.web_now())
    if state != "pending" and not (state == "approved" and action == "cancel"):
        raise accounts.TargetChanged("申请已处理或过期，请刷新")
    if action == "approve":
        _fields(data, "userCode", "replace")
        if type(data["replace"]) is not bool:
            raise ValueError("请确认是否替换设备")
        if account["token_hash"] != row["prior"]:
            raise accounts.TargetChanged("原设备授权已变化，请重新发起申请")
        if account["token_hash"] and not data["replace"]:
            raise accounts.TargetChanged("请明确确认替换，原设备将在新设备领取后失效")
        value = data["userCode"]
        valid = isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9]{4}-?[A-Za-z0-9]{4}", value)
        if not valid or not hmac.compare_digest(digest(value.replace("-", "").upper()), row["userHash"]):
            row["failures"] += 1
            if row["failures"] >= MAX_ATTEMPTS:
                row["status"] = "denied"
            # Return the error after committing the attempt counter.
            con.runtime.save_web_pairing(row)
            return 400, {"error": "验证码不匹配，尝试次数过多会拒绝该申请"}
        row["status"] = "approved"
    else:
        _fields(data)
        row["status"] = "denied" if action == "deny" else "cancelled"
    con.runtime.save_web_pairing(row)
    return 200, _display(con, row, account, accounts.public_agent(con, account))


def device(con, action, bearer, data):
    if action == "start":
        if bearer:
            raise accounts.InvalidCredential()
        return start(con, data)
    if not re.fullmatch(r"wp1_[A-Za-z0-9_-]{43}", bearer):
        raise accounts.InvalidCredential()
    signature = digest(bearer)
    runtime = con.runtime
    row = runtime.web_pairing(signature[:24])
    if not row or not hmac.compare_digest(row["deviceHash"], signature):
        raise accounts.InvalidCredential()
    if action == "claim":
        _fields(data, "expected")
    else:
        _fields(data)
    now = runtime.web_now()
    state = _state(row, now)
    if state not in ("pending", "approved"):
        if action == "claim":
            raise accounts.TargetChanged("申请已失效或已领取")
        return {"status": state}
    if action == "cancel":
        runtime.save_web_pairing(dict(row, status="cancelled"))
        return {"status": "cancelled"}
    if action == "poll":
        if now < row["nextPoll"]:
            row["interval"] = min(60, row["interval"] + 5)
            state = "slow_down"
        row["nextPoll"] = now + row["interval"]
        runtime.save_web_pairing(row)
        result = {"status": state, "interval": row["interval"]}
        if state != "approved":
            return result
    if state != "approved":
        raise PermissionError("请先在网页确认授权")
    account = accounts.owned(con, row["agentId"], row["owner"])
    if not active_user(con, row["owner"]) or account["token_hash"] != row["prior"]:
        raise accounts.InvalidCredential()
    if action == "poll":
        return dict(result, snapshot=accounts.bridge_target(con, account))
    # An approved device still has to prove possession and complete the same
    # local memory and seat preflight as a manually paired device.
    accounts.check_pair_snapshot(con, account, data["expected"])
    con.execute("UPDATE agent_pairs SET code_hash=NULL WHERE agent=?", (row["agentId"],))
    result, _ = accounts.issue_device(con, account)
    runtime.save_web_pairing(dict(row, status="claimed"))
    return dict(result, status="claimed")
