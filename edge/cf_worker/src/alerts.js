/**
 * Zero-dependency alerting & dead-man's-switch heartbeat helper for Cloudflare Worker.
 * Supports Discord Webhook, Telegram Bot API, Feishu/Lark Bot, and generic JSON webhooks.
 */

async function fetchWithTimeout(fetchImpl, url, opts, timeoutMs = 8000) {
  if (typeof AbortController === "undefined" || !timeoutMs) {
    return fetchImpl(url, opts);
  }
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    return await fetchImpl(url, { ...opts, signal: ctrl.signal });
  } finally {
    clearTimeout(timer);
  }
}

export function formatAlertPayload(webhookUrl, { title, message, severity = "error", meta = {} }, env = {}) {
  const url = String(webhookUrl || "").trim();
  const lower = url.toLowerCase();
  const prefix = severity === "ok" ? "✅" : severity === "warn" ? "⚠️" : "🚨";
  const text = `${prefix} ${title}\n${message}`;

  if (lower.includes("discord.com/api/webhooks/") || lower.includes("discordapp.com/api/webhooks/")) {
    return {
      url,
      body: {
        content: text.slice(0, 1900),
        allowed_mentions: { parse: [] },
      },
    };
  }

  if (lower.includes("api.telegram.org/bot")) {
    const parsed = new URL(url);
    const chatId = parsed.searchParams.get("chat_id") || String(env.ALERT_TELEGRAM_CHAT_ID || "").trim();
    parsed.searchParams.delete("chat_id");
    return {
      url: parsed.toString(),
      body: { chat_id: chatId, text: text.slice(0, 3900) },
    };
  }

  if (lower.includes("open.feishu.cn/open-apis/bot/") || lower.includes("open.larksuite.com/open-apis/bot/")) {
    return {
      url,
      body: { msg_type: "text", content: { text: text.slice(0, 3900) } },
    };
  }

  return {
    url,
    body: {
      event: "odysseia_sync_alert",
      severity,
      title,
      message,
      meta,
      timestamp: new Date().toISOString(),
    },
  };
}

