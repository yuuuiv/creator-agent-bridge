#!/usr/bin/env python3
"""Offline, read-only bridge for creator discovery, invite previews and quote drafts."""

import argparse
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

HOME = Path(__file__).resolve().parent
FIXTURES = HOME / "fixtures"
SCREEN, PLAN, DRAFT = "screen_creators", "plan_invite_batch", "draft_negotiation"
GO, NEED, HUMAN, DENY, LIMIT = "可推进", "需补信息", "需人确认", "越权拒绝", "成本受限"
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
TEXT_FILTERS = {"platform", "region", "language", "skinTone", "gender"}
RANGES = {"follower": "followers", "avgViews": "avgViews"}
NUM_FILTERS = {name + bound for name in RANGES for bound in ("Min", "Max")}


class Forbidden(ValueError):
    """Unsupported tool or parameter. Do not forward the original content."""


class MissingField(ValueError):
    """A required tool parameter was not supplied."""


class GatewayError(Exception):
    def __init__(self, status, retry_after=None):
        super().__init__()
        self.status = status
        self.retry_after = retry_after


def require(condition):
    if not condition:
        raise ValueError("invalid input")


def identifier(value):
    require(isinstance(value, str) and ID.fullmatch(value))
    return value


def natural(value):
    return type(value) is int and value >= 0


def nonnegative_json_integer(value):
    # JSON Schema treats 1 and 1.0 alike. Keep booleans and fractions out.
    return natural(value) or (type(value) is float and value.is_integer() and value >= 0)


def fields(obj, required, optional=()):
    require(isinstance(obj, dict))
    if obj.keys() - set(required) - set(optional):
        raise Forbidden()
    if not obj.keys() >= set(required):
        raise MissingField()


def validate(tool, params):
    """Fail closed before calling even an injected transport."""
    if tool == SCREEN:
        fields(params, (), TEXT_FILTERS | NUM_FILTERS | {"mode", "aiQuery"})
        require(params.get("mode", "pro") in ("pro", "keyword"))
        if params.get("mode") == "keyword":
            if "aiQuery" not in params:
                raise MissingField()
        else:
            require("aiQuery" not in params)
        for key in params.keys() & (TEXT_FILTERS | {"aiQuery"}):
            value = params[key]
            require(
                isinstance(value, str) and value.strip() and len(value) <= (100 if key == "aiQuery" else 64)
            )
        for key in params.keys() & NUM_FILTERS:
            require(nonnegative_json_integer(params[key]))
        for key in RANGES:
            require(params.get(key + "Min", 0) <= params.get(key + "Max", float("inf")))
    elif tool == PLAN:
        fields(params, {"projectId", "creatorIds"})
        identifier(params["projectId"])
        validate_ids(params["creatorIds"])
    elif tool == DRAFT:
        fields(params, {"threadId", "negotiationItems"})
        identifier(params["threadId"])
        items = params["negotiationItems"]
        require(isinstance(items, list) and 1 <= len(items) <= 100)
        for item in items:
            fields(item, {"amountMinor"})
            require(nonnegative_json_integer(item["amountMinor"]) and item["amountMinor"] <= 10**9)
    else:
        raise Forbidden()


def validate_ids(creators):
    require(isinstance(creators, list) and 1 <= len(creators) <= 1000)
    for cid in creators:
        identifier(cid)


def make_https_call_tool(*, base_url, post_json, timeout_ms=10_000):
    """Bind the trusted gateway transport outside the agent. The CLI stays offline.

    post_json(url, payload, timeout_ms=...) returns (status, retry_after_s, body).
    The host controls the endpoint and authentication. No credentials go in params.
    """
    endpoint = urlsplit(base_url)
    require(endpoint.scheme == "https" and endpoint.hostname and endpoint.username is None)
    require(not endpoint.query and not endpoint.fragment)
    require(natural(timeout_ms) and timeout_ms > 0 and callable(post_json))
    url = base_url.rstrip("/") + "/tools"

    def call_tool(tool_name, params):
        validate(tool_name, params)
        payload = {"tool_name": tool_name, "params": params}
        status, retry_after_s, body = post_json(url, payload, timeout_ms=timeout_ms)
        if not natural(status) or not 200 <= status < 300:
            raise GatewayError(status, retry_after_s)
        return json.loads(body)

    return call_tool


