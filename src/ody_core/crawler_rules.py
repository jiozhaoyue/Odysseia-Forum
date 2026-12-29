"""Pure domain rules for op/pin/bot/linked classification, protection signals, and event whitelist."""

from __future__ import annotations

import re
import uuid
from typing import Any

from ody_core.models import RecordTypeEntry, utc_now_iso

DEFAULT_KEEP_TAGS: tuple[str, ...] = ("op", "pin", "bot", "linked")

DEFAULT_RECORD_TYPES: tuple[dict[str, Any], ...] = (
    # --- Protection / Bot gates ---
    {"code": "BOT_PROTECT_GATE", "category": "protection", "label_zh": "受机器人保护", "label_en": "Bot protected", "severity": "info", "retryable": False, "description": "帖子包含机器人保护或 /下载 交互入口"},
    {"code": "BOT_PROTECT_REPLY_REQUIRED", "category": "protection", "label_zh": "需回复后调机器人", "label_en": "Reply required before bot", "severity": "warn", "retryable": False, "description": "需先回复帖子再调用下载机器人"},
    {"code": "BOT_PROTECT_CONSENT_REQUIRED", "category": "protection", "label_zh": "需同意协议", "label_en": "Consent required", "severity": "warn", "retryable": False, "description": "需要同意规则/协议后才能领取资源"},
    {"code": "BOT_PROTECT_QUOTA_HIT", "category": "protection", "label_zh": "机器人每日上限", "label_en": "Bot daily quota hit", "severity": "warn", "retryable": False, "description": "机器人反馈今日额度已用完，触发整轮熔断"},
    {"code": "BOT_PROTECT_NO_PANEL", "category": "protection", "label_zh": "无下载面板", "label_en": "No download panel", "severity": "info", "retryable": False, "description": "未返回版本下拉框或下载菜单"},
    {"code": "BOT_PROTECT_NO_RESOURCE", "category": "protection", "label_zh": "机器人无资源登记", "label_en": "No bot resource", "severity": "info", "retryable": False, "description": "机器人未登记该帖可下载资源"},
    {"code": "BOT_PROTECT_NO_URL", "category": "protection", "label_zh": "未返回直链", "label_en": "No direct URL", "severity": "warn", "retryable": True, "description": "已选版本但未获得直链（可能撞额度或临时异常）"},
    {"code": "BOT_PROTECT_PROBE_OK", "category": "protection", "label_zh": "只读探针成功", "label_en": "Probe succeeded", "severity": "info", "retryable": False, "description": "0 额度只读下拉框探测成功"},
    {"code": "BOT_PROTECT_CMD_TIMEOUT", "category": "protection", "label_zh": "机器人交互超时", "label_en": "Bot command timeout", "severity": "error", "retryable": True, "description": "命令提交失败或等待网关交互超时"},
    {"code": "CAPTCHA_OR_VERIFICATION_GATE", "category": "protection", "label_zh": "需验证/身份组门槛", "label_en": "Verification gate", "severity": "warn", "retryable": False, "description": "存在人机验证或身份组解锁提示"},
    # --- Access / Permissions ---
    {"code": "ACCESS_FORBIDDEN_403", "category": "access", "label_zh": "403 无权限跳过", "label_en": "Forbidden 403", "severity": "warn", "retryable": False, "description": "HTTP 403 权限不足，永久标记跳过不再重试"},
    {"code": "USER_TOKEN_ENDPOINT_UNSUPPORTED", "category": "access", "label_zh": "用户令牌不支持端点", "label_en": "User token unsupported", "severity": "info", "retryable": False, "description": "HTTP 403 code 20002，改走 User Token 兼容端点"},
    {"code": "TARGET_NOT_FOUND_404", "category": "access", "label_zh": "目标 404 不存在", "label_en": "Not found 404", "severity": "warn", "retryable": False, "description": "确定 404，仅此事件计入软删计数"},
    {"code": "ACCESS_SKIPPED_CACHED", "category": "access", "label_zh": "命中阻断缓存跳过", "label_en": "Skipped by cached block", "severity": "info", "retryable": False, "description": "命中本地/云端 403 或 404 缓存，跳过请求"},
    # --- Crawl lifecycle ---
    {"code": "GUILD_CHANNELS_SYNCED", "category": "crawl", "label_zh": "真频道树已同步", "label_en": "Guild channels synced", "severity": "info", "retryable": False, "description": "从 Discord 拉取真实服务器、分类与白名单频道树"},
    {"code": "INDEX_DISCOVER_ACTIVE", "category": "crawl", "label_zh": "发现活跃帖", "label_en": "Active threads discovered", "severity": "info", "retryable": False, "description": "枚举活跃帖子并更新/入队"},
    {"code": "INDEX_DISCOVER_ARCHIVED", "category": "crawl", "label_zh": "发现归档帖", "label_en": "Archived threads discovered", "severity": "info", "retryable": False, "description": "按游标枚举归档帖子并更新/入队"},
    {"code": "TARGETED_OP_PIN_START", "category": "crawl", "label_zh": "定向抓取开始", "label_en": "Targeted crawl started", "severity": "info", "retryable": False, "description": "开始执行 op/pin/bot/linked 定向抓取"},
    {"code": "TARGETED_OP_PIN_PAGE", "category": "crawl", "label_zh": "定向抓取分页", "label_en": "Targeted crawl page", "severity": "info", "retryable": False, "description": "单页拉取并按标签白名单过滤落库"},
    {"code": "TARGETED_OP_PIN_DONE", "category": "crawl", "label_zh": "定向抓取完成", "label_en": "Targeted crawl done", "severity": "info", "retryable": False, "description": "已抵达目标水位或顶部，定向全量完成"},
    {"code": "TARGETED_OP_PIN_PARTIAL", "category": "crawl", "label_zh": "定向抓取分段待续", "label_en": "Targeted crawl partial", "severity": "info", "retryable": True, "description": "达到单轮页预算上限，已落游标等待下次续爬"},
    {"code": "TARGETED_OP_PIN_SKIP_UNCHANGED", "category": "crawl", "label_zh": "水位未变跳过", "label_en": "Skipped unchanged", "severity": "info", "retryable": False, "description": "远端最新消息 ID 未前进，0 请求跳过"},
    {"code": "PIN_SYNCED", "category": "crawl", "label_zh": "标注已同步", "label_en": "Pins synced", "severity": "info", "retryable": False, "description": "已抓取并同步帖子 /pins 全量标注"},
    {"code": "LINKED_MSG_RESOLVED", "category": "crawl", "label_zh": "顺链消息已补抓", "label_en": "Linked message resolved", "severity": "info", "retryable": False, "description": "通过 ?around= 定位并留存被引用的消息"},
    {"code": "FULL_THREAD_DONE", "category": "crawl", "label_zh": "整帖全量完成", "label_en": "Full thread done", "severity": "info", "retryable": False, "description": "包含 other 楼层的整帖全量抓取完成"},
    {"code": "REBUILD_SOURCE_MISSING", "category": "crawl", "label_zh": "重建补档源缺失", "label_en": "Rebuild source missing", "severity": "warn", "retryable": False, "description": "重建帖补档链接失效，已保留主元数据"},
    {"code": "PASSWORD_HINT_DETECTED", "category": "crawl", "label_zh": "检测到密码提示", "label_en": "Password hint detected", "severity": "info", "retryable": False, "description": "正文或标注包含密码/解压码/提取码线索"},
    {"code": "EXTERNAL_LINK_ONLY", "category": "crawl", "label_zh": "外链/网盘线索", "label_en": "External link detected", "severity": "info", "retryable": False, "description": "包含外部网盘或代码仓链接线索"},
    {"code": "ATTACHMENT_EXPIRING", "category": "crawl", "label_zh": "附件链接将过期", "label_en": "Attachment expiring", "severity": "info", "retryable": False, "description": "记录含签名有效期的附件元数据"},
    # --- Network / Rate limit ---
    {"code": "RATE_LIMITED_429", "category": "network", "label_zh": "429 限流退避", "label_en": "Rate limited 429", "severity": "warn", "retryable": True, "description": "命中 Discord 429，按 Retry-After 动态退避"},
    {"code": "NETWORK_TIMEOUT", "category": "network", "label_zh": "网络超时", "label_en": "Network timeout", "severity": "error", "retryable": True, "description": "请求超时，未推进游标"},
    {"code": "INCOMPLETE_READ", "category": "network", "label_zh": "响应断流", "label_en": "Incomplete read", "severity": "error", "retryable": True, "description": "响应提前断开，待重试"},
    # --- Mirror sync / Registry ---
    {"code": "SYNC_LOCAL_HIT", "category": "sync", "label_zh": "命中本地镜像", "label_en": "Local mirror hit", "severity": "info", "retryable": False, "description": "本地或云端覆盖索引已满足，节省 Discord 请求"},
    {"code": "SYNC_INDEX_PUSHED", "category": "sync", "label_zh": "索引已推云端", "label_en": "Index pushed to cloud", "severity": "info", "retryable": False, "description": "轻索引/覆盖状态/事件摘要增量推送成功"},
    {"code": "SYNC_INDEX_PULLED", "category": "sync", "label_zh": "索引已拉本机", "label_en": "Index pulled from cloud", "severity": "info", "retryable": False, "description": "云端轻索引/任务增量拉取成功"},
    {"code": "SYNC_CONFLICT_MERGED", "category": "sync", "label_zh": "同步冲突已合并", "label_en": "Sync conflict merged", "severity": "info", "retryable": False, "description": "双向同步按时间戳与覆盖级别无损合并"},
    {"code": "SYNC_BUDGET_GUARD_HIT", "category": "sync", "label_zh": "D1 写入预算触发", "label_en": "D1 budget guard hit", "severity": "warn", "retryable": True, "description": "当日 D1 写入行数触及安全上限，延后推送"},
    {"code": "RECORD_TYPE_AUTO_ADDED", "category": "system", "label_zh": "白名单类型已自动新增", "label_en": "Record type auto-added", "severity": "info", "retryable": False, "description": "遇到白名单外事件码，已自动登记后再记录"},
)

