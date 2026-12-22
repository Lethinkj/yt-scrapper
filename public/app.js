'use strict';

const $ = selector => document.querySelector(selector);
const url = $('#url');
const results = $('#results');
const error = $('#error');
const ready = $('#ready');
const busy = $('#busy');
let mode = 'single';
let current = null;

function el(tag, text = '', cls = '') {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (cls) node.className = cls;
  return node;
}
function button(text, click, cls = '', icon) {
  const btn = el('button', text, cls);
  btn.type = 'button';
  btn.onclick = click;
  if (icon) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    const use = document.createElementNS(svg.namespaceURI, 'use');
    use.setAttribute('href', '#' + icon);
    svg.append(use);
    btn.prepend(svg);
  }
  return btn;
}
function syncTheme() {
  const dark = document.documentElement.dataset.theme === 'dark';
  $('#theme use').setAttribute('href', dark ? '#sun' : '#moon');
  $('#theme').setAttribute('aria-label', 'Switch to ' + (dark ? 'light' : 'dark') + ' mode');
}
syncTheme();
$('#theme').onclick = () => {
  const theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  document.documentElement.dataset.theme = theme;
  try { localStorage.setItem('theme', theme); } catch {}
  syncTheme();
};
$('#guide').onclick = () => $('dialog').showModal();
$('#close').onclick = () => $('dialog').close();
$('dialog').onclick = event => {
  const box = $('dialog').getBoundingClientRect();
  if (event.clientX < box.left || event.clientX > box.right ||
      event.clientY < box.top || event.clientY > box.bottom) $('dialog').close();
};