def filter_creators(creators, criteria):
    """Use inclusive ranges. Equal follower counts keep the original order."""
    validate(SCREEN, criteria)
    query = {"platform": "TikTok", "region": "Global", "language": "all", **criteria}
    exact = {k: query[k].strip().casefold() for k in query.keys() & TEXT_FILTERS}
    if exact["region"] == "global":
        del exact["region"]
    if exact["language"] == "all":
        del exact["language"]

    def matches(c):
        if not isinstance(c, dict) or c.get("hasContact") is not True or not natural(c.get("followers")):
            return False
        for key, expected in exact.items():
            actual = c.get(key)
            if not isinstance(actual, str) or actual.strip().casefold() != expected:
                return False
        for prefix, field in RANGES.items():
            low, high = query.get(prefix + "Min"), query.get(prefix + "Max")
            value = c.get(field)
            if low is not None and (not natural(value) or value < low):
                return False
            if high is not None and (not natural(value) or value > high):
                return False
        if "aiQuery" not in query:
            return True
        name = c.get("name")
        return isinstance(name, str) and query["aiQuery"].strip().casefold() in name.casefold()

    return sorted(filter(matches, creators), key=lambda c: c["followers"], reverse=True)


def mailbox(value):
    """Conservative syntax check for fixtures; production uses server validation."""
    email = value.strip().casefold() if isinstance(value, str) else ""
    local, _, domain = email.partition("@")
    if len(email) > 254 or len(local) > 64 or not re.fullmatch(r"[\w%+-]+(?:\.[\w%+-]+)*", local):
        return ""
    labels = domain.split(".")
    if len(labels) < 2 or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x) for x in labels):
        return ""
    return email


def plan_invite_batch(creators, project):
    """Only IDs cross the request boundary. 'project' is a trusted server snapshot."""
    validate_ids(creators)
    require(type(project["expired"]) is bool)
    contacts, existing = project["contacts"], project.get("existing", {})
    require(isinstance(contacts, dict) and isinstance(existing, dict))
    # Reserve active addresses before walking the batch, even for a different ID.
    reserved = {address for cid in existing if (address := mailbox(contacts.get(cid)))}
    ids, emails = set(), set()

    def classify(cid):
        if cid in ids:
            return "duplicate", "duplicate_in_request"
        ids.add(cid)
        if project["expired"]:
            return "skipped", "project_expired"
        prev = existing.get(cid)
        if prev in ("queued", "sent"):
            return "duplicate", "already_" + prev
        if prev == "retry_pending":
            return "duplicate", "retry_pending"
        if prev is not None:
            return "failed", "unknown_state"
        email = mailbox(contacts.get(cid))
        if not email:
            return "skipped", "no_email"
        if email in reserved or email in emails:
            return "duplicate", "duplicate_email"
        emails.add(email)
        if len(emails) > 200:
            return "failed", "batch_limit_exceeded"
        return "planned", "awaiting_confirmation"

    rows = []
    for cid in creators:
        status, reason = classify(cid)
        rows.append({"creatorId": cid, "status": status, "reason": reason})
    return rows


def check_negotiation_items(items, deliverables):
    return isinstance(items, list) and isinstance(deliverables, list) and len(items) == len(deliverables)