_TYPE_CODE_RE = re.compile(r"[^A-Z0-9]+")
_DISCORD_MSG_LINK_RE = re.compile(
    r"https?://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(?:\d+|@me)/(\d{15,22})/(\d{15,22})",
    re.IGNORECASE,
)
_EXTERNAL_LINK_RE = re.compile(
    r"https?://(?:pan\.baidu\.com|pan\.quark\.cn|www\.123pan\.com|123pan\.com|drive\.google\.com|mega\.nz|lanzou[a-z]*\.com|github\.com|catbox\.moe|files\.catbox\.moe)",
    re.IGNORECASE,
)
_PASSWORD_HINT_RE = re.compile(
    r"(?:解压码|提取码|下载密码|密码|password)\s*[:：为是]?\s*[^\s，。,;；]{1,32}",
    re.IGNORECASE,
)


def make_stateless_worker_id(explicit: str = "") -> str:
    """Generate a device-agnostic, stateless worker identifier."""
    clean = str(explicit or "").strip()
    if clean:
        return clean
    return f"worker-{uuid.uuid4().hex[:8]}"


def normalize_type_code(raw: str) -> str:
    code = _TYPE_CODE_RE.sub("_", str(raw or "").strip().upper()).strip("_")
    return code or "UNCLASSIFIED_EVENT"


