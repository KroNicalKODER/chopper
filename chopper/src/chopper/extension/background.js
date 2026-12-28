// Chopper's Chrome extension: runs Chopper's commands in the tabs Chopper opened, and in no other tab.
const HOST = 'com.chopper.bridge';
const GROUP = 'Chopper';
// Commands that reach past the tab (other sites' cookies, other tabs): refused even if Chopper asked.
const REFUSED = /^(Storage\.(get|set|clear)Cookies|Network\.(getAllCookies|getCookies|setCookies?|deleteCookies|clearBrowserCookies|clearBrowserCache)|Target\.(createTarget|attachToTarget|exposeDevToolsProtocol|setRemoteLocations))$/;

let port = null;
let lastError = '';
const tabs = new Map();  // tab id -> {key, teach, shown}

const save = () => chrome.storage.session.set({tabs: [...tabs]});
const post = msg => { try { port?.postMessage(msg); } catch (e) { /* Chopper went away */ } };

function connect() {
  if (port) return;
  port = chrome.runtime.connectNative(HOST);
  port.onMessage.addListener(async m => {
    try { post({id: m.id, result: await commands[m.cmd](m)}); }
    catch (e) { post({id: m.id, error: String(e?.message || e)}); }
  });
  port.onDisconnect.addListener(async () => {
    lastError = chrome.runtime.lastError?.message || '';
    port = null;
    for (const id of [...tabs.keys()]) await release(id);
    show();
  });
  const browser = navigator.userAgent.match(/Chrome\/[\d.]+/)?.[0] || 'Chrome';
  post({event: 'hello', version: chrome.runtime.getManifest().version, browser, userAgent: navigator.userAgent});
  lastError = '';
  show();
}

function show() {
  chrome.action.setBadgeBackgroundColor({color: port ? '#ff7a1a' : '#7d90a9'});
  chrome.action.setBadgeText({text: tabs.size ? String(tabs.size) : port ? '' : 'off'});
}

async function group(tabId, windowId) {
  const [known] = await chrome.tabGroups.query({title: GROUP, windowId});
  const groupId = await chrome.tabs.group({tabIds: tabId, ...(known ? {groupId: known.id} : {createProperties: {windowId}})});
  if (!known) await chrome.tabGroups.update(groupId, {title: GROUP, color: 'orange'});
}

async function release(tabId) {  // the tab stays; Chopper has no more hold on it
  tabs.delete(tabId);
  save(); show();
  page(tabId, () => document.getElementById('chopper-mark')?.remove());
  await chrome.debugger.detach({tabId}).catch(() => {});
}

// A link Chopper clicks can open a new tab. Chopper holds one tab, so the address opens there instead and the new tab
// goes; the user gets back the tab they were on. A new tab the user opens themself is left alone.
const FOLLOW_MS = 10000;  // a slow page's script may open its tab only some time after the click
function acting(tabId) {  // never waited for: a press held back here would reach the page after its own release
  const t = tabs.get(tabId);
  t.acted = Date.now();
  chrome.tabs.get(tabId).then(({windowId}) => chrome.tabs.query({active: true, windowId})).then(([f]) => { t.front = f?.id; }, () => {});
}
let opening = null;  // which page opens a tab comes from the debugger, just before the tab: openerTabId names the tab in front
chrome.debugger.onEvent.addListener(({tabId}, method) => {
  const t = tabs.get(tabId);
  if (method !== 'Page.windowOpen' || !t || t.teach || !t.acted || Date.now() - t.acted > FOLLOW_MS) return;
  t.acted = 0;  // one click, one tab
  opening = {id: tabId, at: Date.now()};
});
chrome.tabs.onCreated.addListener(async tab => {
  const id = opening && Date.now() - opening.at < 1000 ? opening.id : null, t = tabs.get(id);
  opening = null;
  if (!t) return;
  try {
    let url = '';
    for (let i = 0; i < 40 && !/^https?:/.test(url); i++) {  // a script may open an empty tab first and fill in the address later
      const now = await chrome.tabs.get(tab.id);
      url = now.pendingUrl || now.url || '';
      if (!/^https?:/.test(url)) await new Promise(r => setTimeout(r, 50));
    }
    if (!/^https?:/.test(url) || !tabs.has(id)) return;
    await chrome.tabs.remove(tab.id);
    if (t.front && t.front !== id) await chrome.tabs.update(t.front, {active: true}).catch(() => {});
    await chrome.tabs.update(id, {url});
  } catch (e) { /* the user closed one of the two meanwhile */ }
});