class FixtureTools:
    """An in-process stand-in for the authorized server. Never a write client."""

    def __init__(self, data, mock=None):
        self.data = data
        self.mock = mock

    def project_snapshot(self, project_id):
        project = self.data["projects"][project_id]
        allowed = {c["creatorId"] for c in self.data["creators"] if c["hasContact"] is True}
        existing = dict(project.get("existing", {}))
        # Receipts are the current states here, not an unordered stream of past events.
        for row in self.data.get("inviteResults", []):
            if not isinstance(row, dict) or row.get("projectId") != project_id:
                continue
            cid = row.get("creatorId")
            if not isinstance(cid, str):
                continue
            if row.get("status") == "queued":
                existing.setdefault(cid, "queued")
            elif row.get("status") == "failed" and row.get("reason") == "drain_budget_exceeded":
                existing.setdefault(cid, "retry_pending")
        # A missing profile metric cannot release an address reserved by an existing task.
        contacts = {
            cid: address
            for cid, address in project["contacts"].items()
            if cid in allowed or cid in existing
        }
        return {**project, "contacts": contacts, "existing": existing}

    def call_tool(self, tool_name, params):
        validate(tool_name, params)
        if self.mock is not None:
            status = self.mock["status"]
            if status != 200:
                raise GatewayError(status, self.mock.get("retryAfter"))
            return json.loads(self.mock["body"])
        if tool_name == SCREEN:
            return [c["creatorId"] for c in filter_creators(self.data["creators"], params)]
        if tool_name == PLAN:
            return plan_invite_batch(params["creatorIds"], self.project_snapshot(params["projectId"]))
        thread = self.data["threads"][params["threadId"]]
        items, target = params["negotiationItems"], thread["deliverables"]
        require(isinstance(target, list))
        return {
            "aligned": check_negotiation_items(items, target),
            "count": len(target),
            "currency": thread["currency"],
        }


# All messages are local templates. Untrusted response text never enters Markdown.
INVITES = {
    ("planned", "awaiting_confirmation"): (HUMAN, "仅预览。请核对收件人、项目与非空正文，再到后台确认。"),
    ("queued", ""): (GO, "仅入队，送达未知。查询后续回执，勿重复提交。"),
    ("skipped", "no_email"): (NEED, "本行跳过。请在后台核实有效联系方式，再生成计划。"),
    ("skipped", "project_expired"): (HUMAN, "本行跳过。请负责人选择有效项目后重新预览。"),
    ("duplicate", "duplicate_in_request"): (GO, "本次请求内 ID 重复。仅核对首次出现的行。"),
    ("duplicate", "duplicate_email"): (HUMAN, "同邮箱已去重。请核对保留行对应的达人，勿重复邀请。"),
    ("duplicate", "already_queued"): (GO, "同项目已有排队记录，查原记录。"),
    ("duplicate", "retry_pending"): (GO, "原行需重试。等待投递服务下轮处理，勿重复提交。"),
    ("duplicate", "already_sent"): (GO, "同项目有历史发送记录，查原回执，勿重发。"),
    ("failed", "batch_limit_exceeded"): (HUMAN, "超过 200 个有效邮箱。请拆批后分别预览并确认。"),
    ("failed", "drain_budget_exceeded"): (GO, "需重试。由投递服务下轮处理，跟踪原行，勿新建邀请。"),
}


def decision(ref, source, fact, category, action, blocker=None, confidence=1):
    return {
        "object_id": ref,
        "category": category,
        "confidence": confidence,
        "blockers": [blocker] if blocker else [],
        "recommended_next_action": action,
        "evidence": [{"source": source, "ref": ref, "fact": fact}],
    }


def invite_decision(ref, source, row):
    pair = row["status"], row.get("reason", "")
    if pair not in INVITES or (source == "invite_results" and pair[0] == "planned"):
        return decision(
            ref, source, "unknown_state", HUMAN, "暂不判断投递结果，请人工核对原回执。", "unknown_state", 0
        )
    category, action = INVITES[pair]
    fact = "/".join(filter(None, pair))
    return decision(ref, source, fact, category, action, pair[1] or None)