def default_record_type_entries(now_iso: str | None = None) -> list[RecordTypeEntry]:
    ts = now_iso or utc_now_iso()
    return [RecordTypeEntry(**item, auto_registered=False, created_at=ts) for item in DEFAULT_RECORD_TYPES]


def make_auto_record_type(
    raw_code: str,
    *,
    category: str = "system",
    label_zh: str = "",
    label_en: str = "",
    severity: str = "info",
    retryable: bool = False,
    description: str = "",
    now_iso: str | None = None,
) -> RecordTypeEntry:
    code = normalize_type_code(raw_code)
    ts = now_iso or utc_now_iso()
    valid_cat = category if category in ("access", "protection", "crawl", "sync", "network", "system") else "system"
    valid_sev = severity if severity in ("info", "warn", "error", "critical") else "info"
    return RecordTypeEntry(
        code=code,
        category=valid_cat,  # type: ignore[arg-type]
        label_zh=label_zh.strip() or code,
        label_en=label_en.strip() or code.lower().replace("_", " "),
        severity=valid_sev,  # type: ignore[arg-type]
        retryable=bool(retryable),
        description=description.strip() or f"Auto-registered record type for {code}",
        auto_registered=True,
        created_at=ts,
    )


def compare_snowflakes(a: str | None, b: str | None) -> int:
    """Compare Discord Snowflake IDs numerically (-1, 0, 1)."""
    sa = str(a or "").strip()
    sb = str(b or "").strip()
    if sa == sb:
        return 0
    if not sa:
        return -1
    if not sb:
        return 1
    try:
        ia, ib = int(sa), int(sb)
        return -1 if ia < ib else (1 if ia > ib else 0)
    except ValueError:
        return -1 if sa < sb else 1


