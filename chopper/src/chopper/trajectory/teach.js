// Teach mode (B15): report the user's own clicks, typing, Enter, ticks and dropdown picks to Chopper (window.__chopperTeach binding).
(() => {
  if (window.__chopperTeachOn) return;
  window.__chopperTeachOn = true;
  const TAG = {BUTTON: 'button', SELECT: 'combobox', TEXTAREA: 'textbox', SUMMARY: 'button'};
  const INPUT = {checkbox: 'checkbox', radio: 'radio', button: 'button', submit: 'button', reset: 'button',
                 image: 'button', search: 'searchbox', range: 'slider', number: 'spinbutton'};
  const NOT_FIELD = ['button', 'submit', 'reset', 'image', 'checkbox', 'radio', 'file', 'range', 'color'];
  const ACTIVE = 'a[href],button,input,select,textarea,summary,label,[role],[contenteditable=""],[contenteditable="true"],[onclick],[tabindex]';
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const editable = el => el && el.closest && el.closest('[contenteditable=""],[contenteditable="true"]');
  const role = el => {
    const r = el.getAttribute('role');
    if (r) return r.split(' ')[0];
    if (el.isContentEditable) return 'textbox';
    if (el.tagName === 'INPUT') return INPUT[(el.type || 'text').toLowerCase()] || 'textbox';
    if (el.tagName === 'A') return el.hasAttribute('href') ? 'link' : 'generic';
    return TAG[el.tagName] || 'generic';
  };
  const beside = el => {  // the words in front of a nameless text field, as snapshot.py reads them; told now, before the page moves its fields
    if (!['textbox', 'searchbox', 'combobox', 'spinbutton'].includes(role(el))) return '';
    for (let box = el.parentElement, i = 0; box && box !== document.body && i < 3; box = box.parentElement, i++) {
      if (box.querySelectorAll('input,select,textarea,[contenteditable]').length > 1) return clean(el.previousSibling && el.previousSibling.textContent);
      const r = document.createRange();
      r.setStart(box, 0);
      r.setEndBefore(el);
      const t = clean(r.toString());
      if (t) return t;
    }
    return '';
  };
  const name = el => {  // close to the accessible name; Chopper checks it against its own snapshot
    const by = el.getAttribute('aria-labelledby');
    if (by) {
      const t = clean(by.split(/\s+/).map(id => document.getElementById(id)).filter(Boolean).map(e => e.textContent).join(' '));
      if (t) return t;
    }
    const al = clean(el.getAttribute('aria-label'));
    if (al) return al;
    if (el.labels && el.labels.length) {
      const t = clean([...el.labels].map(l => l.textContent).join(' '));
      if (t) return t;
    }
    if (el.tagName === 'INPUT' && ['button', 'submit', 'reset'].includes(el.type)) return clean(el.value);
    if (!['textbox', 'searchbox', 'combobox'].includes(role(el))) {
      const t = clean(el.innerText || el.textContent);
      if (t) return t;
    }
    return clean(el.getAttribute('title') || el.getAttribute('placeholder') || el.getAttribute('alt')) || beside(el);
  };
  const isField = el => !!el && (el.isContentEditable || el.tagName === 'TEXTAREA' ||
                                 (el.tagName === 'INPUT' && !NOT_FIELD.includes((el.type || 'text').toLowerCase())));
  const send = (k, el, extra) => {
    const b = el.getBoundingClientRect();
    if (!window.__chopperTeach) return;
    window.__chopperTeach({k, role: role(el), name: name(el).slice(0, 200), x: b.left + b.width / 2,
                           y: b.top + b.height / 2, ...extra}).catch(() => {});
  };
  const isToggle = el => !!el && el.tagName === 'INPUT' && ['checkbox', 'radio'].includes((el.type || '').toLowerCase());
  const toggle = el => isToggle(el) ? el : el.tagName === 'LABEL' && isToggle(el.control) ? el.control : null;
  const typed = new WeakMap();
  let pick = null, frame = null;  // frame: the user is pointing at a text to copy
  const flush = (el, submit) => {
    el = editable(el) || el;
    if (!isField(el)) return;
    const v = el.isContentEditable ? el.innerText : el.value;
    if (!submit && typed.get(el) === v) return;
    typed.set(el, v);
    send('type', el, {value: v, submit, password: el.type === 'password'});
  };
  addEventListener('pointerdown', e => {
    if (!e.isTrusted || e.button !== 0 || frame) return;
    const el = e.target.closest(ACTIVE) || e.target;
    if (document.activeElement && document.activeElement !== el) flush(document.activeElement, false);  // typed, then clicked
    if (isField(editable(el) || el) || el.tagName === 'SELECT' || toggle(el)) return;  // focus / ticks come as change
    send('click', el, {x: e.clientX, y: e.clientY});
  }, true);
  addEventListener('change', e => {
    if (!e.isTrusted) return;
    const el = e.target;
    if (isToggle(el)) return send('check', el, {checked: el.checked});
    if (el.tagName === 'SELECT') return send('select', el, {value: clean(el.selectedOptions[0] ? el.selectedOptions[0].label : '')});
    flush(el, false);
  }, true);
  addEventListener('focusout', e => e.isTrusted && editable(e.target) && flush(e.target, false), true);
  // -- copying text: Ctrl+C on a selection, a site's own Copy button, or Chopper's "Copy a text" (point and click)
  const copied = (el, text, extra) => window.__chopperTeach &&
    window.__chopperTeach({k: 'copy', where: __chopperWhere(el), text, ...extra}).catch(() => {});
  const block = el => { while (el.parentElement && getComputedStyle(el).display.startsWith('inline')) el = el.parentElement; return el; };
  const flat = s => s.replace(/[^\p{L}\p{N}]+/gu, '').toLowerCase();
  const holder = text => {  // the smallest, newest element showing this text (a Copy button gives Markdown: compare letters)
    const t = flat(text), head = t.slice(0, 60), tail = t.slice(-60);
    const has = e => { const f = flat(e.textContent); return f.includes(head) && f.includes(tail); };
    if (!t || !has(document.body)) return null;
    let el = document.body;
    for (let next; (next = [...el.children].reverse().find(has)); el = next);
    return block(el);
  };
  const button = text => { const el = holder(text); if (el) copied(el, text, {button: true}); else window.__chopperTeach({k: 'copylost'}).catch(() => {}); };
  addEventListener('copy', e => {
    if (!e.isTrusted) return;
    const f = document.activeElement, sel = getSelection();
    if (f && ['TEXTAREA', 'INPUT'].includes(f.tagName)) return button(f.value.slice(f.selectionStart, f.selectionEnd));
    if (!sel.rangeCount || sel.isCollapsed) return;
    const n = sel.getRangeAt(0).commonAncestorContainer;
    const el = block(n.nodeType === 1 ? n : n.parentElement);
    copied(el, el.innerText);
  }, true);
  const clip = navigator.clipboard;
  if (clip) for (const m of ['writeText', 'write']) {
    const real = clip[m].bind(clip);
    clip[m] = async v => {
      try { button(m === 'writeText' ? String(v) : await (await v[0].getType('text/plain')).text()); } catch (_) {}
      return real(v);
    };
  }
  const mark = el => { pick = el; const b = el.getBoundingClientRect();
    Object.assign(frame.style, {left: b.left + 'px', top: b.top + 'px', width: b.width + 'px', height: b.height + 'px'}); };
  const endPick = () => { frame && frame.remove(); frame = pick = null; };
  window.__chopperPick = () => {
    endPick();
    frame = document.createElement('div');
    frame.setAttribute('aria-hidden', 'true');
    Object.assign(frame.style, {position: 'fixed', zIndex: 2147483647, pointerEvents: 'none', outline: '3px solid #ff7a1a',
                                background: 'rgba(255,122,26,.12)'});
    document.documentElement.appendChild(frame);
  };
  addEventListener('pointermove', e => { if (frame && e.target.nodeType === 1) mark(block(e.target)); }, true);
  for (const k of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) addEventListener(k, e => {
    if (!frame || !e.isTrusted) return;
    e.preventDefault(); e.stopImmediatePropagation();  // the page must not see the click that picks a text
    if (k !== 'click') return;
    const el = pick || block(e.target);
    if (el === document.body || el === document.documentElement) return;  // an empty spot, not a text: keep pointing
    endPick(); copied(el, el.innerText);
  }, true);
  addEventListener('keydown', e => {
    if (!frame || !e.isTrusted) return;
    if (e.key === 'Escape') endPick();
    else if (e.key === 'ArrowUp' && pick && pick.parentElement && pick !== document.body) mark(pick.parentElement);
    else return;
    e.preventDefault(); e.stopImmediatePropagation();
  }, true);
  addEventListener('keydown', e => {
    if (e.isTrusted && e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.target.tagName !== 'TEXTAREA') flush(e.target, true);
  }, true);
})();
