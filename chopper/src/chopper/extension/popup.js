async function draw() {
  const s = await chrome.runtime.sendMessage({type: 'status'});
  const state = document.getElementById('state'), list = document.getElementById('tabs');
  state.className = s.connected ? 'on' : '';
  state.textContent = s.connected ? (s.tabs.length ? 'Connected. Working in:' : 'Connected. No tabs in use.')
    : 'Not connected to Chopper.';
  const setup = document.getElementById('setup');
  setup.hidden = s.connected;
  document.getElementById('why').textContent = /not found|forbidden/i.test(s.error)  // Chrome's words when Chopper never registered
    ? 'One step is missing: Chopper has not been set up for this extension yet.'
    : 'Chopper is set up but did not answer. Open it; if that does not help, set it up again:';
  list.replaceChildren(...await Promise.all(s.tabs.map(async id => {
    const tab = await chrome.tabs.get(id), li = document.createElement('li');
    const name = document.createElement('span'), stop = document.createElement('button');
    name.textContent = tab.title || tab.url; stop.textContent = 'Stop';
    stop.setAttribute('aria-label', 'Stop Chopper in ' + name.textContent);
    stop.onclick = async () => { await chrome.runtime.sendMessage({type: 'stop', tabId: id}); draw(); };
    li.append(name, stop);
    return li;
  })));
}
document.getElementById('again').onclick = draw;
draw();