const commands = {
  async open({key, teach}) {
    const wins = await chrome.windows.getAll({windowTypes: ['normal']});
    const win = wins.find(w => w.focused && w.state !== 'minimized' && !w.incognito)
      || wins.find(w => w.state !== 'minimized' && !w.incognito);
    // opened in the background: the user keeps the tab they are on
    let tab;
    if (win) tab = await chrome.tabs.create({url: 'about:blank', active: false, windowId: win.id});
    else {
      // The user has Chrome minimized: tabs.create would bring it up over their work, so a window of its own, put away.
      // It must have been shown once: a tab moved straight into a minimized window never draws and clicks time out.
      tab = (await chrome.windows.create({url: 'about:blank', focused: false})).tabs[0];
      for (let i = 0; i < 6; i++) {  // Chrome can finish showing a new window after it was minimized, which undoes it
        if ((await chrome.windows.get(tab.windowId)).state !== 'minimized') await chrome.windows.update(tab.windowId, {state: 'minimized'});
        await new Promise(r => setTimeout(r, 50));
      }
    }
    await group(tab.id, tab.windowId);
    tabs.set(tab.id, {key, teach, shown: false});
    save(); show();
    await chrome.debugger.attach({tabId: tab.id}, '1.3');
    const {targetInfo} = await chrome.debugger.sendCommand({tabId: tab.id}, 'Target.getTargetInfo');
    return {tabId: tab.id, targetInfo};
  },
  async cdp({tabId, sessionId, method, params}) {
    if (!tabs.has(tabId)) throw new Error('not a Chopper tab');
    if (REFUSED.test(method)) throw new Error(method + ' is not allowed');
    if (params?.type === 'mousePressed' || params?.type === 'keyDown' || params?.type === 'rawKeyDown') acting(tabId);
    if (method === 'Input.dispatchMouseEvent' && params.type === 'mousePressed') page(tabId, ring, params.x, params.y);
    if (method === 'Input.insertText') page(tabId, ringField);
    return chrome.debugger.sendCommand({tabId, ...(sessionId ? {sessionId} : {})}, method, params || {});
  },
  async window({tabId, state}) {  // "normal": bring the tab up for the user; "minimized": back to the tab they were on
    const t = tabs.get(tabId);
    if (!t) throw new Error('not a Chopper tab');
    const tab = await chrome.tabs.get(tabId);
    if (state === 'normal' && !t.shown) {
      t.back = (await chrome.tabs.query({active: true, windowId: tab.windowId}))[0]?.id;
      t.min = (await chrome.windows.get(tab.windowId)).state === 'minimized';
      t.shown = true;
      await chrome.tabs.update(tabId, {active: true});
      await chrome.windows.update(tab.windowId, {focused: true});
    } else if (state === 'minimized' && t.shown) {
      t.shown = false;
      if (tab.active && t.back && t.back !== tabId) await chrome.tabs.update(t.back, {active: true}).catch(() => {});
      if (t.min) await chrome.windows.update(tab.windowId, {state: 'minimized'});
    }
    save();
    return t.shown ? 'normal' : 'minimized';
  },
  async close({tabId}) {
    if (!tabs.has(tabId)) return;
    tabs.delete(tabId);
    save(); show();
    await chrome.tabs.remove(tabId);
    post({event: 'gone', tabId, reason: 'closed'});
  },
  release: ({tabId}) => release(tabId),
};