def run_request(request, ref, call_tool, errors):
    """'call_tool' can be replaced by a scoped HTTPS adapter with the same signature."""
    tool, params = request["tool"], request["params"]
    validate(tool, params)
    value = call_tool(tool, params)
    if tool == SCREEN:
        require(isinstance(value, list))
        ids = [identifier(cid) for cid in value]
        if not ids:
            return [decision(ref, tool, "匹配 0 人", NEED, "请核实或放宽筛选条件。", "no_match")]
        return [
            decision(
                ref, tool, f"匹配 {len(ids)} 人 · {', '.join(ids)}", GO, "核对名单后，选择项目生成预览。"
            )
        ]
    if tool == PLAN:
        require(isinstance(value, list) and len(value) == len(params["creatorIds"]))
        rows = []
        for i, (cid, result) in enumerate(zip(params["creatorIds"], value), 1):
            row_ref = f"{ref}/{params['projectId']}/{i}/{cid}"
            try:
                require(result["creatorId"] == cid)
                require(result["status"] in ("planned", "skipped", "duplicate", "failed"))
                require(result["reason"] != "drain_budget_exceeded")
                rows.append(invite_decision(row_ref, tool, result))
            except DATA_ERRORS as exc:
                row, log = failure(row_ref, exc)
                rows.append(row)
                errors.append(log)
        return rows
    n, actual = len(params["negotiationItems"]), value["count"]
    require(natural(actual) and value["aligned"] is (n == actual))
    ref = f"{ref}/{params['threadId']}"
    fact = f"议价项 {n} / 交付项 {actual}"
    if not value["aligned"]:
        return [
            decision(ref, tool, fact, NEED, "按交付项顺序补齐或修正数量后重新校验。", "length_mismatch")
        ]
    currency = value["currency"]
    require(re.fullmatch("[A-Z]{3}", currency))
    amounts = "、".join(str(int(i["amountMinor"])) for i in params["negotiationItems"])
    return [
        decision(
            ref,
            tool,
            f"{fact} · 草稿 {amounts}（{currency} 最小单位）",
            HUMAN,
            "仅校验数量。请核对顺序、币种和金额，到后台确认。",
            "draft_only",
        )
    ]


def failure(ref, exc):
    """Map known failures to bounded diagnostics; do not interpolate exceptions."""
    log = {"object_id": ref}
    category, source, confidence = NEED, "fixture", 0
    if isinstance(exc, GatewayError):
        source, confidence = "gateway", 1
        status = exc.status
        if not natural(status) or not 100 <= status <= 599:
            status = 0
        log["status"] = status
        if status == 429:
            code, category = "rate_limited", LIMIT
            action = "暂停请求，缺少有效 Retry-After，请人工核实配额。"
            if natural(exc.retry_after):
                log["retry_after_s"] = exc.retry_after
                action = f"调用方至少等待 {exc.retry_after} 秒后按原请求退避重试，勿并发补发。"
        elif status in (401, 403):
            code, category = "auth", DENY
            action = (
                "停止调用，请用户在平台重新登录。"
                if status == 401
                else "停止调用，请管理员核实项目归属与授权。"
            )
        else:
            code, category, action = "gateway_error", HUMAN, "暂停调用，请工程师检查网关。"
    elif isinstance(exc, Forbidden):
        code, category, source, confidence = "forbidden_parameter", DENY, "request", 1
        action = "拒绝未授权的工具或参数，仅可使用白名单字段。"
    elif isinstance(exc, (json.JSONDecodeError, UnicodeError)):
        code, action = "invalid_json", "检查 JSON 编码与完整性后单独重跑。"
    elif isinstance(exc, (KeyError, MissingField)):
        code, action = "missing_field", "核对必填字段及引用的对象，补齐后单独重跑。"
    elif isinstance(exc, OSError):
        code, category, action = "io_error", HUMAN, "检查文件访问权限或服务连接。"
    else:
        code, action = "invalid_data", "核实字段类型、范围和返回结构。"
    log["error"] = code
    fact = code
    if "status" in log:
        fact = f"HTTP {log['status']} · {code}"
    if "retry_after_s" in log:
        fact += f" · Retry-After={log['retry_after_s']}s"
    return decision(ref, source, fact, category, action, code, confidence), log


DATA_ERRORS = (KeyError, ValueError, TypeError, AttributeError, OSError, GatewayError, RecursionError)


