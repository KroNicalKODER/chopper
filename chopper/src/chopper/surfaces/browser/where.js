// Where a text sits, without using the text itself (it differs on every run): a selector from tags, roles and stable
// attributes, plus its place among the matches. "last" = it was the newest one (the latest answer in a chat).
(el => {
  const ATTR = /^(role|itemprop|data-(test.*|.*role|.*type|component|section))$/;
  const PASSING = /stream|active|last|first|current|select|hover|focus|open|new|visible|hidden|anim/i;
  const ok = v => !!v && v.length <= 60 && !/\d/.test(v);  // ids and counters change
  const sig = e => {
    let s = e.tagName.toLowerCase(), strong = false;
    if (ok(e.id)) { s += '#' + CSS.escape(e.id); strong = true; }
    for (const a of e.attributes) if (ATTR.test(a.name) && ok(a.value)) { s += `[${a.name}=${JSON.stringify(a.value)}]`; strong = true; }
    if (!strong) s += [...e.classList].filter(c => ok(c) && /^[A-Za-z][\w-]*$/.test(c) && !PASSING.test(c)).slice(0, 3)
      .map(c => '.' + CSS.escape(c)).join('');
    return [s, strong];
  };
  const parts = [];
  for (let e = el; e && e !== document.body && parts.length < 5; e = e.parentElement) {
    const [s, strong] = sig(e);
    parts.unshift(s);
    if (strong) break;
  }
  const css = parts.join(' > ') || 'body', all = [...document.querySelectorAll(css)], nth = all.indexOf(el);
  return {css, nth, last: nth === all.length - 1};
})