def classify_message_tag(
    msg: dict[str, Any],
    *,
    op_author_id: str,
    pinned_ids: set[str] | None = None,
    linked_ids: set[str] | None = None,
    extra_op_ids: set[str] | None = None,
) -> str:
    """Assign canonical author_tag matching legacy odysseia-crawler priority."""
    mid = str(msg.get("id") or msg.get("message_id") or "")
    author = msg.get("author") or {}
    aid = str(msg.get("author_id") or author.get("id") or "")
    is_bot = bool(msg.get("author_is_bot") or author.get("bot"))
    is_pin = bool(msg.get("pinned") or msg.get("is_pinned") or (pinned_ids and mid in pinned_ids))

    if is_pin:
        return "pin"
    if op_author_id and aid == op_author_id:
        return "op"
    if extra_op_ids and aid in extra_op_ids:
        return "op"
    if is_bot:
        return "bot"
    if linked_ids and mid in linked_ids:
        return "linked"
    return "other"


def extract_discord_message_refs(
    text: str,
    *,
    target_thread_id: str = "",
) -> list[tuple[str, str]]:
    """Extract (channel_id, message_id) tuples referenced in Discord jump links."""
    out: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for m in _DISCORD_MSG_LINK_RE.finditer(str(text or "")):
        cid, mid = m.group(1), m.group(2)
        if target_thread_id and cid != target_thread_id:
            continue
        pair = (cid, mid)
        if pair not in seen:
            seen.add(pair)
            out.append(pair)
    return out


def detect_protection_signals(
    content: str,
    *,
    embeds: list[dict[str, Any]] | None = None,
    components: list[dict[str, Any]] | None = None,
    author_is_bot: bool = False,
) -> list[str]:
    """Detect structured protection/quota/password/external-link event codes from message payload."""
    parts = [str(content or "")]
    for emb in embeds or []:
        if not isinstance(emb, dict):
            continue
        if emb.get("title"):
            parts.append(str(emb["title"]))
        if emb.get("description"):
            parts.append(str(emb["description"]))
        for fld in emb.get("fields") or []:
            if isinstance(fld, dict):
                parts.append(str(fld.get("name") or ""))
                parts.append(str(fld.get("value") or ""))
    joined = "\n".join(parts)
    lower = joined.lower()
    codes: list[str] = []

    def _add(code: str) -> None:
        if code not in codes:
            codes.append(code)

    if any(k in joined for k in ("已达上限", "每日上限", "今日资源获取已达", "下载额度已用完")):
        _add("BOT_PROTECT_QUOTA_HIT")
    if any(k in joined for k in ("回复后再调用", "回复后下载", "需回复", "请先回复", "回复解锁")):
        _add("BOT_PROTECT_REPLY_REQUIRED")
    if ("同意" in joined) and any(k in joined for k in ("协议", "条款", "规则", "免责")):
        _add("BOT_PROTECT_CONSENT_REQUIRED")
    has_select_or_btn = bool(components)
    if (
        "odysseia-protect" in lower
        or "下载机器人" in joined
        or "下载bot" in lower
        or "/下载" in joined
        or (author_is_bot and has_select_or_btn)
    ):
        _add("BOT_PROTECT_GATE")
    if (
        ("验证" in joined and any(k in joined for k in ("身份组", "人机", "通过", "解锁")))
        or "captcha" in lower
    ):
        _add("CAPTCHA_OR_VERIFICATION_GATE")
    if _PASSWORD_HINT_RE.search(joined):
        _add("PASSWORD_HINT_DETECTED")
    if _EXTERNAL_LINK_RE.search(joined):
        _add("EXTERNAL_LINK_ONLY")
    return codes