chrome.debugger.onEvent.addListener((source, method, params) => {
  if (tabs.has(source.tabId)) post({event: 'cdp', tabId: source.tabId, sessionId: source.sessionId, method, params});
});
chrome.debugger.onDetach.addListener((source, reason) => {  // the user closed the tab or pressed Cancel on Chrome's bar
  if (!tabs.delete(source.tabId)) return;
  save(); show();
  page(source.tabId, () => document.getElementById('chopper-mark')?.remove());
  post({event: 'gone', tabId: source.tabId, reason});
});
chrome.tabs.onUpdated.addListener((tabId, change) => {
  if (change.status === 'complete' && tabs.has(tabId)) page(tabId, mark,
    tabs.get(tabId).teach ? 'Chopper is watching to learn this task' : 'Chopper is working here');
});

// -- what the user sees in the page: never clickable, hidden from screen readers and from Chopper's own reading ------

function page(tabId, func, ...args) {
  chrome.scripting.executeScript({target: {tabId}, func, args}).catch(() => {});  // blank and Chrome's own pages refuse
}
function mark(text) {
  if (document.getElementById('chopper-mark')) return;
  const host = document.createElement('div');
  host.id = 'chopper-mark';
  host.setAttribute('aria-hidden', 'true');
  host.style.cssText = 'all:initial;position:fixed;inset:0;pointer-events:none;z-index:2147483647';
  host.attachShadow({mode: 'open'}).innerHTML = `<style>
    .b{position:absolute;right:14px;bottom:14px;display:flex;gap:7px;align-items:center;padding:6px 11px;border-radius:14px;
      background:#0f1a2a;color:#e6edf5;font:500 12px system-ui;box-shadow:0 2px 10px #0006;opacity:.92}
    .b i{width:8px;height:8px;border-radius:50%;background:#ff7a1a;animation:p 1.4s infinite}
    .r{position:absolute;border:3px solid #ff7a1a;animation:r .7s ease-out forwards;box-sizing:border-box}
    @keyframes p{50%{opacity:.35}}@keyframes r{from{opacity:1}to{opacity:0;transform:scale(1.15)}}
    @media (prefers-reduced-motion:reduce){.b i{animation:none}.r{animation-timing-function:steps(1,end)}}
  </style><div class="b"><i></i><span></span></div>`;
  host.shadowRoot.querySelector('span').textContent = text;
  document.documentElement.append(host);
}
function ring(x, y) {
  const root = document.getElementById('chopper-mark')?.shadowRoot;
  if (!root) return;
  const el = document.createElement('div');
  el.className = 'r';
  el.style.cssText = `left:${x - 18}px;top:${y - 18}px;width:36px;height:36px;border-radius:50%`;
  root.append(el);
  setTimeout(() => el.remove(), 800);
}
function ringField() {
  const root = document.getElementById('chopper-mark')?.shadowRoot, f = document.activeElement;
  if (!root || !f || f === document.body) return;
  const b = f.getBoundingClientRect(), el = document.createElement('div');
  el.className = 'r';
  el.style.cssText = `left:${b.x - 4}px;top:${b.y - 4}px;width:${b.width + 8}px;height:${b.height + 8}px;border-radius:7px`;
  root.append(el);
  setTimeout(() => el.remove(), 800);
}

// -- start, and find Chopper again after it was closed --------------------------------

chrome.runtime.onMessage.addListener((m, sender, answer) => {  // popup.js; nothing else can send here
  if (m.type === 'stop') chrome.debugger.detach({tabId: m.tabId}).catch(() => {}).then(() => {
    if (tabs.delete(m.tabId)) { save(); show(); post({event: 'gone', tabId: m.tabId, reason: 'canceled_by_user'}); }
    page(m.tabId, () => document.getElementById('chopper-mark')?.remove());
    answer({});
  });
  else { if (!port) connect(); setTimeout(() => answer({connected: !!port, error: lastError, tabs: [...tabs.keys()]}), 150); }
  return true;
});
chrome.alarms.create('connect', {periodInMinutes: 0.5});
chrome.alarms.onAlarm.addListener(connect);
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
(async () => {  // Chrome restarted this script: drop the hold on tabs whose Chopper connection is gone
  const old = (await chrome.storage.session.get('tabs')).tabs || [];
  for (const [id] of old) if (!tabs.has(id)) await chrome.debugger.detach({tabId: id}).catch(() => {});
  connect();
})();
