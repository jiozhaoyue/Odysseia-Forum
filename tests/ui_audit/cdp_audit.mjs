import { spawn } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../..");
const OUT_DIR = path.join(__dirname, "screenshots");
fs.mkdirSync(OUT_DIR, { recursive: true });

const API_URL = process.env.AUDIT_URL || "http://127.0.0.1:18765";
const AUTH_TOKEN = process.env.AUDIT_TOKEN || "audit-token";
const MEMBER_TOKEN = process.env.AUDIT_MEMBER_TOKEN || "";
const CDP_PORT = Number(process.env.AUDIT_CDP_PORT || 19222);

const VIEWPORTS = [
  { name: "desktop-1440", width: 1440, height: 900 },
  { name: "laptop-1024", width: 1024, height: 768 },
  { name: "tablet-768", width: 768, height: 1024 },
  { name: "mobile-390", width: 390, height: 844 },
];

function sleep(ms) {
  return new Promise((r) => setTimeout(r, ms));
}

async function waitForHttp(url, timeoutMs = 15000) {
  const start = Date.now();
  while (Date.now() - start < timeoutMs) {
    try {
      const res = await fetch(url);
      if (res.ok) return true;
    } catch {}
    await sleep(200);
  }
  throw new Error(`Timed out waiting for ${url}`);
}

class CdpClient {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.id = 0;
    this.pending = new Map();
    this.events = [];
    this.listeners = new Map();
  }
  async open() {
    await new Promise((resolve, reject) => {
      this.ws.addEventListener("open", resolve, { once: true });
      this.ws.addEventListener("error", reject, { once: true });
    });
    this.ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(String(ev.data));
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(JSON.stringify(msg.error)));
        else resolve(msg.result);
      } else if (msg.method) {
        const cbs = this.listeners.get(msg.method) || [];
        for (const cb of cbs) cb(msg.params);
      }
    });
  }
  on(method, cb) {
    if (!this.listeners.has(method)) this.listeners.set(method, []);
    this.listeners.get(method).push(cb);
  }
  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async eval(expression) {
    const res = await this.send("Runtime.evaluate", {
      expression,
      returnByValue: true,
      awaitPromise: true,
    });
    if (res.exceptionDetails) {
      throw new Error(`JS error: ${JSON.stringify(res.exceptionDetails)}`);
    }
    return res.result?.value;
  }
  async screenshot(filename) {
    const { data } = await this.send("Page.captureScreenshot", { format: "png" });
    fs.writeFileSync(path.join(OUT_DIR, filename), Buffer.from(data, "base64"));
  }
  close() {
    this.ws.close();
  }
}