function warn(message) {
  error.textContent = message;
  error.hidden = false;
  error.scrollIntoView({block:'nearest'});
}
function restricted(message, payload, retry) {
  warn(message);
  const actions = el('span', '', 'recovery');
  actions.append(button('Try again', retry, 'minor'));
  const open = el('a', 'Open on YouTube');
  const source = payload.url || url.value;
  const query = new URLSearchParams(source.split('?')[1] || '');
  const video = payload.ids?.[0] || query.get('v') || source.match(/(?:youtu\.be|shorts|embed|live|v)\/([\w-]{11})/)?.[1];
  const list = query.get('list');
  const target = new URL('https://www.youtube.com/');
  if (video) {
    target.pathname = '/watch';
    target.searchParams.set('v', video);
  } else if (list) target.pathname = '/playlist';
  if (list && mode === 'playlist') target.searchParams.set('list', list);
  open.href = target.href;
  open.target = '_blank';
  open.rel = 'noopener noreferrer';
  actions.append(open);
  error.append(actions);
  error.scrollIntoView({block:'nearest'});
}
results.addEventListener('change', () => { error.hidden = true; });
function reset() {
  results.replaceChildren();
  error.hidden = ready.hidden = true;
  $('#paste').hidden = Boolean(url.value);
  $('#clear').hidden = !url.value;
}
function switchMode(type) {
  mode = type;
  for (const id of ['single', 'playlist']) {
    $('#' + id).setAttribute('aria-pressed', String(mode === id));
  }
  const name = mode === 'single' ? 'video' : 'playlist';
  $('#submit span').textContent = 'Fetch ' + name;
  url.placeholder = window.innerWidth <= 540 ? 'Paste ' + name + ' link' : 'Paste a YouTube ' + name + ' link here...';
  reset();
}
$('#single').onclick = () => switchMode('single');
$('#playlist').onclick = () => switchMode('playlist');
url.oninput = () => {
  reset();
  if (/[?&]list=/.test(url.value) && !/[?&]v=|youtu\.be\//.test(url.value)) switchMode('playlist');
};
$('#clear').onclick = () => {
  url.value = '';
  reset();
  url.focus();
};
$('#paste').onclick = async () => {
  try {
    url.value = (await navigator.clipboard.readText()).trim();
    url.oninput();
  } catch {
    warn('Clipboard access is unavailable. Paste directly into the link field.');
  }
  url.focus();
};

async function api(path, options) {
  const response = await fetch('/api/jobs' + path, options);
  const data = await response.json().catch(() => null);
  if (!data) throw new Error('The server is unavailable. Try again in a moment.');
  if (!response.ok || data.error) {
    const err = new Error(data.error || 'This request failed. Please retry.');
    err.code = data.code;
    throw err;
  }
  return data;
}
function loading(message) {
  busy.hidden = !message;
  $('.tabs').inert = $('#fetch').inert = results.inert = Boolean(message);
  if (message) {
    $('#busy span').textContent = message;
    busy.scrollIntoView({block:'nearest'});
  }
}
$('#cancel').onclick = () => {
  if (current) {
    current.cancelled = true;
    $('#cancel').disabled = true;
    loading('Cancelling…');
  }
};
async function job(payload, label, complete) {
  if (current) return;
  const task = current = {cancelled:false};
  error.hidden = ready.hidden = true;
  loading(label);
  try {
    const {id} = await api('', {method:'POST', headers:{'Content-Type':'application/json'},
                               body:JSON.stringify(payload)});
    const path = '/' + id;
    while (!task.cancelled) {
      await new Promise(resolve => setTimeout(resolve, 850));
      if (task.cancelled) break;
      const data = await api(path);
      if (task.cancelled) break;
      if (data.state === 'done') {
        loading('');
        complete(data, '/api/jobs' + path + '/file');
        return;
      }
      if (data.message) $('#busy span').textContent = data.message;
    }
    await fetch('/api/jobs' + path, {method:'DELETE'});
  } catch (err) {
    if (task.cancelled) return;
    if (err.code === 'youtube_restricted') {
      restricted(err.message, payload, () => job(payload, label, complete));
    } else warn(err.message);
  } finally {
    loading('');
    current = null;
    $('#cancel').disabled = false;
  }
}

function track(item, check) {
  const row = el(check ? 'label' : 'div', '', 'row');
  if (check) row.append(check);
  const img = el('img');
  img.loading = 'lazy';
  img.alt = '';
  img.src = 'https://i.ytimg.com/vi/' + item.id + '/mqdefault.jpg';
  img.onerror = () => img.hidden = true;
  const info = el('div');
  const seconds = Math.floor(item.duration || 0);
  const time = seconds ? Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0') : '';
  info.append(el('strong', item.title), el('small', [item.channel, time].filter(Boolean).join(' · ')));
  row.append(img, info);
  return row;
}
function showResults() {
  results.scrollIntoView({block:'start',behavior:'smooth'});
}
function getPlaylist(page) {
  job({action:'playlist',url:url.value,page}, 'Reading playlist…', data => {
    if (data.mixUnavailable) {
      warn(data.mixUnavailable);
      if (data.seed) {
        error.append(' ', button('Open starting video', () => {
          url.value = 'https://www.youtube.com/watch?v=' + data.seed;
          switchMode('single');
          $('#submit').click();
        }, 'minor', 'play'));
      }
      return;
    }
    const checks = data.items.map(() => {
      const check = el('input');
      check.type = 'checkbox';
      check.checked = true;
      return check;
    });
    function showList() {
      ready.hidden = error.hidden = true;
      const controls = el('div', '', 'controls');
      const all = el('input');
      all.type = 'checkbox';
      const label = el('label');
      label.append(all, 'Select page');
      const count = el('span');
      controls.append(label, count);
      const tracks = el('div', '', 'tracks');
      const next = button('Choose quality', () => {
        const picked = data.items.filter((_, i) => checks[i].checked);
        job({action:'inspect',ids:picked.map(item => item.id)}, 'Reading formats…',
            result => options(result.items, showList, picked, result.partial));
      }, 'primary');
      function update() {
        const total = checks.filter(check => check.checked).length;
        all.checked = total > 0 && total === checks.length;
        all.indeterminate = total > 0 && !all.checked;
        count.textContent = total + ' of ' + checks.length + ' selected';
        next.disabled = !total;
      }
      all.onchange = () => {
        checks.forEach(check => check.checked = all.checked);
        update();
      };
      data.items.forEach((item, i) => {
        checks[i].onchange = update;
        tracks.append(track(item, checks[i]));
      });
      update();
      const nav = el('div', '', 'download');
      if (page > 1) nav.append(button('Previous', () => getPlaylist(page - 1), 'minor'));
      nav.append(el('span', 'Page ' + page));
      if (data.more) nav.append(button('Next page', () => getPlaylist(page + 1), 'minor'));
      nav.append(next);
      results.replaceChildren(el('h2', data.title));
      if (data.mix) results.append(el('p', 'YouTube personalizes Mixes. Tracks may differ from your account and change between pages.', 'hint'));
      results.append(controls, tracks, nav);
      if (data.skipped) results.append(el('p', data.skipped + ' unavailable items omitted.', 'hint'));
      showResults();
    }
    showList();
  });
}

function addOptions(select, entries) {
  for (const [value, title] of entries) select.add(new Option(title, value));
}
function options(items, back, original, partial) {
  const available = items.filter(item => !item.error);
  const multiple = available.length > 1;
  const canVideo = available.every(item => item.video.length);
  const canAudio = available.every(item => item.audio.length);
  results.replaceChildren();
  if (back) results.append(button('← Edit selection', back, 'minor'));
  if (partial) results.append(el('p', partial, 'notice'));
  if (multiple) results.append(el('h2', available.length + ' items selected'));
  else results.append(track(available[0]));
  items.forEach((item, i) => {
    if (item.error) results.append(el('p', 'Skipped ' + original[i].title + ' — ' + item.error, 'hint'));
  });
  if (!canVideo && !canAudio) return warn('No shared media type. Try selecting fewer items.');
  const bar = el('div', '', 'controls');
  const toggle = el('div', '', 'switch');
  const video = button('Video', () => render('video'), '', 'film');
  const audio = button('Audio', () => render('audio'), '', 'music');
  video.disabled = !canVideo;
  audio.disabled = !canAudio;
  toggle.append(video, audio);
  bar.append(toggle, el('span', multiple ? 'ZIP archive' : 'Single file', 'hint'));
  const settings = el('div');
  results.append(bar, settings);

  function render(kind) {
    ready.hidden = error.hidden = true;
    const isVideo = kind === 'video';
    video.setAttribute('aria-pressed', String(isVideo));
    audio.setAttribute('aria-pressed', String(!isVideo));
    const quality = el('label', '', 'quality');
    const master = el('select');
    quality.append(isVideo ? 'Video quality' : 'Audio quality', master);
    const mp3 = [320,256,224,192,160,128,96,64].map(rate => ['mp3-' + rate, 'MP3 · ' + rate + ' kbps']);
    const native = item => item.audio.map(source => [source.key, source.label]);
    const levels = item => item.video.map(p => [String(p), p + 'p']);
    const heights = [...new Set(available.flatMap(item => item.video))].sort((a,b) => b-a);
    const shared = native(available[0]).filter(([key, label]) => available.every(
      item => item.audio.some(source => source.key === key && source.label === label)));
    if (isVideo) {
      addOptions(master, multiple ? [['best','Best available · up to 1080p'],
        ...heights.filter(p => available.every(item => item.video.some(v => v <= p)))
          .map(p => [String(p), 'Up to ' + p + 'p'])] : levels(available[0]));
    } else {
      addOptions(master, [['best','Best original audio'], ...shared, ...mp3]);
    }
    const details = el('details');
    details.append(el('summary', 'Set quality for individual items'));
    const perItem = available.map(item => {
      const row = el('label', '', 'quality');
      const select = el('select');
      addOptions(select, isVideo ? levels(item) : [['best','Best original audio'],...native(item),...mp3]);
      row.append(el('span', item.title), select);
      details.append(row);
      return select;
    });
    const hint = el('p', '', 'hint');
    function updateHint() {
      ready.hidden = error.hidden = true;
      hint.textContent = isVideo ? 'MP4 with sound' + (multiple ? ' · Each video uses its highest resolution within your limit.' : '.')
        : 'Original audio keeps the source quality. Higher MP3 bitrates cannot improve the original recording.';
    }
    master.onchange = () => {
      if (!master.value) return;
      perItem.forEach((select, i) => {
        select.value = isVideo ? String(available[i].video.find(
          p => master.value === 'best' || p <= Number(master.value))) : master.value;
      });
      updateHint();
    };
    master.onchange();
    if (multiple) {
      const custom = new Option('Custom qualities', '');
      custom.disabled = true;
      master.add(custom);
      perItem.forEach(select => select.onchange = () => {
        master.value = '';
        updateHint();
        if (isVideo) hint.textContent = 'MP4 with sound · Individual resolutions selected.';
      });
    }
    const bottom = el('div', '', 'download');
    const submit = button(multiple ? 'Download ZIP' : 'Download ' + kind, () => {
      const choices = perItem.map(s => s.value);
      job({action:'download', kind, ids:available.map(item => item.id), choices}, 'Starting download…',
        (data, href) => {
          const link = el('a', data.partial ? 'Save partial ZIP' : 'Save again');
          link.href = href;
          link.download = data.name;
          ready.replaceChildren(el('span', (data.partial || data.name + ' is ready.') + ' Link expires in 10 minutes.'), link);
          ready.hidden = false;
          ready.scrollIntoView({block:'nearest'});
          if (!data.partial) link.click();
          setTimeout(() => {
            if (link.isConnected) ready.replaceChildren(el('span', 'This file has expired. Download it again to prepare a new copy.'));
          }, 600000);
        });
    }, 'primary', 'save');
    bottom.append(el('small', 'Keep this tab open while processing.'), submit);
    settings.replaceChildren(quality, hint);
    if (multiple) settings.append(details);
    settings.append(bottom);
  }
  render(canVideo ? 'video' : 'audio');
  showResults();
}

$('#fetch').onsubmit = event => {
  event.preventDefault();
  if (!url.value.trim()) {
    url.focus();
    return warn('Paste a YouTube link to continue.');
  }
  reset();
  if (mode === 'playlist') getPlaylist(1);
  else job({action:'single',url:url.value}, 'Checking video…', data => options(data.items));
};
switchMode('single');
