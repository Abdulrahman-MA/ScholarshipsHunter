(function () {
  'use strict';

  var TIER_LABEL = { fit: 'strong fit', maybe: 'second look', no: 'not a fit' };
  var MON_LONG = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  var DAY_LONG = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  var STATES = {
    running: ['run', 'Running'],
    ok: ['ok', 'OK'],
    failed: ['err', 'Failed'],
    idle: ['dim', 'Idle']
  };
  var LOG_CAP = 1000;

  var currentView = 'dash';
  var selectedId = null;
  var oppRows = [];
  var oppTotal = null;
  var oppSeq = 0;
  var srcSig = null;
  var logCursor = 0;
  var logsBusy = false;
  var statusBusy = false;
  var running = [];
  var runName = '';
  var runPid = null;
  var runStarted = 0;

  function $(id) { return document.getElementById(id); }

  function esc(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function dash(v) { return v == null || v === '' ? '—' : esc(v); }
  function fmtNum(n) { return n == null || n === '' ? '—' : Number(n).toLocaleString('en-US'); }
  function tierClass(t) { return t === 'fit' || t === 'maybe' || t === 'no' ? t : 'none'; }
  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function mmss(sec) {
    sec = Math.max(0, Math.floor(sec));
    return pad(Math.floor(sec / 60)) + ':' + pad(sec % 60);
  }
  function dayWord(n) { return n === 0 ? 'today' : n === 1 ? '1 day' : n + ' days'; }

  function fmtDate(iso, raw) {
    return iso || raw || '';
  }

  function fmtTimestamp(ts) {
    if (!ts) return '—';
    var m = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/.exec(String(ts));
    return m ? m[1] + ' ' + m[2] : String(ts);
  }

  function splitActions(v) {
    if (!v) return [];
    var text = Array.isArray(v) ? v.join('\n') : String(v);
    return text.split(/\r?\n|;|•/).map(function (s) {
      return s.replace(/^\s*(?:[-*•]|\d+[.)])\s+/, '').trim();
    }).filter(Boolean);
  }

  function stateClass(s) {
    if (!s) return 'dim';
    if (/healthy|ok|valid/i.test(s)) return 'ok';
    if (/limit|wait|slow|warn/i.test(s)) return 'run';
    return 'err';
  }

  function whenReady(cb) {
    if (window.pywebview && window.pywebview.api) { cb(); return; }
    window.addEventListener('pywebviewready', function () { cb(); }, { once: true });
  }

  function callRaw(opts, name, args) {
    var targetView = (opts && opts.view) || currentView;
    var transient = !!(opts && opts.transient);
    return Promise.resolve().then(function () {
      var api = window.pywebview.api;
      return api[name].apply(api, args);
    }).then(function (res) {
      if (res && typeof res === 'object' && !Array.isArray(res) && res.error) {
        showError(res.error, targetView, transient);
        return null;
      }
      if (transient) {
        clearTransientError(targetView);
        if (currentView !== targetView) clearTransientError(currentView);
      }
      return res;
    }).catch(function (e) {
      showError((e && e.message) || String(e), targetView, transient);
      return null;
    });
  }

  function call(name) {
    var args = Array.prototype.slice.call(arguments, 1);
    return callRaw({ view: currentView }, name, args);
  }

  function callFor(view, name) {
    var args = Array.prototype.slice.call(arguments, 2);
    return callRaw({ view: view }, name, args);
  }

  function showError(msg, targetView, transient) {
    var view = targetView || currentView;
    if (targetView && targetView !== currentView) return;
    var el = $('err-' + view);
    if (!el) return;
    el.textContent = String(msg);
    el.dataset.transient = transient ? '1' : '';
    el.hidden = false;
  }

  function clearError(view) {
    var el = $('err-' + (view || currentView));
    if (el) {
      el.textContent = '';
      el.dataset.transient = '';
      el.hidden = true;
    }
  }

  function clearTransientError(view) {
    var el = $('err-' + (view || currentView));
    if (el && el.dataset.transient === '1') clearError(view || currentView);
  }

  function done(view) {
    return function (res) {
      if (!res) return res;
      clearError(view);
      loadSources();
      pollStatus();
      return res;
    };
  }

  function switchView(v) {
    currentView = v;
    document.querySelectorAll('nav button').forEach(function (b) {
      b.classList.toggle('active', b.dataset.v === v);
    });
    document.querySelectorAll('.view').forEach(function (s) {
      s.classList.toggle('active', s.id === v);
    });
    if (v === 'dash') loadOverview();
    if (v === 'opps') loadOpportunities();
    if (v === 'runs') loadSources();
    if (v === 'settings') loadSettings();
  }

  function loadOverview() {
    return callFor('dash', 'get_overview').then(function (d) {
      if (d) renderOverview(d);
    });
  }

  function renderOverview(d) {
    var now = new Date();
    var h = now.getHours();
    var greet = h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening';
    $('dash-kicker').textContent = DAY_LONG[now.getDay()] + ', ' + now.getDate() + ' ' + MON_LONG[now.getMonth()];

    var closing = Array.isArray(d.closing) ? d.closing : [];
    var days = closing.map(function (c) { return c.days_left; })
      .filter(function (n) { return typeof n === 'number'; });
    var tail;
    if (days.length) {
      var n = Math.min.apply(null, days);
      tail = n === 0
        ? '<i>Today</i> is the next deadline.'
        : '<i>' + n + (n === 1 ? ' day' : ' days') + '</i> to the next deadline.';
    } else {
      tail = '<i>Nothing</i> closes in the next 30 days.';
    }
    $('dash-title').innerHTML = greet + '. ' + tail;
    var staleMeta = d.stale ? '<br>expired ' + fmtNum(d.stale) : '';
    $('dash-meta').innerHTML = 'last sweep ' + dash(fmtTimestamp(d.last_sweep)) + '<br>next ' + dash(d.next_sweep) + staleMeta;

    if (d.total != null) oppTotal = d.total;
    $('fig-total').textContent = fmtNum(d.total);
    $('fig-fit').textContent = fmtNum(d.fit);
    $('fig-maybe').textContent = fmtNum(d.maybe);
    $('fig-backlog').textContent = fmtNum(d.backlog);
    $('btn-backlog').textContent = 'Process backlog · ' + fmtNum(d.backlog);

    var cb = $('closing-body');
    if (!closing.length) {
      cb.innerHTML = '<tr><td colspan="3" class="empty">Nothing closes in the next 30 days.</td></tr>';
    } else {
      cb.innerHTML = closing.map(function (c) {
        return '<tr>' +
          '<td>' + dash(c.title) + '<div class="dim">' + dash(c.institution) + '</div></td>' +
          '<td class="mono">' + dash(fmtDate(c.deadline_iso, c.deadline)) +
            (c.days_left != null ? '<div class="days">' + esc(c.days_left) + ' d</div>' : '') + '</td>' +
          '<td><span class="score ' + tierClass(c.tier) + '">' + dash(c.score) + '</span></td>' +
          '</tr>';
      }).join('');
    }

    var y = Array.isArray(d.yield) ? d.yield : [];
    var yb = $('yield-body');
    if (!y.length) {
      yb.innerHTML = '<tr><td colspan="3" class="empty">Nothing scraped in the last 7 days.</td></tr>';
    } else {
      var max = Math.max.apply(null, [1].concat(y.map(function (r) { return Number(r.count) || 0; })));
      yb.innerHTML = y.map(function (r) {
        var count = Number(r.count) || 0;
        var pct = Math.round(count / max * 100);
        return '<tr>' +
          '<td>' + dash(r.source) + (r.failed ? ' <span class="state err">· failed</span>' : '') + '</td>' +
          '<td style="width:42%"><div class="bar"><i class="' + (r.failed ? 'bad' : '') + '" style="width:' + pct + '%"></i></div></td>' +
          '<td class="mono">' + fmtNum(count) + '</td>' +
          '</tr>';
      }).join('');
    }
  }

  function currentFilters() {
    return {
      q: $('f-q').value.trim(),
      tier: $('f-tier').value,
      funding: $('f-funding').value,
      level: $('f-level').value,
      status: $('f-status').value,
      hide_stale: $('f-stale').value,
      sort: $('f-sort').value
    };
  }

  function loadOpportunities(keepClosed) {
    var seq = ++oppSeq;
    return callFor('opps', 'list_opportunities', currentFilters()).then(function (d) {
      if (!d || seq !== oppSeq) return;
      oppRows = Array.isArray(d.rows) ? d.rows : [];
      var keep = selectedId != null && oppRows.some(function (r) { return String(r.id) === selectedId; });
      if (!keep) selectedId = (!keepClosed && oppRows.length) ? String(oppRows[0].id) : null;
      $('opps-meta').innerHTML = fmtNum(oppTotal != null ? oppTotal : d.total) + ' rows<br>showing ' + oppRows.length;
      renderOpps();
    });
  }

  function renderOpps() {
    var tb = $('opps-body');
    if (!oppRows.length) {
      tb.innerHTML = '<tr><td colspan="4" class="empty">No opportunities match these filters.</td></tr>';
    } else {
      tb.innerHTML = oppRows.map(function (r) {
        var badges = '';
        if (r.expired) badges += ' <span class="state err">exp</span>';
        if (r.status && r.status !== 'Active') badges += ' <span class="state ok">' + esc(r.status) + '</span>';
        return '<tr data-id="' + esc(r.id) + '" tabindex="0" class="' + (String(r.id) === selectedId ? 'sel' : '') + '">' +
          '<td><span class="score ' + tierClass(r.tier) + '">' + dash(r.score) + '</span></td>' +
          '<td>' + dash(r.title) + badges + '</td>' +
          '<td class="dim">' + dash(r.institution) + '</td>' +
          '<td class="mono">' + dash(fmtDate(r.deadline_iso, r.deadline)) + '</td>' +
          '</tr>';
      }).join('');
    }
    renderDetail();
  }

  function selectRow(id) {
    selectedId = String(id);
    Array.prototype.forEach.call($('opps-body').rows, function (tr) {
      tr.classList.toggle('sel', tr.dataset.id === selectedId);
    });
    renderDetail();
  }

  function currentRow() {
    var found = oppRows.filter(function (r) { return String(r.id) === selectedId; });
    return found[0] || null;
  }

  function renderDetail() {
    var r = currentRow();
    $('detail-empty').hidden = !!r;
    $('detail-body').hidden = !r;
    if (!r) return;

    var label = TIER_LABEL[r.tier];
    $('d-score').className = 'score ' + tierClass(r.tier);
    $('d-score').textContent = (r.score == null ? '—' : r.score) + (label ? ' · ' + label : '');
    $('d-title').textContent = r.title || 'Untitled';
    $('d-inst').textContent = r.institution || '—';
    $('d-level').textContent = r.type || '—';
    var st = r.status || 'Active';
    $('d-status').innerHTML = esc(st) + (r.expired ? ' <span class="state err">· expired</span>' : '');
    $('d-funding').textContent = r.funding || '—';
    var closes = fmtDate(r.deadline_iso, r.deadline);
    var daysNote = '';
    if (r.expired) {
      daysNote = ' <span class="state err">· expired</span>';
    } else if (r.days_left != null) {
      daysNote = ' <span class="days">· ' + esc(dayWord(r.days_left)) + '</span>';
    }
    $('d-closes').innerHTML = esc(closes || '—') + daysNote;
    $('d-fields').textContent = r.fields || '—';
    $('d-source').textContent = r.source || '—';

    $('d-why').textContent = r.rationale || 'No rationale yet. Run Re-evaluate to score it.';
    $('d-why').classList.toggle('dim', !r.rationale);

    var ol = $('d-prep');
    ol.innerHTML = '';
    var items = splitActions(r.action_items);
    if (!items.length) {
      var none = document.createElement('li');
      none.className = 'dim';
      none.textContent = 'Nothing listed yet.';
      ol.appendChild(none);
    } else {
      items.forEach(function (t) {
        var li = document.createElement('li');
        li.textContent = t;
        ol.appendChild(li);
      });
    }

    $('d-open').disabled = !r.link;
    $('d-reeval').disabled = !r.link;
    $('d-applied').disabled = st === 'Applied';
    $('d-done').disabled = st === 'Done';
  }

  function loadSources() {
    return callFor('runs', 'get_sources').then(function (list) {
      if (Array.isArray(list)) renderSources(list);
    });
  }

  function renderSources(list) {
    var runningCount = list.filter(function (s) { return s.state === 'running'; }).length;
    $('runs-kicker').textContent = list.length + ' sources · ' + runningCount + ' running';

    var sig = list.map(function (s) { return s.key; }).join('|');
    if (sig !== srcSig) {
      srcSig = sig;
      $('ledger-body').innerHTML = list.length
        ? list.map(rowHtml).join('')
        : '<tr><td colspan="6" class="empty">No sources configured.</td></tr>';
    }
    list.forEach(updateRow);
  }

  function rowHtml(s) {
    var args = (s.args || []).map(function (a) {
      var def = a.default == null ? '' : String(a.default);
      var numeric = /^\d+$/.test(def);
      return '<label class="arg"><input data-arg="' + esc(a.name) + '" value="' + esc(def) + '"' +
        (numeric ? '' : ' class="wide"') + '> <span>' + esc(a.label || a.name) + '</span></label>';
    }).join('');
    return '<tr data-key="' + esc(s.key) + '">' +
      '<td class="name">' + esc(s.name) + '</td>' +
      '<td class="how"><div>' + esc(s.method || '') + '</div>' + (args ? '<div class="args">' + args + '</div>' : '') + '</td>' +
      '<td class="mono" data-f="last"></td>' +
      '<td class="mono" data-f="new"></td>' +
      '<td data-f="state"></td>' +
      '<td data-f="action"></td>' +
      '</tr>';
  }

  function rowFor(key) {
    var rows = $('ledger-body').rows;
    for (var i = 0; i < rows.length; i++) {
      if (rows[i].dataset.key === key) return rows[i];
    }
    return null;
  }

  function updateRow(s) {
    var tr = rowFor(s.key);
    if (!tr) return;
    tr.querySelector('[data-f=last]').textContent = fmtTimestamp(s.last_run);
    tr.querySelector('[data-f=new]').textContent = s.new_count == null ? '—' : String(s.new_count);

    var st = STATES[s.state] || STATES.idle;
    var stEl = tr.querySelector('[data-f=state]');
    stEl.className = 'state ' + st[0];
    stEl.textContent = st[1];

    var want = s.state === 'running' ? 'stop' : s.state === 'failed' ? 'retry' : 'run';
    var cell = tr.querySelector('[data-f=action]');
    if (cell.dataset.act !== want) {
      cell.dataset.act = want;
      var label = want === 'stop' ? 'Stop' : want === 'retry' ? 'Retry' : 'Run';
      cell.innerHTML = '<button class="btn line sm" data-act="' + want + '">' + label + '</button>';
    }
  }

  function readArgs(tr) {
    var out = {};
    tr.querySelectorAll('input[data-arg]').forEach(function (i) {
      var v = i.value.trim();
      if (v === '') return;
      out[i.dataset.arg] = /^-?\d+(\.\d+)?$/.test(v) ? Number(v) : v;
    });
    return out;
  }

  function runTask(key, args, view) {
    var targetView = view || currentView;
    return callFor(targetView, 'run_task', key, args || {}).then(done(targetView));
  }

  function pollLogs() {
    if (logsBusy) return Promise.resolve();
    logsBusy = true;
    return callRaw({ view: 'runs', transient: true }, 'get_logs', [logCursor]).then(function (d) {
      if (!d || !Array.isArray(d.lines)) return;
      if (d.next != null) logCursor = d.next;
      if (!d.lines.length) return;

      var log = $('log');
      var empty = $('log-empty');
      if (empty) empty.parentNode.removeChild(empty);

      var atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 24;
      var frag = document.createDocumentFragment();
      d.lines.forEach(function (l) {
        var line = document.createElement('div');
        line.className = 'ln';
        var t = document.createElement('span');
        t.className = 't';
        t.textContent = l.t || '';
        var task = document.createElement('span');
        task.className = 'task';
        task.textContent = l.task || '';
        var msg = document.createElement('span');
        msg.textContent = l.text || '';
        var cls = { ok: 'ok', warn: 'warn', error: 'err' }[l.level];
        if (cls) msg.className = cls;
        line.appendChild(t);
        line.appendChild(document.createTextNode('  '));
        line.appendChild(task);
        line.appendChild(document.createTextNode('  '));
        line.appendChild(msg);
        frag.appendChild(line);
      });
      log.appendChild(frag);
      while (log.childElementCount > LOG_CAP) log.removeChild(log.firstElementChild);
      if (atBottom) log.scrollTop = log.scrollHeight;
    }).then(function () {
      logsBusy = false;
    }, function () {
      logsBusy = false;
    });
  }

  function pollStatus() {
    if (statusBusy) return Promise.resolve();
    statusBusy = true;
    var view = currentView;
    return callRaw({ view: view, transient: true }, 'get_status', []).then(function (d) {
      if (!d) return;
      var list = Array.isArray(d.running) ? d.running : [];
      var was = running.length;
      running = list;
      if (list.length) {
        var first = list[0];
        runName = first.name || first.key || 'Running';
        runPid = first.pid;
        runStarted = Date.now() - (Number(first.elapsed_s) || 0) * 1000;
      }
      renderStatus();
      if (list.length || was || currentView === 'runs') loadSources();
      if (was && !list.length) {
        loadOverview().then(function () {
          if (currentView === 'opps') loadOpportunities();
        });
      }
    }).then(function () {
      statusBusy = false;
    }, function () {
      statusBusy = false;
    });
  }

  function renderStatus() {
    var pulse = $('pulse');
    if (!running.length) {
      pulse.className = 'pulse idle';
      $('st-name').textContent = 'Idle';
      $('st-meta').textContent = 'nothing running';
      return;
    }
    pulse.className = 'pulse';
    $('st-name').textContent = runName;
    var more = running.length > 1 ? ' · +' + (running.length - 1) + ' more' : '';
    $('st-meta').textContent = 'pid ' + (runPid == null ? '—' : runPid) + ' · ' +
      mmss((Date.now() - runStarted) / 1000) + ' elapsed' + more;
  }

  function renderKeys(keys) {
    $('keys-body').innerHTML = keys.length
      ? keys.map(function (k) {
          var cls = k.state ? stateClass(k.state) : 'dim';
          return '<tr><td class="mono">' + dash(k.masked) + '</td><td>' + dash(k.provider) + '</td>' +
            '<td class="state ' + cls + '">' + (k.state ? esc(k.state) : '—') + '</td></tr>';
        }).join('')
      : '<tr><td colspan="3" class="empty">No model keys found in .env.</td></tr>';
    $('btn-check-keys').disabled = !keys.length;
  }

  function renderDaily(daily) {
    daily = daily || {};
    var sel = $('daily-state');
    sel.options[0].textContent = daily.scheduled ? 'On' : 'On (creates the daily task)';
    sel.value = daily.enabled ? 'on' : 'off';
    if (daily.time) $('daily-time').value = daily.time;
    $('daily-note').textContent = daily.scheduled
      ? (daily.enabled ? 'Next run: ' + (daily.next_run || '—') : 'Scheduled task exists but is disabled.')
      : 'No scheduled task yet. Choosing On and saving creates one for RunDaily.bat.';
  }

  function loadSettings() {
    return callFor('settings', 'get_settings').then(function (d) {
      if (!d) return;
      renderKeys(Array.isArray(d.keys) ? d.keys : []);
      renderDaily(d.daily);
    });
  }

  function checkKeys() {
    var btn = $('btn-check-keys');
    btn.disabled = true;
    btn.textContent = 'Checking…';
    callFor('settings', 'check_keys').then(function (d) {
      btn.textContent = 'Check keys';
      if (!d) {
        btn.disabled = !$('keys-body').querySelector('td.mono');
        return;
      }
      clearError('settings');
      var list = Array.isArray(d.keys) ? d.keys : [];
      renderKeys(list);
      btn.disabled = !list.length;
      $('keys-checked').textContent = 'Checked at ' + (d.checked_at || '—');
    });
  }

  function saveDaily() {
    var btn = $('btn-daily-save');
    var enabled = $('daily-state').value === 'on';
    var time = $('daily-time').value;
    if (enabled && !/^\d{2}:\d{2}$/.test(time)) {
      showError('Pick a time for the daily sweep.', 'settings');
      return;
    }
    btn.disabled = true;
    callFor('settings', 'set_daily', enabled, time || null).then(function (d) {
      btn.disabled = false;
      if (!d) return;
      clearError('settings');
      renderDaily(d.daily);
      loadOverview();
    });
  }

  function setRowStatus(status) {
    var r = currentRow();
    if (!r) return;
    var btnApplied = $('d-applied');
    var btnDone = $('d-done');
    btnApplied.disabled = true;
    btnDone.disabled = true;
    callFor('opps', 'mark_opportunity_status', r.id, status, r.canonical_key || null).then(function (res) {
      btnApplied.disabled = false;
      btnDone.disabled = false;
      if (!res) {
        renderDetail();
        return;
      }
      clearError('opps');
      oppTotal = null;
      var archived = !!res.archived;
      if (archived) {
        selectedId = null;
        renderOpps();
      }
      loadOverview().then(function () { return loadOpportunities(archived); });
    }, function () {
      btnApplied.disabled = false;
      btnDone.disabled = false;
      renderDetail();
    });
  }

  function bind() {
    document.querySelectorAll('nav button').forEach(function (b) {
      b.addEventListener('click', function () { switchView(b.dataset.v); });
    });

    var qTimer = null;
    $('f-q').addEventListener('input', function () {
      clearTimeout(qTimer);
      qTimer = setTimeout(loadOpportunities, 200);
    });
    ['f-tier', 'f-funding', 'f-level', 'f-status', 'f-stale', 'f-sort'].forEach(function (id) {
      $(id).addEventListener('change', loadOpportunities);
    });
    $('opps-body').addEventListener('click', function (e) {
      var tr = e.target.closest('tr[data-id]');
      if (tr) selectRow(tr.dataset.id);
    });
    $('opps-body').addEventListener('keydown', function (e) {
      if (e.key !== 'Enter') return;
      var tr = e.target.closest('tr[data-id]');
      if (tr) selectRow(tr.dataset.id);
    });
    $('d-open').addEventListener('click', function () {
      var r = currentRow();
      if (!r || !r.link) return;
      callFor('opps', 'open_link', r.link).then(function (res) { if (res) clearError('opps'); });
    });
    $('d-reeval').addEventListener('click', function () {
      var r = currentRow();
      if (!r || !r.link) return;
      runTask('evaluate_url', { url: r.link }, 'opps');
    });
    $('d-applied').addEventListener('click', function () { setRowStatus('Applied'); });
    $('d-done').addEventListener('click', function () { setRowStatus('Done'); });

    $('btn-deep').addEventListener('click', function () { runTask('deep_eval', {}, 'runs'); });
    $('btn-backlog').addEventListener('click', function () { runTask('backlog', {}, 'runs'); });
    $('btn-all').addEventListener('click', function () { runTask('run_all', {}, 'runs'); });
    $('ledger-body').addEventListener('click', function (e) {
      var btn = e.target.closest('button[data-act]');
      if (!btn) return;
      var tr = btn.closest('tr[data-key]');
      if (!tr) return;
      if (btn.dataset.act === 'stop') {
        callFor('runs', 'stop_task', tr.dataset.key).then(done('runs'));
      } else {
        runTask(tr.dataset.key, readArgs(tr), 'runs');
      }
    });

    function evaluateLink() {
      var url = $('tool-url').value.trim();
      if (!/^https?:\/\/\S+$/i.test(url)) {
        showError('Paste a full link starting with http:// or https://', 'tools');
        return;
      }
      callFor('tools', 'run_task', 'evaluate_url', { url: url }).then(function (res) {
        if (!res) return;
        clearError('tools');
        switchView('runs');
        pollStatus();
      });
    }
    $('tool-eval').addEventListener('click', evaluateLink);
    $('tool-url').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') evaluateLink();
    });

    function harvestSeed() {
      var url = $('tool-seed-url').value.trim();
      if (!/^https?:\/\/\S+$/i.test(url)) {
        showError('Paste a full link starting with http:// or https://', 'tools');
        return;
      }
      callFor('tools', 'run_task', 'seed_harvest', { url: url }).then(function (res) {
        if (!res) return;
        clearError('tools');
        switchView('runs');
        pollStatus();
      });
    }
    $('tool-seed-btn').addEventListener('click', harvestSeed);
    $('tool-seed-url').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') harvestSeed();
    });

    $('tool-login').addEventListener('click', function () { runTask('login', {}, 'tools'); });
    $('tool-clean').addEventListener('click', function () {
      var btn = $('tool-clean');
      var out = $('tool-clean-result');
      btn.disabled = true;
      btn.textContent = 'Cleaning…';
      callFor('tools', 'clean_tracker_now', true, true, true).then(function (res) {
        btn.disabled = false;
        btn.textContent = 'Clean now';
        if (!res) return;
        clearError('tools');
        if (out) {
          out.textContent = 'Removed ' + (res.removed_stale || 0) + ' stale, ' +
            (res.removed_red || 0) + ' low-fit, ' + (res.deduped || 0) +
            ' dupes; archived ' + (res.archived_done || 0) + '. Kept ' +
            (res.kept || 0) + '.';
        }
        oppTotal = null;
        loadOverview().then(function () {
          if (currentView === 'opps') loadOpportunities();
        });
      });
    });
    $('tool-open').addEventListener('click', function () {
      callFor('tools', 'open_tracker').then(function (res) { if (res) clearError('tools'); });
    });

    $('btn-daily').addEventListener('click', function () { runTask('daily', {}, 'settings'); });
    $('btn-check-keys').addEventListener('click', checkKeys);
    $('btn-daily-save').addEventListener('click', saveDaily);
  }

  function init() {
    bind();
    loadOverview();
    loadSources();
    loadSettings();
    pollStatus();
    pollLogs();
    setInterval(pollLogs, 1000);
    setInterval(pollStatus, 2000);
    setInterval(renderStatus, 1000);
  }

  whenReady(init);
})();