async function runAudit() {
  const userDataDir = fs.mkdtempSync("/tmp/ody-cdp-");
  const chrome = spawn(
    "chromium",
    [
      "--headless=new",
      "--no-sandbox",
      "--disable-gpu",
      "--disable-dev-shm-usage",
      "--no-proxy-server",
      "--disable-extensions",
      "--disable-background-networking",
      `--remote-debugging-port=${CDP_PORT}`,
      `--user-data-dir=${userDataDir}`,
      "about:blank",
    ],
    { stdio: ["ignore", "ignore", "pipe"] }
  );
  chrome.stderr.on("data", (d) => {
    const s = String(d);
    if (s.includes("DevTools listening") || s.includes("ERROR")) process.stderr.write(`[chromium] ${s}`);
  });

  const report = {
    url: API_URL,
    timestamp: new Date().toISOString(),
    consoleErrors: [],
    httpErrors: [],
    externalRequests: [],
    checks: [],
  };

  try {
    console.error("Waiting for CDP on port", CDP_PORT);
    await waitForHttp(`http://127.0.0.1:${CDP_PORT}/json/list`, 15000);
    console.error("CDP ready, connecting WebSocket...");
    const listRes = await fetch(`http://127.0.0.1:${CDP_PORT}/json/list`);
    const pages = await listRes.json();
    const target = pages.find((p) => p.type === "page") || pages[0];
    const cdp = new CdpClient(target.webSocketDebuggerUrl);
    await cdp.open();
    console.error("WebSocket connected.");

    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Network.enable");
    await cdp.send("Network.setExtraHTTPHeaders", {
      headers: { Authorization: `Bearer ${AUTH_TOKEN}` },
    });

    cdp.on("Runtime.consoleAPICalled", (p) => {
      if (p.type === "error") {
        report.consoleErrors.push(p.args.map((a) => a.value || a.description || "").join(" "));
      }
    });
    cdp.on("Runtime.exceptionThrown", (p) => {
      report.consoleErrors.push(p.exceptionDetails?.text || "uncaught exception");
    });
    cdp.on("Network.requestWillBeSent", (p) => {
      const u = p.request?.url || "";
      if (
        u.startsWith("http") &&
        !u.startsWith(API_URL) &&
        !u.startsWith("http://127.0.0.1") &&
        !u.startsWith("data:")
      ) {
        report.externalRequests.push(u);
      }
    });
    cdp.on("Network.responseReceived", (p) => {
      const st = p.response?.status || 0;
      const u = p.response?.url || "";
      if (st >= 400 && u.includes("/v1/")) {
        report.httpErrors.push({ status: st, url: u });
      }
    });

    async function auditState(viewport, stateName) {
      await sleep(350);
      const metrics = await cdp.eval(`(() => {
        const vw = window.innerWidth;
        const overflowX = document.documentElement.scrollWidth > vw + 1;
        const header = document.querySelector('header');
        const headerButtons = header ? Array.from(header.querySelectorAll('button, select, input')).filter(el => {
          const r = el.getBoundingClientRect();
          return r.width > 0 && r.height > 0;
        }).map(el => ({ text: (el.innerText || el.placeholder || el.tagName).slice(0, 20), rect: el.getBoundingClientRect().toJSON() })) : [];
        const clipped = headerButtons.filter(b => b.rect.right > vw + 2);
        const overlaps = [];
        for (let i = 0; i < headerButtons.length; i++) {
          for (let j = i + 1; j < headerButtons.length; j++) {
            const a = headerButtons[i].rect, b = headerButtons[j].rect;
            const ix = Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left));
            const iy = Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
            if (ix > 4 && iy > 4) {
              // ignore input+icon overlay inside relative wrapper
              if (a.width > 120 && b.width < 30 || b.width > 120 && a.width < 30) continue;
              overlaps.push([headerButtons[i].text, headerButtons[j].text, ix, iy]);
            }
          }
        }
        const cards = document.querySelectorAll('.card-wrapper').length;
        const textLen = (document.body.innerText || '').trim().length;
        return {
          vw,
          scrollWidth: document.documentElement.scrollWidth,
          overflowX,
          clippedCount: clipped.length,
          clipped,
          overlapCount: overlaps.length,
          overlaps,
          cards,
          textLen,
        };
      })()`);
      const file = `${viewport.name}__${stateName}.png`;
      await cdp.screenshot(file);
      report.checks.push({ viewport: viewport.name, state: stateName, screenshot: file, ...metrics });
    }

    async function clickByText(selector, text) {
      return cdp.eval(`(() => {
        const els = Array.from(document.querySelectorAll(${JSON.stringify(selector)}));
        const hit = els.find(e => (e.innerText || '').includes(${JSON.stringify(text)}));
        if (!hit) return false;
        hit.click();
        return true;
      })()`);
    }

    for (const vp of VIEWPORTS) {
      await cdp.send("Emulation.setDeviceMetricsOverride", {
        width: vp.width,
        height: vp.height,
        deviceScaleFactor: 1,
        mobile: vp.width < 640,
      });
      await cdp.send("Page.navigate", { url: API_URL });
      await sleep(1200);
      await auditState(vp, "search");

      if (vp.name === "desktop-1440") {
        // Detail overlay (double click handles touch-like headless hover media query)
        await cdp.eval(`(() => { const c = document.querySelector('.card-wrapper'); if (c) { c.click(); c.click(); } })()`);
        await sleep(350);
        await auditState(vp, "detail");
        await cdp.eval(`document.querySelector('.detail-overlay')?.click()`);
        await sleep(250);

        // Collapsed banner
        await cdp.eval(`document.querySelector('.banner-collapse-btn')?.click()`);
        await sleep(200);
        await auditState(vp, "banner-collapsed");

        // Advanced filter modal
        await clickByText("button", "高级筛选");
        await auditState(vp, "advanced-filter");
        await clickByText("button", "取消");

        // Follows view
        await clickByText("aside button", "关注列表");
        await sleep(400);
        await auditState(vp, "follows");

        // Collections view
        await clickByText("aside button", "我的收藏");
        await sleep(400);
        await auditState(vp, "collections");

        // Booklists view
        await clickByText("aside button", "书单管理");
        await sleep(400);
        await auditState(vp, "booklists");

        // Preferences modal
        await clickByText("aside button", "偏好设置");
        await sleep(350);
        await auditState(vp, "preferences");
        await cdp.eval(`document.querySelector('button[aria-label="关闭"]')?.click()`);
        await sleep(250);

        // Data transfer modal
        await clickByText("aside button", "数据导入/导出");
        await sleep(350);
        await auditState(vp, "data-transfer");
        await cdp.eval(`document.querySelector('button[aria-label="关闭"]')?.click()`);
        await sleep(250);

        // Sync & system config modal
        await clickByText("aside button", "同步与系统");
        await sleep(400);
        await auditState(vp, "sync-config");
        await cdp.eval(`document.querySelector('button[aria-label="关闭"]')?.click()`);
      }

      if (vp.name === "mobile-390") {
        await cdp.eval(`document.querySelector('button[aria-label="打开菜单"]')?.click()`);
        await sleep(350);
        await auditState(vp, "mobile-drawer");
      }
    }

    // Dual-role RBAC UI audit: regular member MUST NOT see admin-only controls
    if (MEMBER_TOKEN) {
      await cdp.send("Emulation.setDeviceMetricsOverride", {
        width: 1440,
        height: 900,
        deviceScaleFactor: 1,
        mobile: false,
      });
      await cdp.send("Network.setExtraHTTPHeaders", {
        headers: { Authorization: `Bearer ${MEMBER_TOKEN}` },
      });
      await cdp.send("Page.navigate", { url: API_URL });
      await sleep(1200);
      await auditState({ name: "desktop-1440", width: 1440, height: 900 }, "member-search");
      const hasSyncBtn = await cdp.eval(`Array.from(document.querySelectorAll('aside button')).some(b => (b.innerText || '').includes('同步与系统'))`);
      report.checks.push({
        viewport: "desktop-1440",
        state: "member-rbac-hidden",
        overflowX: false,
        clippedCount: 0,
        overlapCount: hasSyncBtn ? 1 : 0,
        overlaps: hasSyncBtn ? [["同步与系统", "visible_to_member", 1, 1]] : [],
        cards: 0,
        textLen: 0,
      });
    }

    cdp.close();
  } finally {
    const exited = new Promise((resolve) => chrome.once("exit", resolve));
    chrome.kill("SIGTERM");
    await Promise.race([exited, sleep(3000)]);
    try {
      fs.rmSync(userDataDir, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
    } catch {}
  }

  fs.writeFileSync(path.join(__dirname, "report.json"), JSON.stringify(report, null, 2));
  const failures = report.checks.filter(
    (c) =>
      c.overflowX ||
      c.clippedCount > 0 ||
      c.overlapCount > 0 ||
      (c.state === "search" && c.cards === 0)
  );
  const extForbidden = report.externalRequests.filter(
    (u) => /fonts\.googleapis|placehold\.co|cdn\.discordapp\.com\/embed/.test(u)
  );
  console.log(
    JSON.stringify(
      {
        totalChecks: report.checks.length,
        failures: failures.length,
        httpErrors: report.httpErrors.length,
        consoleErrors: report.consoleErrors.length,
        externalForbidden: extForbidden.length,
      },
      null,
      2
    )
  );
  if (failures.length || report.httpErrors.length || report.consoleErrors.length || extForbidden.length) {
    console.error("FAILURES:", JSON.stringify({ failures, httpErrors: report.httpErrors, consoleErrors: report.consoleErrors, extForbidden }, null, 2));
    process.exitCode = 1;
  }
}

runAudit().catch((err) => {
  console.error(err);
  process.exit(1);
});