def coverage_rank(level: str) -> int:
    """Numeric monotonicity rank for coverage level merging."""
    order = {
        "none": 0,
        "meta": 1,
        "op_pin_partial": 2,
        "op_pin_full": 3,
        "full": 4,
    }
    return order.get(str(level or "none"), 0)


def merge_crawl_index(
    local: dict[str, Any] | None,
    incoming: dict[str, Any],
) -> dict[str, Any]:
    """Losslessly merge two thread_crawl_index rows without regressing coverage or access state."""
    if not local:
        return dict(incoming)
    best_cov = (
        incoming["coverage_level"]
        if coverage_rank(incoming.get("coverage_level", "none")) >= coverage_rank(local.get("coverage_level", "none"))
        else local.get("coverage_level", "none")
    )
    best_seen = (
        incoming.get("last_seen_msg_id", "")
        if compare_snowflakes(incoming.get("last_seen_msg_id"), local.get("last_seen_msg_id")) >= 0
        else local.get("last_seen_msg_id", "")
    )
    best_remote = (
        incoming.get("last_message_id_remote", "")
        if compare_snowflakes(incoming.get("last_message_id_remote"), local.get("last_message_id_remote")) >= 0
        else local.get("last_message_id_remote", "")
    )
    local_acc = str(local.get("access_state") or "ok")
    inc_acc = str(incoming.get("access_state") or "ok")
    acc_prio = {"ok": 0, "quota_paused": 1, "deleted_404": 2, "forbidden_403": 3}
    best_acc = inc_acc if acc_prio.get(inc_acc, 0) >= acc_prio.get(local_acc, 0) else local_acc
    flags = sorted(
        {
            *(str(x) for x in (local.get("protection_flags") or []) if x),
            *(str(x) for x in (incoming.get("protection_flags") or []) if x),
        }
    )
    return {
        "thread_id": str(incoming.get("thread_id") or local.get("thread_id") or ""),
        "guild_id": str(incoming.get("guild_id") or local.get("guild_id") or ""),
        "channel_id": str(incoming.get("channel_id") or local.get("channel_id") or ""),
        "coverage_level": best_cov,
        "last_seen_msg_id": str(best_seen or ""),
        "last_message_id_remote": str(best_remote or ""),
        "op_count": max(int(local.get("op_count") or 0), int(incoming.get("op_count") or 0)),
        "pin_count": max(int(local.get("pin_count") or 0), int(incoming.get("pin_count") or 0)),
        "bot_count": max(int(local.get("bot_count") or 0), int(incoming.get("bot_count") or 0)),
        "linked_count": max(int(local.get("linked_count") or 0), int(incoming.get("linked_count") or 0)),
        "other_skipped": max(int(local.get("other_skipped") or 0), int(incoming.get("other_skipped") or 0)),
        "access_state": best_acc,
        "protection_flags": flags,
        "last_event_code": str(incoming.get("last_event_code") or local.get("last_event_code") or ""),
        "source_node": str(incoming.get("source_node") or local.get("source_node") or ""),
        "updated_at": max(str(local.get("updated_at") or ""), str(incoming.get("updated_at") or "")) or utc_now_iso(),
    }