export function classifySyncOutcome(result, settings = {}, prevState = {}, nowMs = Date.now()) {
  const errors = Array.isArray(result?.errors) ? result.errors : [];
  const criticalStatuses = new Set([401, 403, 1015]);
  const hasCritical = errors.some((e) => criticalStatuses.has(Number(e?.status || 0)));
  const hasNon429Error = errors.some((e) => Number(e?.status || 0) !== 429);
  const only429 = Boolean(result?.rate_limited) && !hasNon429Error;
  const alertOn429 = Boolean(settings.alert_on_429);

  const prevFails = Math.max(0, Number(prevState.consecutive_failures || 0));
  const prevSuccessAt = prevState.last_success_at || null;
  const staleHours = Math.max(1, Number(settings.stale_alert_hours || 14));
  const lastSuccessMs = prevSuccessAt ? Date.parse(prevSuccessAt) : 0;

  let isFailing = false;
  let alertKey = "";
  let severity = "ok";
  let title = "";
  let message = "";

  if (hasCritical) {
    isFailing = true;
    severity = "error";
    const codes = [...new Set(errors.map((e) => e?.status).filter(Boolean))].join(",");
    alertKey = `critical:${codes}`;
    title = `Odysseia 同步鉴权/出口异常 (${codes})`;
    message = `本轮检测到关键状态码 ${codes}：请检查 DISCORD_TOKEN 是否有效、权限是否变更或出口 IP 是否受限。`;
  } else if (hasNon429Error) {
    isFailing = true;
    severity = "error";
    alertKey = `error:${errors.map((e) => `${e?.scope || "sync"}:${e?.status || e?.error || "err"}`).slice(0, 3).join(",")}`;
    title = "Odysseia 同步出现异常";
    message = `异常数 ${errors.length}：${errors.slice(0, 3).map((e) => `${e?.scope || "sync"}=${e?.status || e?.error || "err"}`).join("，")}`;
  } else if (only429 && alertOn429) {
    isFailing = true;
    severity = "warn";
    alertKey = "rate_limited";
    title = "Odysseia 同步触发限流退避 (429)";
    message = `已自动退避 ${result?.retry_after_s || 0}s，下次执行窗口约 ${result?.next_run_in_minutes || 0} 分钟后。`;
  }

  const nextConsecutive = isFailing ? prevFails + 1 : 0;
  const nextSuccessAt = !isFailing && !result?.skipped ? new Date(nowMs).toISOString() : prevSuccessAt;

  // Check stale condition even when skipped/no hard error
  const isStale = Boolean(
    lastSuccessMs > 0 && !isFailing && (nowMs - lastSuccessMs) > staleHours * 3600 * 1000,
  );
  if (!isFailing && isStale) {
    isFailing = true;
    severity = "warn";
    alertKey = "stale";
    const ageH = ((nowMs - lastSuccessMs) / 3600000).toFixed(1);
    title = `Odysseia 同步已超时 ${ageH} 小时未成功`;
    message = `上次成功同步时间：${prevSuccessAt}，阈值 ${staleHours} 小时。`;
  }

  const cooldownMs = Math.max(1, Number(settings.alert_cooldown_minutes || 60)) * 60 * 1000;
  const lastAlertMs = prevState.last_alert_at ? Date.parse(prevState.last_alert_at) : 0;
  const keyChanged = alertKey && alertKey !== prevState.last_alert_key;
  const cooldownExpired = !lastAlertMs || (nowMs - lastAlertMs) >= cooldownMs;

  let shouldAlert = false;
  if (settings.alert_enabled !== false) {
    if (isFailing && (keyChanged || cooldownExpired)) {
      shouldAlert = true;
    } else if (!isFailing && prevState.is_failing && !result?.skipped) {
      shouldAlert = true;
      severity = "ok";
      alertKey = "recovered";
      title = "Odysseia 同步已恢复正常";
      message = `活跃 ${result?.active_synced ?? 0} 条，归档 ${result?.archived_synced ?? 0} 条，异常已清零。`;
    }
  }

  const nextState = {
    consecutive_failures: nextConsecutive,
    last_success_at: nextSuccessAt,
    is_failing: isFailing,
    last_alert_at: shouldAlert ? new Date(nowMs).toISOString() : (prevState.last_alert_at || null),
    last_alert_key: isFailing ? alertKey : (shouldAlert ? "recovered" : ""),
    last_error_summary: isFailing ? title : "",
  };

  return { shouldAlert, severity, title, message, alertKey, isFailing, nextState };
}

export async function sendAlertWebhook(env, payload, { fetchImpl = fetch, timeoutMs = 8000 } = {}) {
  const webhookUrl = String(env.ALERT_WEBHOOK_URL || "").trim();
  if (!webhookUrl) return { sent: false, reason: "ALERT_WEBHOOK_URL not configured" };
  try {
    const formatted = formatAlertPayload(webhookUrl, payload, env);
    const resp = await fetchWithTimeout(
      fetchImpl,
      formatted.url,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(formatted.body),
      },
      timeoutMs,
    );
    return { sent: resp.ok, status: resp.status };
  } catch (err) {
    return { sent: false, error: String(err?.message || err) };
  }
}

export async function pingHeartbeat(env, { ok = true, fetchImpl = fetch, timeoutMs = 8000 } = {}) {
  const raw = String(env.HEARTBEAT_URL || "").trim().replace(/\/+$/, "");
  if (!raw) return { sent: false, reason: "HEARTBEAT_URL not configured" };
  const target = !ok && raw.includes("hc-ping.com") ? `${raw}/fail` : raw;
  try {
    const resp = await fetchWithTimeout(fetchImpl, target, { method: "GET" }, timeoutMs);
    return { sent: resp.ok, status: resp.status };
  } catch (err) {
    return { sent: false, error: String(err?.message || err) };
  }
}