def process(data, call_tool=None, prefix=""):
    """Isolate bad rows while keeping valid siblings, even in the same source."""
    decisions, errors, creators = [], [], []

    def record(ref, exc):
        row, log = failure(ref, exc)
        decisions.append(row)
        errors.append(log)

    def rows(key):
        values = data.get(key, [])
        if not isinstance(values, list):
            record(prefix + key, TypeError())
            return []
        return enumerate(values, 1)

    if not isinstance(data, dict) or not data.keys() & {"requests", "inviteResults"}:
        record(prefix + "fixture", KeyError())
        return decisions, errors

    for i, creator in rows("creators"):
        ref = f"{prefix}creator-{i}"
        try:
            ref = prefix + identifier(creator["creatorId"])
            require(type(creator["hasContact"]) is bool)
            if not creator["hasContact"]:
                continue
            require(natural(creator["followers"]) and natural(creator["avgViews"]))
            for key in ("name", "region", "platform", "language"):
                require(isinstance(creator[key], str) and creator[key].strip())
            creators.append(creator)
        except DATA_ERRORS as exc:
            record(ref, exc)

    snapshot = dict(data)
    if "creators" in data:
        snapshot["creators"] = creators
    for i, request in rows("requests"):
        ref = f"{prefix}request-{i}"
        try:
            ref = prefix + identifier(request["id"])
            mock = data.get("mockResponses", {}).get(request["id"])
            invoke = call_tool or FixtureTools(snapshot, mock).call_tool
            decisions.extend(run_request(request, ref, invoke, errors))
        except DATA_ERRORS as exc:
            record(ref, exc)

    for i, receipt in rows("inviteResults"):
        ref = f"{prefix}receipt-{i}"
        try:
            ref = prefix + identifier(receipt["rowId"])
            ref += "/" + identifier(receipt["projectId"]) + "/" + identifier(receipt["creatorId"])
            if receipt["status"] in ("failed", "skipped", "duplicate") and "reason" not in receipt:
                raise KeyError("reason")
            decisions.append(invite_decision(ref, "invite_results", receipt))
        except DATA_ERRORS as exc:
            record(ref, exc)
    return decisions, errors


def read_fixtures(path, call_tool=None):
    paths = sorted(path.glob("*.json")) if path.is_dir() else [path]
    decisions, errors = [], []
    if not paths:
        row, log = failure("fixtures", FileNotFoundError())
        return [row], [log]
    for i, file in enumerate(paths, 1):
        prefix = f"file-{i}/" if len(paths) > 1 else ""
        try:
            data = json.loads(file.read_text(encoding="utf-8-sig"))
            rows, logs = process(data, call_tool, prefix)
            decisions.extend(rows)
            errors.extend(logs)
        except DATA_ERRORS as exc:
            row, log = failure(f"file-{i}", exc)
            decisions.append(row)
            errors.append(log)
    return decisions, errors


def report(rows):
    lines = [
        "# 达人合作处理清单",
        "",
        f"共 {len(rows)} 条判断。预览与草稿均未提交。投递状态仅以独立回执为据。",
        "",
    ]
    for category in (GO, NEED, HUMAN, DENY, LIMIT):
        group = [r for r in rows if r["category"] == category]
        lines.extend([f"## {category}（{len(group)}）", ""])
        if not group:
            lines.extend(["无。", ""])
            continue
        lines.extend(["| 对象标识 | 证据来源 | 证据 | 建议下一步 |", "| --- | --- | --- | --- |"])
        for r in group:
            ev = r["evidence"][0]
            lines.append(
                f"| `{r['object_id']}` | `{ev['source']}` | {ev['fact']} | {r['recommended_next_action']} |"
            )
        lines.append("")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="agent_bridge", description=__doc__)
    parser.add_argument("--fixtures", type=Path, default=FIXTURES, help="JSON file or directory")
    parser.add_argument("--out-dir", type=Path, help="Write both outputs only here")
    args = parser.parse_args(argv)
    results, logs = read_fixtures(args.fixtures)
    output = report(results).encode("utf-8")
    diagnostics = "".join(json.dumps(log, ensure_ascii=False) + "\n" for log in logs).encode("utf-8")
    targets = [args.out_dir] if args.out_dir else [HOME, HOME.parent]
    for folder in targets:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "report.md").write_bytes(output)
        (folder / "errors.log").write_bytes(diagnostics)
    print(f"report.md: {len(results)} decisions | errors.log: {len(logs)} errors")
    return (
        0
        if any(r["evidence"][0]["source"] in (SCREEN, PLAN, DRAFT, "invite_results") for r in results)
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
