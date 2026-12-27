(function () {
  'use strict';

  var TIER_LABEL = { fit: 'Strong fit', maybe: 'Second look', no: 'Low fit' };
  var STATES = {
    running: ['run', 'Running'],
    ok: ['ok', 'OK'],
    failed: ['err', 'Failed'],
    idle: ['idle', 'Idle']
  };
  var DEADLINE_LABELS = {
    overdue: ['Overdue', 'is-err'],
    due_7d: ['Due in 7 days', 'is-err'],
    due_30d: ['Due in 8–30 days', 'is-warn'],
    due_later: ['30+ days out', 'is-fit'],
    rolling: ['Rolling', ''],
    unparsed: ['Unspecified', '']
  };
  var SAMPLE_SOP =
    'I am driven by a long-standing interest in theoretical and computational physics, ' +
    'specifically quantum field theory and high-energy phenomenology. During my B.Sc. thesis, ' +
    'I developed Python simulation models for particle detector data analysis under my faculty ' +
    'supervisor and prepared a research manuscript on numerical scattering methods. ' +
    'I seek to join this university research group and collaborate with faculty advisors whose ' +
    'laboratory focuses on computational physics. Consequently, this graduate fellowship will ' +
    'prepare me for a postdoctoral research career and broader scientific impact.';

  var LOG_CAP = 800;
  var PAGE_SIZE = 50;

  var state = {
    view: 'opps',
    anTab: 'marts',
    asTab: 'checklist',
    overview: null,
    oppRows: [],
    oppTotal: null,
    oppPage: 0,
    oppSeq: 0,
    sortCol: 'deadline',
    sortDir: 'asc',
    selectedId: null,
    profiles: [],
    rubrics: [],
    activeProfileId: 'physics_msc_template',
    checklistCache: Object.create(null),
    sources: [],
    srcSig: null,
    running: [],
    runStarted: 0,
    logLines: [],
    logCursor: 0,
    logsBusy: false,
    statusBusy: false,
    drawerOpen: false,
    cmdActiveIdx: 0,
    cmdItems: []
  };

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

  function fmtTimestamp(ts) {
    if (!ts) return '—';
    var m = /^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2})/.exec(String(ts));
    return m ? m[1] + ' ' + m[2] : String(ts);
  }

  function fmtDeadline(r) {
    return r.deadline_iso || r.deadline || 'Unspecified';
  }

  function dueClass(r) {
    if (r.expired) return 'hot';
    if (r.days_left != null && r.days_left <= 7) return 'hot';
    if (r.days_left != null && r.days_left <= 30) return 'soon';
    return 'calm';
  }

  function dueText(r) {
    if (r.expired) return 'Expired';
    if (r.days_left === 0) return 'Today';
    if (r.days_left === 1) return '1d · ' + fmtDeadline(r).slice(5);
    if (r.days_left != null && r.days_left <= 30) return r.days_left + 'd · ' + fmtDeadline(r).slice(5);
    return fmtDeadline(r);
  }

  function splitActions(v) {
    if (!v) return [];
    var text = Array.isArray(v) ? v.join('\n') : String(v);
    return text.split(/\r?\n|;|•/).map(function (s) {
      return s.replace(/^\s*(?:[-*•]|\d+[.)])\s+/, '').trim();
    }).filter(Boolean);
  }

  function magDots(score) {
    var filled = score == null ? 0 : score >= 90 ? 4 : score >= 75 ? 3 : score >= 50 ? 2 : score > 0 ? 1 : 0;
    var html = '<span class="mag-dots" aria-hidden="true">';
    for (var i = 0; i < 4; i++) html += '<i class="' + (i < filled ? 'on' : '') + '"></i>';
    return html + '</span>';
  }

  function keyStateClass(s) {
    if (!s) return 'idle';
    if (/healthy|ok|valid/i.test(s)) return 'ok';
    if (/limit|wait|slow|warn/i.test(s)) return 'warn';
    return 'err';
  }

  function toast(msg, isErr) {
    var host = $('toast-region');
    if (!host) return;
    var el = document.createElement('div');
    el.className = 'toast' + (isErr ? ' is-err' : '');
    el.textContent = String(msg);
    host.appendChild(el);
    setTimeout(function () {
      if (el.parentNode) el.parentNode.removeChild(el);
    }, 3600);
  }

  function showError(msg, view, transient) {
    var target = view || state.view;
    var el = $('err-' + target);
    if (!el) {
      if (!transient) toast(msg, true);
      return;
    }
    el.textContent = String(msg);
    el.dataset.transient = transient ? '1' : '';
    el.hidden = false;
  }

  function clearError(view) {
    var el = $('err-' + (view || state.view));
    if (el) {
      el.textContent = '';
      el.dataset.transient = '';
      el.hidden = true;
    }
  }

  function clearTransientError(view) {
    var el = $('err-' + (view || state.view));
    if (el && el.dataset.transient === '1') clearError(view || state.view);
  }

  function whenReady(cb) {
    if (window.pywebview && window.pywebview.api) { cb(); return; }
    window.addEventListener('pywebviewready', function () { cb(); }, { once: true });
  }

  function callApi(opts, name, args) {
    var view = (opts && opts.view) || state.view;
    var transient = !!(opts && opts.transient);
    return Promise.resolve().then(function () {
      var api = window.pywebview && window.pywebview.api;
      if (!api || typeof api[name] !== 'function') {
        throw new Error('Desktop bridge method unavailable: ' + name);
      }
      return api[name].apply(api, args || []);
    }).then(function (res) {
      if (res && typeof res === 'object' && !Array.isArray(res) && res.error) {
        if (!opts || !opts.silent) showError(res.error, view, transient);
        return null;
      }
      if (transient) clearTransientError(view);
      return res;
    }).catch(function (e) {
      if (!opts || !opts.silent) showError((e && e.message) || String(e), view, transient);
      return null;
    });
  }

  /* ==================== NAVIGATION & SHELL ==================== */
  function setMobileRail(open) {
    $('rail').classList.toggle('open', open);
    $('rail-backdrop').hidden = !open;
    $('btn-menu').setAttribute('aria-expanded', open ? 'true' : 'false');
  }

  function switchView(v) {
    state.view = v;
    setMobileRail(false);
    document.querySelectorAll('.nav-btn').forEach(function (b) {
      var on = b.dataset.view === v;
      b.classList.toggle('active', on);
      if (on) b.setAttribute('aria-current', 'page');
      else b.removeAttribute('aria-current');
    });
    document.querySelectorAll('.view').forEach(function (sec) {
      sec.classList.toggle('active', sec.id === 'view-' + v);
    });
    if (v === 'opps') loadOpportunities();
    if (v === 'overview') loadOverview();
    if (v === 'sources') loadSources();
    if (v === 'analytics') loadAnalytics();
    if (v === 'assistant') syncAssistantSelectors();
    if (v === 'settings') loadSettings();
  }

  function toggleDrawer(force) {
    state.drawerOpen = typeof force === 'boolean' ? force : !state.drawerOpen;
    $('log-drawer').hidden = !state.drawerOpen;
    $('rail-pipeline-btn').setAttribute('aria-expanded', state.drawerOpen ? 'true' : 'false');
    if (state.drawerOpen) {
      var ds = $('drawer-log-stream');
      ds.scrollTop = ds.scrollHeight;
    }
  }

  /* ==================== PROFILES & RUBRICS ==================== */
  function loadProfiles() {
    return callApi({ view: 'opps', silent: true }, 'get_profiles', []).then(function (d) {
      if (!d) return;
      state.profiles = Array.isArray(d.profiles) ? d.profiles : [];
      state.rubrics = Array.isArray(d.rubrics) ? d.rubrics : [];

      var sel = $('profile-select');
      if (!state.profiles.length) {
        sel.innerHTML = '<option value="physics_msc_template">Default Profile</option>';
      } else {
        sel.innerHTML = state.profiles.map(function (p) {
          var shortName = String(p.name || p.id)
            .replace(/\s+Applicant$/i, '')
            .replace(/\bComputer Science\b/i, 'CS')
            .replace(/\bDirect PhD\b/i, 'PhD');
          return '<option value="' + esc(p.id) + '" title="' + esc(p.name) + '">' + esc(shortName) + '</option>';
        }).join('');
        var saved = '';
        try { saved = localStorage.getItem('hunter_active_profile') || ''; } catch (_) {}
        var match = state.profiles.some(function (p) { return p.id === saved; });
        state.activeProfileId = match ? saved : state.profiles[0].id;
        sel.value = state.activeProfileId;
      }
      renderActiveProfileMeta();

      var rubSel = $('sop-rubric-select');
      var sortedRubrics = state.rubrics.slice().sort(function (a, b) {
        if (a.key === 'sop_review') return -1;
        if (b.key === 'sop_review') return 1;
        return String(a.key).localeCompare(String(b.key));
      });
      rubSel.innerHTML = sortedRubrics.length
        ? sortedRubrics.map(function (r) {
            return '<option value="' + esc(r.key) + '">' + esc(r.name) + ' (' + r.criteria_count + ' criteria)</option>';
          }).join('')
        : '<option value="sop_review">SOP Review Rubric</option>';
    });
  }

  function currentProfile() {
    for (var i = 0; i < state.profiles.length; i++) {
      if (state.profiles[i].id === state.activeProfileId) return state.profiles[i];
    }
    return null;
  }

  function profileDisplayName(id) {
    for (var i = 0; i < state.profiles.length; i++) {
      if (state.profiles[i].id === id) return state.profiles[i].name;
    }
    return id || 'Default Profile';
  }

  function renderActiveProfileMeta() {
    var p = currentProfile();
    if (!p) {
      $('profile-meta').textContent = 'Multi-discipline graduate triage';
      return;
    }
    var degreePath = p.degree_held || '';
    if (p.target_degrees && p.target_degrees.length) {
      var targets = p.target_degrees.slice(0, 2).join(', ');
      degreePath = degreePath ? degreePath + ' → ' + targets : targets;
    }
    var bits = [];
    if (degreePath) bits.push(degreePath);
    if (p.funding_requirement) bits.push(p.funding_requirement === 'full' ? 'Full funding' : 'Partial/Full');
    $('profile-meta').textContent = bits.join(' · ') || p.field || 'Active profile';
  }

  /* ==================== OVERVIEW & KPIS ==================== */
  function loadOverview() {
    return callApi({ view: 'overview' }, 'get_overview', []).then(function (d) {
      if (!d) return;
      state.overview = d;
      if (d.total != null) state.oppTotal = d.total;

      var closing = Array.isArray(d.closing) ? d.closing : [];
      $('fig-total').textContent = fmtNum(d.total);
      $('fig-fit').textContent = fmtNum(d.fit);
      $('fig-closing').textContent = fmtNum(closing.length);
      $('fig-backlog').textContent = fmtNum(d.backlog);

      $('ov-total').textContent = fmtNum(d.total);
      $('ov-fit').textContent = fmtNum(d.fit);
      $('ov-maybe').textContent = fmtNum(d.maybe);
      $('ov-backlog').textContent = fmtNum(d.backlog);
      $('nav-count-opps').textContent = fmtNum(d.total);
      $('nav-count-closing').textContent = fmtNum(closing.length);
      $('btn-backlog').textContent = 'Process Backlog (' + fmtNum(d.backlog) + ')';

      updateTopLivePill();

      var soonest = closing.length && closing[0].days_left != null ? closing[0].days_left : null;
      $('ov-title').textContent = soonest === 0
        ? 'Deadline due today'
        : soonest != null
          ? soonest + (soonest === 1 ? ' day' : ' days') + ' until your next deadline'
          : 'No deadlines closing in the next 30 days';
      $('ov-sub').textContent = fmtNum(d.fit) + ' strong fits ready for triage · ' + fmtNum(closing.length) + ' programs closing within 30 days';
      $('ov-closing-count').textContent = fmtNum(closing.length) + ' programs';

      $('ov-last-sweep').textContent = fmtTimestamp(d.last_sweep);
      $('ov-next-sweep').textContent = d.next_sweep || 'Not scheduled';
      $('ov-stale').textContent = fmtNum(d.stale || 0);
      var qs = d.queue_stats || {};
      $('ov-q-breakdown').textContent = (qs.pending || 0) + ' / ' + (qs.leased || 0) + ' / ' + ((qs.failed || 0) + (qs.dead || 0));
      $('ov-sweep-meta').textContent = d.last_sweep ? 'Updated ' + fmtTimestamp(d.last_sweep) : 'No sweep recorded';

      var cb = $('closing-body');
      if (!closing.length) {
        cb.innerHTML = '<tr><td colspan="4" class="empty-msg">No active deadlines closing within 30 days.</td></tr>';
      } else {
        cb.innerHTML = closing.slice(0, 30).map(function (c) {
          return '<tr>' +
            '<td><div class="opp-title-text">' + dash(c.title) + '</div><div class="opp-sub">' + dash(c.institution) + '</div></td>' +
            '<td><span class="due-badge ' + dueClass(c) + '">' + esc(dueText(c)) + '</span></td>' +
            '<td><span class="mag ' + tierClass(c.tier) + '">' + magDots(c.score) + dash(c.score) + '</span></td>' +
            '<td><button type="button" class="btn btn-secondary btn-sm" data-jump-opp="' + esc(c.id) + '">Inspect</button></td>' +
            '</tr>';
        }).join('');
      }

      var y = Array.isArray(d.yield) ? d.yield : [];
      var yl = $('yield-list');
      if (!y.length) {
        yl.innerHTML = '<p class="empty-msg">Nothing scraped in the last 7 days. Run a scraper from Sources &amp; Logs.</p>';
      } else {
        var max = Math.max.apply(null, [1].concat(y.map(function (r) { return Number(r.count) || 0; })));
        yl.innerHTML = y.map(function (r) {
          var count = Number(r.count) || 0;
          var pct = Math.max(4, Math.round((count / max) * 100));
          return '<div class="bar-row">' +
            '<span class="bar-name" title="' + esc(r.source) + '">' + dash(r.source) + '</span>' +
            '<div class="bar-track"><div class="bar-fill ' + (r.failed ? 'is-err' : '') + '" style="width:' + pct + '%"></div></div>' +
            '<span class="bar-val">' + fmtNum(count) + (r.failed ? ' !' : '') + '</span>' +
            '</div>';
        }).join('');
      }
    });
  }

  function updateTopLivePill() {
    var pill = $('top-live-pill');
    var txt = $('top-live-text');
    if (state.running.length) {
      pill.classList.add('is-running');
      var first = state.running[0];
      var extra = state.running.length > 1 ? ' +' + (state.running.length - 1) : '';
      txt.textContent = 'Running: ' + (first.name || first.key) + ' · ' + mmss((Date.now() - state.runStarted) / 1000) + extra;
      return;
    }
    pill.classList.remove('is-running');
    if (state.overview) {
      var closingN = Array.isArray(state.overview.closing) ? state.overview.closing.length : 0;
      txt.textContent = fmtNum(state.overview.fit) + ' Strong Fits · ' + fmtNum(closingN) + ' Closing';
    } else {
      txt.textContent = 'Pipeline Idle';
    }
  }

  /* ==================== OPPORTUNITIES TRIAGE ==================== */
  function currentFilters() {
    return {
      q: $('f-q').value.trim(),
      tier: $('f-tier').value,
      funding: $('f-funding').value,
      level: $('f-level').value,
      status: $('f-status').value,
      hide_stale: $('chip-fresh').getAttribute('aria-pressed') === 'true' ? '1' : '',
      sort: $('f-sort').value
    };
  }

  function syncFilterVisuals() {
    var f = currentFilters();
    $('chip-fit').setAttribute('aria-pressed', f.tier === 'fit' ? 'true' : 'false');
    $('chip-full').setAttribute('aria-pressed', f.funding === 'full' ? 'true' : 'false');
    var secondaryCount = [f.tier, f.funding, f.level, f.status].filter(Boolean).length;
    $('more-filters-label').textContent = secondaryCount ? 'Filters (' + secondaryCount + ')' : 'Filters';
    var hasAny = !!(f.q || f.tier || f.funding || f.level || f.status || f.hide_stale);
    $('btn-reset-filters').hidden = !hasAny;

    document.querySelectorAll('.kpi-cell[data-kpi]').forEach(function (btn) {
      var k = btn.dataset.kpi;
      btn.classList.toggle('is-active',
        (k === 'fit' && f.tier === 'fit') ||
        (k === 'all' && !hasAny)
      );
    });
  }

  function applyClientSort(rows) {
    var col = state.sortCol;
    var dir = state.sortDir === 'desc' ? -1 : 1;
    var sorted = rows.slice();
    sorted.sort(function (a, b) {
      if (col === 'score') {
        var sa = a.score == null ? -1 : Number(a.score);
        var sb = b.score == null ? -1 : Number(b.score);
        if (sa !== sb) return (sa - sb) * dir;
      } else if (col === 'deadline') {
        var da = a.deadline_iso || '9999-99-99';
        var db = b.deadline_iso || '9999-99-99';
        if (da !== db) return (da < db ? -1 : 1) * dir;
      } else if (col === 'title') {
        var ta = String(a.title || '').toLowerCase();
        var tb = String(b.title || '').toLowerCase();
        if (ta !== tb) return (ta < tb ? -1 : 1) * dir;
      } else if (col === 'funding') {
        var fa = String(a.funding || '').toLowerCase();
        var fb = String(b.funding || '').toLowerCase();
        if (fa !== fb) return (fa < fb ? -1 : 1) * dir;
      } else if (col === 'newest') {
        var na = String(a.scraped_date || '');
        var nb = String(b.scraped_date || '');
        if (na !== nb) return (na < nb ? -1 : 1) * dir;
      }
      return String(a.title || '').localeCompare(String(b.title || ''));
    });
    return sorted;
  }

  function syncSortHeaders() {
    document.querySelectorAll('.opp-table thead th').forEach(function (th) {
      var btn = th.querySelector('.th-sort');
      if (!btn) return;
      var active = btn.dataset.sortCol === state.sortCol;
      btn.classList.toggle('is-active', active);
      if (active) {
        btn.setAttribute('data-dir', state.sortDir);
        th.setAttribute('aria-sort', state.sortDir === 'asc' ? 'ascending' : 'descending');
      } else {
        btn.removeAttribute('data-dir');
        th.setAttribute('aria-sort', 'none');
      }
    });
  }

  function loadOpportunities(keepClosed) {
    syncFilterVisuals();
    syncSortHeaders();
    var seq = ++state.oppSeq;
    var f = currentFilters();
    return callApi({ view: 'opps' }, 'list_opportunities', [f]).then(function (d) {
      if (!d || seq !== state.oppSeq) return;
      state.oppRows = applyClientSort(Array.isArray(d.rows) ? d.rows : []);
      state.oppPage = 0;

      /* Hydrate top KPIs immediately on initial unfiltered paint while overview loads */
      var unfiltered = !f.q && !f.tier && !f.funding && !f.level && !f.status && !f.hide_stale;
      if (unfiltered && !state.overview) {
        state.oppTotal = d.total;
        var fitN = 0;
        var closingN = 0;
        state.oppRows.forEach(function (r) {
          if (r.tier === 'fit') fitN++;
          if (r.days_left != null && r.days_left >= 0 && r.days_left <= 30 && (r.status || 'Active').toLowerCase() !== 'done') closingN++;
        });
        $('fig-total').textContent = fmtNum(d.total);
        $('fig-fit').textContent = fmtNum(fitN);
        $('fig-closing').textContent = fmtNum(closingN);
        $('nav-count-opps').textContent = fmtNum(d.total);
        $('nav-count-closing').textContent = fmtNum(closingN);
        if (!state.running.length) {
          $('top-live-text').textContent = fmtNum(fitN) + ' Strong Fits · ' + fmtNum(closingN) + ' Closing';
        }
      }

      var keep = state.selectedId != null && state.oppRows.some(function (r) { return String(r.id) === state.selectedId; });
      if (!keep) state.selectedId = (!keepClosed && state.oppRows.length) ? String(state.oppRows[0].id) : null;

      var sortLabel = $('f-sort').options[$('f-sort').selectedIndex].text;
      var totalAll = state.oppTotal != null ? state.oppTotal : d.total;
      $('opps-telemetry').textContent = 'Showing ' + fmtNum(state.oppRows.length) + ' of ' + fmtNum(totalAll) + ' · ' + sortLabel;
      renderOppsTable();
      syncAssistantSelectors();
    });
  }

  function renderOppsTable() {
    var tb = $('opps-body');
    var pager = $('opps-pager');
    if (!state.oppRows.length) {
      tb.innerHTML = '<tr><td colspan="4" class="empty-msg">No opportunities match your active filters. Try clearing a filter or running a scraper.</td></tr>';
      pager.hidden = true;
      renderInspector();
      return;
    }

    var totalPages = Math.max(1, Math.ceil(state.oppRows.length / PAGE_SIZE));
    state.oppPage = Math.max(0, Math.min(totalPages - 1, state.oppPage));
    var start = state.oppPage * PAGE_SIZE;
    var slice = state.oppRows.slice(start, start + PAGE_SIZE);

    tb.innerHTML = slice.map(function (r) {
      var sel = String(r.id) === state.selectedId;
      var statusBadge = (r.status && r.status !== 'Active')
        ? '<span class="state-pill ok">' + esc(r.status) + '</span>'
        : '';
      var metaParts = [r.institution || 'Institution unspecified'];
      if (r.type) metaParts.push(r.type);
      return '<tr data-id="' + esc(r.id) + '" tabindex="0" class="' + (sel ? 'is-selected' : '') + '">' +
        '<td><span class="mag ' + tierClass(r.tier) + '">' + magDots(r.score) + dash(r.score) + '</span></td>' +
        '<td>' +
          '<div class="opp-row-title">' +
            '<span class="opp-title-text">' + dash(r.title) + '</span>' +
            '<span class="row-quick-actions">' +
              '<button type="button" class="quick-act" data-row-act="Applied" data-row-id="' + esc(r.id) + '">Applied</button>' +
              '<button type="button" class="quick-act" data-row-act="Done" data-row-id="' + esc(r.id) + '">Done</button>' +
            '</span>' +
          '</div>' +
          '<div class="opp-sub"><span>' + esc(metaParts.join(' · ')) + '</span>' + statusBadge + '</div>' +
        '</td>' +
        '<td><div class="opp-funding-clamp" title="' + esc(r.funding || '') + '">' + dash(r.funding) + '</div></td>' +
        '<td><span class="due-badge ' + dueClass(r) + '">' + esc(dueText(r)) + '</span></td>' +
        '</tr>';
    }).join('');

    pager.hidden = state.oppRows.length <= PAGE_SIZE;
    if (!pager.hidden) {
      var end = Math.min(state.oppRows.length, start + PAGE_SIZE);
      $('pager-info').textContent = 'Rows ' + fmtNum(start + 1) + '–' + fmtNum(end) + ' of ' + fmtNum(state.oppRows.length);
      $('btn-page-prev').disabled = state.oppPage <= 0;
      $('btn-page-next').disabled = state.oppPage >= totalPages - 1;
    }
    renderInspector();
  }

  function currentRow() {
    for (var i = 0; i < state.oppRows.length; i++) {
      if (String(state.oppRows[i].id) === state.selectedId) return state.oppRows[i];
    }
    return null;
  }

  function selectRow(id, focusRow) {
    state.selectedId = String(id);
    var idx = -1;
    for (var j = 0; j < state.oppRows.length; j++) {
      if (String(state.oppRows[j].id) === state.selectedId) { idx = j; break; }
    }
    if (idx >= 0) {
      var targetPage = Math.floor(idx / PAGE_SIZE);
      if (targetPage !== state.oppPage) {
        state.oppPage = targetPage;
        renderOppsTable();
      }
    }
    var rows = $('opps-body').rows;
    for (var i = 0; i < rows.length; i++) {
      var on = rows[i].dataset.id === state.selectedId;
      rows[i].classList.toggle('is-selected', on);
      if (on && focusRow) rows[i].scrollIntoView({ block: 'nearest' });
    }
    renderInspector();
  }

  function stepSelection(delta) {
    if (!state.oppRows.length) return;
    var idx = -1;
    for (var i = 0; i < state.oppRows.length; i++) {
      if (String(state.oppRows[i].id) === state.selectedId) { idx = i; break; }
    }
    var next = Math.max(0, Math.min(state.oppRows.length - 1, idx + delta));
    selectRow(state.oppRows[next].id, true);
  }

  function renderInspector() {
    var r = currentRow();
    $('detail-empty').hidden = !!r;
    $('detail-body').hidden = !r;
    if (!r) return;

    var label = TIER_LABEL[r.tier] || 'Unscored';
    $('d-score').className = 'score-badge ' + tierClass(r.tier);
    $('d-score').textContent = (r.score == null ? '—' : r.score) + ' · ' + label;

    var dp = $('d-due-pill');
    dp.className = 'due-badge ' + dueClass(r);
    dp.textContent = r.expired
      ? 'Deadline expired'
      : r.days_left === 0
        ? 'Closes today'
        : r.days_left != null
          ? 'Closes in ' + r.days_left + (r.days_left === 1 ? ' day' : ' days')
          : fmtDeadline(r);

    $('d-title').textContent = r.title || 'Untitled opportunity';
    $('d-inst').textContent = (r.institution || 'Institution unspecified') + (r.source ? ' · ' + r.source : '');
    $('d-funding').textContent = r.funding || 'Unspecified';
    $('d-level').textContent = r.type || 'Unspecified';
    $('d-closes').textContent = fmtDeadline(r);
    $('d-status').textContent = r.status || 'Active';
    $('d-fields').textContent = r.fields || 'Unspecified';
    $('d-source').textContent = r.source || 'Unknown';
    $('d-why').textContent = r.rationale || 'No AI rationale recorded yet. Click Re-evaluate to run a full assessment.';

    var ol = $('d-prep');
    ol.innerHTML = '';
    var items = splitActions(r.action_items);
    if (!items.length) {
      var li = document.createElement('li');
      li.className = 'muted';
      li.textContent = 'No action items extracted yet.';
      ol.appendChild(li);
    } else {
      items.forEach(function (t) {
        var li = document.createElement('li');
        li.textContent = t;
        ol.appendChild(li);
      });
    }

    var st = r.status || 'Active';
    $('d-open').disabled = !r.link;
    $('d-reeval').disabled = !r.link;
    $('d-applied').disabled = st === 'Applied';
    $('d-done').disabled = st === 'Done';

    loadInspectorReadiness(r);
  }

  function loadInspectorReadiness(row) {
    var prof = currentProfile();
    var pname = prof ? prof.name : state.activeProfileId;
    $('d-readiness-label').textContent = 'Readiness · ' + pname;

    var cacheKey = (row.canonical_key || row.id) + '::' + state.activeProfileId;
    if (state.checklistCache[cacheKey]) {
      paintReadiness(state.checklistCache[cacheKey]);
      return;
    }

    $('d-readiness-score').textContent = '…';
    $('d-readiness-bar').style.width = '0%';
    $('d-readiness-bar').className = 'progress-fill';
    $('d-readiness-note').textContent = 'Checking eligibility & documents…';

    callApi({ view: 'opps', silent: true }, 'get_checklist', [row.canonical_key || '', state.activeProfileId]).then(function (chk) {
      if (!chk) {
        $('d-readiness-score').textContent = '—';
        $('d-readiness-note').textContent = 'Checklist unavailable for this row.';
        return;
      }
      state.checklistCache[cacheKey] = chk;
      var active = currentRow();
      if (active && (active.canonical_key || active.id) === (row.canonical_key || row.id)) {
        paintReadiness(chk);
      }
    });
  }

  function paintReadiness(chk) {
    var sc = Number(chk.readiness_score) || 0;
    var blockers = (chk.gaps || []).filter(function (g) { return g.severity === 'blocker'; }).length;
    var warnings = (chk.gaps || []).filter(function (g) { return g.severity === 'warning'; }).length;
    $('d-readiness-score').textContent = sc + ' / 100';
    var bar = $('d-readiness-bar');
    bar.style.width = sc + '%';
    bar.className = 'progress-fill ' + (blockers ? 'is-err' : sc >= 75 ? 'is-fit' : 'is-warn');
    if (blockers) {
      $('d-readiness-note').textContent = blockers + ' eligibility blocker' + (blockers > 1 ? 's' : '') + ' detected';
    } else if (warnings) {
      $('d-readiness-note').textContent = 'Eligible · ' + warnings + ' item' + (warnings > 1 ? 's' : '') + ' to prepare';
    } else {
      $('d-readiness-note').textContent = 'Eligible · All extracted checks satisfied';
    }
  }

  function markRowStatus(row, status) {
    if (!row) return;
    $('d-applied').disabled = true;
    $('d-done').disabled = true;
    callApi({ view: 'opps' }, 'mark_opportunity_status', [row.id, status, row.canonical_key || null]).then(function (res) {
      if (!res) {
        renderInspector();
        return;
      }
      clearError('opps');
      state.oppTotal = null;
      toast(res.archived
        ? 'Marked ' + status + ' and archived "' + (row.title || 'opportunity') + '".'
        : 'Updated status to ' + status + '.');
      if (res.archived && String(row.id) === state.selectedId) state.selectedId = null;
      loadOverview().then(function () { return loadOpportunities(false); });
    });
  }

  /* ==================== SOURCES & LIVE LOGS ==================== */
  function loadSources() {
    return callApi({ view: 'sources' }, 'get_sources', []).then(function (list) {
      if (!Array.isArray(list)) return;
      state.sources = list;
      var runningN = list.filter(function (s) { return s.state === 'running'; }).length;
      $('runs-sub').textContent = list.length + ' configured sources & pipeline tasks · ' + runningN + ' running now';
      $('nav-count-sources').textContent = runningN ? runningN + ' live' : String(list.length);

      var sig = list.map(function (s) { return s.key; }).join('|');
      if (sig !== state.srcSig) {
        state.srcSig = sig;
        $('ledger-body').innerHTML = list.length
          ? list.map(sourceRowHtml).join('')
          : '<tr><td colspan="6" class="empty-msg">No sources configured.</td></tr>';
      }
      list.forEach(updateSourceRow);
    });
  }

  function sourceRowHtml(s) {
    var args = (s.args || []).map(function (a) {
      var def = a.default == null ? '' : String(a.default);
      var numeric = /^\d+$/.test(def);
      return '<label class="src-arg"><span>' + esc(a.label || a.name) + '</span>' +
        '<input type="text" data-arg="' + esc(a.name) + '" value="' + esc(def) + '"' +
        (numeric ? '' : ' class="wide"') + '></label>';
    }).join('');
    return '<tr data-key="' + esc(s.key) + '">' +
      '<td><div class="src-name">' + esc(s.name) + '</div></td>' +
      '<td><div class="src-method">' + esc(s.method || '') + '</div>' + (args ? '<div class="src-args">' + args + '</div>' : '') + '</td>' +
      '<td class="mono" data-f="last">—</td>' +
      '<td class="mono" data-f="new">—</td>' +
      '<td data-f="state"></td>' +
      '<td data-f="action"></td>' +
      '</tr>';
  }

  function updateSourceRow(s) {
    var tr = $('ledger-body').querySelector('tr[data-key="' + s.key + '"]');
    if (!tr) return;
    tr.querySelector('[data-f="last"]').textContent = fmtTimestamp(s.last_run);
    tr.querySelector('[data-f="new"]').textContent = s.new_count == null ? '—' : String(s.new_count);

    var st = STATES[s.state] || STATES.idle;
    var stEl = tr.querySelector('[data-f="state"]');
    stEl.innerHTML = '<span class="state-pill ' + st[0] + '">' + st[1] + '</span>';

    var act = s.state === 'running' ? 'stop' : s.state === 'failed' ? 'retry' : 'run';
    var cell = tr.querySelector('[data-f="action"]');
    if (cell.dataset.act !== act) {
      cell.dataset.act = act;
      var cls = act === 'stop' ? 'btn btn-danger btn-sm' : 'btn btn-secondary btn-sm';
      var lbl = act === 'stop' ? 'Stop' : act === 'retry' ? 'Retry' : 'Run';
      cell.innerHTML = '<button type="button" class="' + cls + '" data-act="' + act + '">' + lbl + '</button>';
    }
  }

  function readRowArgs(tr) {
    var out = {};
    tr.querySelectorAll('input[data-arg]').forEach(function (inp) {
      var v = inp.value.trim();
      if (v !== '') out[inp.dataset.arg] = /^-?\d+(\.\d+)?$/.test(v) ? Number(v) : v;
    });
    return out;
  }

  function runTask(key, args, view, openDrawer) {
    return callApi({ view: view || state.view }, 'run_task', [key, args || {}]).then(function (res) {
      if (!res) return null;
      clearError(view || state.view);
      toast('Started task: ' + key);
      if (openDrawer) toggleDrawer(true);
      loadSources();
      pollStatus();
      return res;
    });
  }

  function pollLogs() {
    if (state.logsBusy) return Promise.resolve();
    state.logsBusy = true;
    return callApi({ view: 'sources', transient: true, silent: true }, 'get_logs', [state.logCursor]).then(function (d) {
      if (!d || !Array.isArray(d.lines)) return;
      if (d.next != null) state.logCursor = d.next;
      if (!d.lines.length) return;

      d.lines.forEach(function (l) { state.logLines.push(l); });
      if (state.logLines.length > LOG_CAP) {
        state.logLines = state.logLines.slice(state.logLines.length - LOG_CAP);
      }
      renderLogs();
    }).then(function () { state.logsBusy = false; }, function () { state.logsBusy = false; });
  }

  function renderLogTarget(el, lines) {
    var atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 30;
    if (!lines.length) {
      el.innerHTML = '<div class="empty-msg">No matching log lines yet.</div>';
      return;
    }
    var frag = document.createDocumentFragment();
    lines.forEach(function (l) {
      var row = document.createElement('div');
      row.className = 'log-line';
      var t = document.createElement('span');
      t.className = 'lt';
      t.textContent = l.t || '';
      var k = document.createElement('span');
      k.className = 'lk';
      k.textContent = l.task || '';
      var msg = document.createElement('span');
      msg.className = 'lv-' + (l.level || 'info');
      msg.textContent = l.text || '';
      row.appendChild(t);
      row.appendChild(k);
      row.appendChild(msg);
      frag.appendChild(row);
    });
    el.innerHTML = '';
    el.appendChild(frag);
    if (atBottom) el.scrollTop = el.scrollHeight;
  }

  function renderLogs() {
    var filter = $('src-log-filter').value;
    var filtered = state.logLines.filter(function (l) {
      if (filter === 'warn') return l.level === 'warn' || l.level === 'error';
      if (filter === 'ok') return l.level === 'ok';
      return true;
    });
    renderLogTarget($('src-log-stream'), filtered);
    renderLogTarget($('drawer-log-stream'), state.logLines.slice(-180));
  }

  function pollStatus() {
    if (state.statusBusy) return Promise.resolve();
    state.statusBusy = true;
    return callApi({ view: state.view, transient: true, silent: true }, 'get_status', []).then(function (d) {
      if (!d) return;
      var list = Array.isArray(d.running) ? d.running : [];
      var wasRunning = state.running.length > 0;
      state.running = list;
      if (list.length) {
        state.runStarted = Date.now() - (Number(list[0].elapsed_s) || 0) * 1000;
      }
      renderRunningStatus();
      if (list.length || wasRunning || state.view === 'sources') loadSources();
      if (wasRunning && !list.length) {
        loadOverview().then(function () {
          if (state.view === 'opps') loadOpportunities();
        });
      }
    }).then(function () { state.statusBusy = false; }, function () { state.statusBusy = false; });
  }

  function renderRunningStatus() {
    updateTopLivePill();
    var dot = $('rail-dot');
    var ddot = $('drawer-dot');
    var pills = $('drawer-running-pills');
    if (!state.running.length) {
      dot.className = 'status-dot idle';
      ddot.className = 'status-dot idle';
      $('rail-st-name').textContent = 'Pipeline Idle';
      $('rail-st-meta').textContent = 'SQLite WAL · Press L';
      $('drawer-running-summary').textContent = 'Idle';
      pills.innerHTML = '';
      return;
    }
    var first = state.running[0];
    var elapsed = mmss((Date.now() - state.runStarted) / 1000);
    dot.className = 'status-dot running';
    ddot.className = 'status-dot running';
    $('rail-st-name').textContent = first.name || first.key;
    $('rail-st-meta').textContent = 'PID ' + first.pid + ' · ' + elapsed + (state.running.length > 1 ? ' · +' + (state.running.length - 1) : '');
    $('drawer-running-summary').textContent = state.running.length + ' active · ' + elapsed;
    pills.innerHTML = state.running.map(function (r) {
      return '<button type="button" class="btn btn-danger btn-sm" data-stop-key="' + esc(r.key) + '">Stop ' + esc(r.key) + '</button>';
    }).join('');
  }

  /* ==================== ANALYTICS & SEMANTIC SEARCH ==================== */
  function loadAnalytics() {
    $('mart-scores').innerHTML = '<div class="skeleton-line"></div><div class="skeleton-line short"></div>';
    $('mart-deadlines').innerHTML = '<div class="skeleton-line"></div>';
    $('mart-funnel-body').innerHTML = '<tr><td colspan="6" class="skel-cell"><div class="skeleton-line"></div></td></tr>';
    $('mart-dups-body').innerHTML = '<tr><td colspan="6" class="skel-cell"><div class="skeleton-line"></div></td></tr>';
    return callApi({ view: 'analytics' }, 'get_analytics', []).then(function (d) {
      if (!d) return;
      $('an-not-ready').hidden = !!d.ready;
      $('an-marts-grid').hidden = !d.ready;
      if (!d.ready) return;

      $('an-lake-time').textContent = d.lake_built_at ? 'Lake built ' + d.lake_built_at : 'Parquet lake';

      var scores = Array.isArray(d.scores) ? d.scores : [];
      var maxScore = Math.max.apply(null, [1].concat(scores.map(function (s) { return Number(s.count) || 0; })));
      $('mart-scores').innerHTML = scores.length
        ? scores.map(function (s) {
            var pct = Math.max(4, Math.round(((Number(s.count) || 0) / maxScore) * 100));
            var cls = /^90|^80|^70/.test(s.bucket) ? 'is-fit' : /^60|^50/.test(s.bucket) ? 'is-warn' : 'is-err';
            return '<div class="bar-row">' +
              '<span class="mono">' + esc(s.bucket) + '</span>' +
              '<div class="bar-track"><div class="bar-fill ' + cls + '" style="width:' + pct + '%"></div></div>' +
              '<span class="bar-val">' + fmtNum(s.count) + '</span>' +
              '</div>';
          }).join('')
        : '<p class="empty-msg">No scored rows in lake.</p>';

      var deadlines = Array.isArray(d.deadlines) ? d.deadlines : [];
      $('mart-deadlines').innerHTML = deadlines.length
        ? deadlines.map(function (b) {
            var meta = DEADLINE_LABELS[b.bucket] || [b.bucket, ''];
            return '<div class="bucket-tile ' + meta[1] + '">' +
              '<span class="b-label">' + esc(meta[0]) + '</span>' +
              '<span class="b-count">' + fmtNum(b.count) + '</span>' +
              '</div>';
          }).join('')
        : '<p class="empty-msg">No deadline buckets found.</p>';

      var funnel = Array.isArray(d.funnel) ? d.funnel : [];
      $('mart-funnel-body').innerHTML = funnel.length
        ? funnel.map(function (r) {
            return '<tr>' +
              '<td><strong>' + dash(r.source) + '</strong></td>' +
              '<td class="mono">' + fmtNum(r.total_opportunities) + '</td>' +
              '<td class="mono">' + fmtNum(r.active_count) + '</td>' +
              '<td class="mono">' + fmtNum(r.qualified_count) + '</td>' +
              '<td class="mono">' + (r.avg_score == null ? '—' : Number(r.avg_score).toFixed(1)) + '</td>' +
              '<td class="mono">' + fmtNum(r.done_applied_count) + '</td>' +
              '</tr>';
          }).join('')
        : '<tr><td colspan="6" class="empty-msg">No source funnel data available.</td></tr>';

      var dups = Array.isArray(d.dups) ? d.dups : [];
      $('mart-dups-body').innerHTML = dups.length
        ? dups.map(function (r) {
            return '<tr>' +
              '<td><strong>' + dash(r.source) + '</strong></td>' +
              '<td class="mono">' + fmtNum(r.opportunity_count) + '</td>' +
              '<td class="mono">' + fmtNum(r.observation_count) + '</td>' +
              '<td class="mono">' + fmtNum(r.suppressed_count) + '</td>' +
              '<td class="mono">' + fmtNum(r.queue_done) + ' / ' + fmtNum(r.queue_total) + '</td>' +
              '<td class="mono">' + fmtNum(r.queue_failed) + '</td>' +
              '</tr>';
          }).join('')
        : '<tr><td colspan="6" class="empty-msg">No provenance records available.</td></tr>';
    });
  }

  function runSemanticSearch(e) {
    if (e) e.preventDefault();
    var q = $('sem-query').value.trim();
    if (!q) { showError('Enter a concept, field, or country query to search.', 'analytics'); return; }
    clearError('analytics');
    var btn = $('btn-sem-search');
    btn.disabled = true;
    btn.textContent = 'Searching…';
    $('sem-results').innerHTML = '<div class="skel-cell"><div class="skeleton-line"></div><div class="skeleton-line short"></div></div>';
    callApi({ view: 'analytics' }, 'semantic_search', [q, Number($('sem-limit').value) || 10, ['opportunity']]).then(function (d) {
      btn.disabled = false;
      btn.textContent = 'Search Index';
      if (!d) return;
      var box = $('sem-results');
      if (!d.ready) {
        box.innerHTML = '<div class="empty-msg">Embeddings index is not built yet. Click <strong>Rebuild Vector Index</strong> above to index your opportunities locally.</div>';
        return;
      }
      if (d.manifest && d.manifest.model_id) {
        $('sem-manifest').textContent = d.manifest.model_id + ' · ' + fmtNum(d.manifest.total_indexed) + ' indexed';
      }
      var res = Array.isArray(d.results) ? d.results : [];
      if (!res.length) {
        box.innerHTML = '<div class="empty-msg">No similar opportunities matched that query.</div>';
        return;
      }
      box.innerHTML = res.map(function (h) {
        var simPct = Math.round((Number(h.similarity) || 0) * 100);
        var meta = [h.institution || h.source || 'Opportunity'];
        if (h.funding) meta.push(h.funding);
        if (h.deadline) meta.push('Closes ' + h.deadline);
        var jumpBtn = h.row_id
          ? '<button type="button" class="btn btn-secondary btn-sm" data-jump-opp="' + esc(h.row_id) + '">Inspect</button>'
          : '';
        return '<div class="sem-hit">' +
          '<div class="sem-hit-main">' +
            '<div class="sem-hit-title">' + dash(h.title) + '</div>' +
            '<div class="sem-hit-meta">' + esc(meta.join(' · ')) + '</div>' +
          '</div>' +
          '<div class="sem-hit-right">' +
            '<span class="pill-info">' + simPct + '% match</span>' +
            (h.score != null ? '<span class="score-badge ' + tierClass(h.tier) + '">' + h.score + '</span>' : '') +
            jumpBtn +
          '</div>' +
          '</div>';
      }).join('');
    });
  }

  function scanNearDuplicates() {
    var thr = Number($('dup-threshold').value) || 0.88;
    var cross = $('dup-cross-only').checked;
    var btn = $('btn-scan-dups');
    btn.disabled = true;
    btn.textContent = 'Scanning…';
    callApi({ view: 'analytics' }, 'get_near_duplicates', [thr, 50, cross]).then(function (d) {
      btn.disabled = false;
      btn.textContent = 'Scan Pairs';
      if (!d) return;
      var tb = $('dup-pairs-body');
      if (!d.ready) {
        tb.innerHTML = '<tr><td colspan="3" class="empty-msg">Vector index not built yet. Click Rebuild Vector Index above.</td></tr>';
        return;
      }
      var pairs = Array.isArray(d.pairs) ? d.pairs : [];
      if (!pairs.length) {
        tb.innerHTML = '<tr><td colspan="3" class="empty-msg">No near-duplicate pairs found above ' + thr.toFixed(2) + ' cosine similarity.</td></tr>';
        return;
      }
      tb.innerHTML = pairs.map(function (p) {
        return '<tr>' +
          '<td class="mono"><strong>' + Number(p.similarity).toFixed(4) + '</strong></td>' +
          '<td><div><strong>' + dash(p.title_a) + '</strong></div><div class="opp-sub">' + dash(p.source_a) + '</div></td>' +
          '<td><div><strong>' + dash(p.title_b) + '</strong></div><div class="opp-sub">' + dash(p.source_b) + '</div></td>' +
          '</tr>';
      }).join('');
    });
  }

  /* ==================== ASSISTANT: CHECKLISTS & SOP REVIEW ==================== */
  function syncAssistantSelectors() {
    var rows = state.oppRows.slice(0, 120);
    var opts = rows.map(function (r) {
      return '<option value="' + esc(r.canonical_key) + '">' + esc((r.score != null ? '[' + r.score + '] ' : '') + (r.title || 'Untitled')) + '</option>';
    }).join('');
    var chkSel = $('chk-opp-select');
    var prevChk = chkSel.value;
    chkSel.innerHTML = '<option value="">Select an opportunity…</option>' + opts;
    if (prevChk) chkSel.value = prevChk;
    else if (currentRow() && currentRow().canonical_key) chkSel.value = currentRow().canonical_key;

    var sopSel = $('sop-opp-select');
    var prevSop = sopSel.value;
    sopSel.innerHTML = '<option value="">No target opportunity (rubric only)</option>' + opts;
    if (prevSop) sopSel.value = prevSop;
  }

  function runChecklist(canonicalKey) {
    var key = canonicalKey || $('chk-opp-select').value;
    if (!key) { showError('Select an opportunity first.', 'assistant'); return; }
    clearError('assistant');
    var btn = $('btn-run-checklist');
    btn.disabled = true;
    btn.textContent = 'Evaluating…';
    callApi({ view: 'assistant' }, 'get_checklist', [key, state.activeProfileId]).then(function (c) {
      btn.disabled = false;
      btn.textContent = 'Evaluate Readiness';
      if (!c) return;
      renderChecklistResult(c);
    });
  }

  function renderChecklistResult(c) {
    var req = c.requirements || {};
    var gaps = Array.isArray(c.gaps) ? c.gaps : [];
    var items = Array.isArray(c.items) ? c.items : [];
    var steps = Array.isArray(c.next_steps) ? c.next_steps : [];
    var eligPill = c.eligible
      ? '<span class="state-pill ok">ELIGIBLE · ' + c.readiness_score + '/100</span>'
      : '<span class="state-pill err">BLOCKERS FOUND · ' + c.readiness_score + '/100</span>';

    var itemsHtml = items.map(function (it) {
      var cls = it.status === 'ready' ? 'ok' : it.status === 'missing' ? 'err' : 'warn';
      return '<div class="chk-row">' +
        '<div><strong>' + esc(it.label) + '</strong><div class="opp-sub">' + esc(it.note || it.category) + '</div></div>' +
        '<span class="state-pill ' + cls + '">' + esc(it.status.toUpperCase()) + '</span>' +
        '</div>';
    }).join('');

    var gapsHtml = gaps.length
      ? gaps.map(function (g) {
          return '<div class="gap-item ' + (g.severity === 'blocker' ? 'blocker' : '') + '">' +
            '<strong>' + esc(g.title) + '</strong>' + esc(g.detail) +
            '</div>';
        }).join('')
      : '<p class="empty-msg">No eligibility blockers or document gaps detected.</p>';

    var stepsHtml = steps.map(function (s) { return '<li>' + esc(s) + '</li>'; }).join('');

    $('chk-output').innerHTML =
      '<div class="panel">' +
        '<div class="panel-head"><div><h2>' + esc(c.title) + '</h2><p class="page-sub">' + dash(c.institution) + ' · Profile: ' + esc(profileDisplayName(c.profile_id)) + '</p></div>' + eligPill + '</div>' +
        '<dl class="spec-grid">' +
          '<div class="spec-item"><dt>Deadline</dt><dd class="mono">' + dash(req.deadline) + '</dd></div>' +
          '<div class="spec-item"><dt>Application Fee</dt><dd>' + dash(req.fee_amount) + '</dd></div>' +
          '<div class="spec-item"><dt>Funding Coverage</dt><dd>' + dash(req.funding_type) + '</dd></div>' +
          '<div class="spec-item"><dt>Required Tests</dt><dd>' + esc((req.required_tests || []).join(', ') || 'None specified') + '</dd></div>' +
        '</dl>' +
      '</div>' +
      '<div class="chk-grid">' +
        '<div class="panel"><h2>Checklist Items</h2><div class="chk-items">' + itemsHtml + '</div></div>' +
        '<div class="panel-stack">' +
          '<div class="panel"><h2>Gaps &amp; Blockers</h2>' + gapsHtml + '</div>' +
          '<div class="panel"><h2>Recommended Next Steps</h2><ol class="prep-list">' + stepsHtml + '</ol></div>' +
        '</div>' +
      '</div>';
  }

  function runSopReview() {
    var doc = $('sop-text').value.trim();
    if (!doc) { showError('Paste a draft SOP or research paper before running review.', 'assistant'); return; }
    clearError('assistant');
    var btn = $('btn-run-sop');
    btn.disabled = true;
    btn.textContent = 'Reviewing…';
    callApi({ view: 'assistant' }, 'review_document_text', [doc, $('sop-opp-select').value, $('sop-rubric-select').value]).then(function (r) {
      btn.disabled = false;
      btn.textContent = 'Run Rubric Review';
      if (!r) return;

      var flags = Array.isArray(r.unsupported_claims) ? r.unsupported_claims : [];
      var crits = Array.isArray(r.criteria_results) ? r.criteria_results : [];
      var scoreCls = r.overall_score >= 75 ? 'fit' : r.overall_score >= 50 ? 'maybe' : 'no';

      var flagsHtml = flags.length
        ? '<div class="insp-section"><h3>Unsupported Claims &amp; Contradictions (' + flags.length + ')</h3>' +
          flags.map(function (f) {
            return '<div class="contradiction-box">' +
              '<strong>' + esc(f.category.replace(/_/g, ' ')) + ' (' + esc(f.severity) + ')</strong>' +
              '<div><em>Draft:</em> "' + esc(f.claim_quote) + '"</div>' +
              '<div><em>Opportunity:</em> "' + esc(f.opportunity_quote) + '"</div>' +
              '<div>' + esc(f.explanation) + '</div>' +
              '</div>';
          }).join('') + '</div>'
        : '<div class="state-pill ok">Zero factual contradictions detected</div>';

      var critsHtml = crits.map(function (c) {
        var spans = (c.evidence_spans || []).map(function (sp) {
          return '<div class="quote-box"><span class="quote-span">[' + sp.start_char + ':' + sp.end_char + ']</span>"' + esc(sp.quote) + '"</div>';
        }).join('');
        return '<div class="crit-item">' +
          '<div class="crit-head"><strong>' + esc(c.criterion_name) + '</strong><span class="mono">' + Number(c.score).toFixed(1) + ' / 100</span></div>' +
          '<p class="small-note muted">' + esc(c.feedback) + '</p>' +
          spans +
          '</div>';
      }).join('');

      $('sop-report').innerHTML =
        '<div class="panel-head"><h2>' + esc(r.rubric_name) + '</h2><span class="score-badge ' + scoreCls + '">' + Number(r.overall_score).toFixed(1) + ' / 100</span></div>' +
        '<p class="prose">' + esc(r.summary) + '</p>' +
        flagsHtml +
        '<div>' + critsHtml + '</div>';
    });
  }

  function exportIcs(view) {
    callApi({ view: view || state.view }, 'export_deadlines_ics', [30, [14, 7, 1], 'deadlines.ics']).then(function (res) {
      if (!res) return;
      toast('Exported ' + res.events_written + ' deadlines to ' + res.output_path);
      if (res.ics_text) {
        var blob = new Blob([res.ics_text], { type: 'text/calendar;charset=utf-8' });
        var url = URL.createObjectURL(blob);
        var a = document.createElement('a');
        a.href = url;
        a.download = 'scholarships_deadlines.ics';
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
      }
    });
  }

  /* ==================== SETTINGS & TOOLS ==================== */
  function loadSettings() {
    return callApi({ view: 'settings' }, 'get_settings', []).then(function (d) {
      if (!d) return;
      renderKeys(Array.isArray(d.keys) ? d.keys : []);
      renderDaily(d.daily || {});
    });
  }

  function renderKeys(keys) {
    $('keys-body').innerHTML = keys.length
      ? keys.map(function (k) {
          var cls = keyStateClass(k.state);
          return '<tr>' +
            '<td class="mono">' + dash(k.masked) + '</td>' +
            '<td>' + dash(k.provider) + '</td>' +
            '<td><span class="state-pill ' + cls + '">' + (k.state ? esc(k.state) : 'Unchecked') + '</span></td>' +
            '</tr>';
        }).join('')
      : '<tr><td colspan="3" class="empty-msg">No GROQ_API_KEYS or GEMINI_API_KEYS found in .env.</td></tr>';
    $('btn-check-keys').disabled = !keys.length;
  }

  function renderDaily(daily) {
    var sel = $('daily-state');
    sel.options[0].textContent = daily.scheduled ? 'Enabled' : 'Enabled (creates Windows task)';
    sel.value = daily.enabled ? 'on' : 'off';
    if (daily.time) $('daily-time').value = daily.time;
    $('daily-note').textContent = daily.scheduled
      ? (daily.enabled ? 'Next scheduled run: ' + (daily.next_run || 'Pending') : 'Windows scheduled task exists and is currently disabled.')
      : 'No Windows scheduled task created yet. Select Enabled and click Save to schedule RunDaily.bat.';
  }

  /* ==================== COMMAND PALETTE ==================== */
  function buildCommandItems(query) {
    var q = (query || '').trim().toLowerCase();
    var actions = [
      { label: 'Opportunities Triage', sub: 'Workspace · Filter, inspect & update statuses', run: function () { switchView('opps'); } },
      { label: 'Daily Overview & Closing Deadlines', sub: 'Workspace · 30-day window & weekly yield', run: function () { switchView('overview'); } },
      { label: 'Sources & Live Logs', sub: 'Workspace · Run scrapers & inspect output', run: function () { switchView('sources'); } },
      { label: 'Analytics & Semantic Search', sub: 'Workspace · DuckDB marts, vector search & duplicates', run: function () { switchView('analytics'); } },
      { label: 'SOP Review & Readiness Checklists', sub: 'Workspace · Verify drafts & requirements', run: function () { switchView('assistant'); } },
      { label: 'Tools & Settings', sub: 'Workspace · API keys, cleaner & daily schedule', run: function () { switchView('settings'); } },
      { label: 'Evaluate a Scholarship URL', sub: 'Action · Score a link immediately', run: function () { openEvalModal(); } },
      { label: 'Run Daily Sweep Now', sub: 'Pipeline · Full scrape, evaluate & clean', run: function () { runTask('daily', {}, state.view, true); } },
      { label: 'Toggle Live Activity Log Drawer', sub: 'Shortcut L · Watch task output anywhere', run: function () { toggleDrawer(); } },
      { label: 'Export Upcoming Deadlines (.ics)', sub: 'Calendar · RFC 5545 file with 14/7/1d reminders', run: function () { exportIcs(state.view); } },
      { label: 'Open Tracker in Excel', sub: 'File · scholarships_tracker.xlsx', run: function () { callApi({ view: state.view }, 'open_tracker', []); } }
    ];

    var oppMatches = state.oppRows.filter(function (r) {
      if (!q) return false;
      var hay = ((r.title || '') + ' ' + (r.institution || '') + ' ' + (r.fields || '')).toLowerCase();
      return hay.indexOf(q) !== -1;
    }).slice(0, 8).map(function (r) {
      return {
        label: r.title || 'Untitled',
        sub: (r.score != null ? 'Fit ' + r.score + ' · ' : '') + (r.institution || '') + ' · ' + fmtDeadline(r),
        run: function () {
          switchView('opps');
          selectRow(r.id, true);
        }
      };
    });

    var filteredActions = actions.filter(function (a) {
      return !q || a.label.toLowerCase().indexOf(q) !== -1 || a.sub.toLowerCase().indexOf(q) !== -1;
    });
    return oppMatches.concat(filteredActions);
  }

  function renderCmdList() {
    state.cmdItems = buildCommandItems($('cmd-input').value);
    state.cmdActiveIdx = 0;
    var host = $('cmd-list');
    if (!state.cmdItems.length) {
      host.innerHTML = '<div class="empty-msg">No matching commands or opportunities.</div>';
      return;
    }
    host.innerHTML = state.cmdItems.map(function (it, idx) {
      return '<button type="button" class="cmd-item' + (idx === 0 ? ' is-active' : '') + '" data-cmd-idx="' + idx + '">' +
        '<span class="cmd-item-label">' + esc(it.label) + '</span>' +
        '<span class="cmd-item-sub">' + esc(it.sub) + '</span>' +
        '</button>';
    }).join('');
  }

  function openCmdPalette() {
    var dlg = $('cmd-dialog');
    $('cmd-input').value = '';
    renderCmdList();
    if (!dlg.open) dlg.showModal();
    $('cmd-input').focus();
  }

  function openEvalModal() {
    var dlg = $('eval-dialog');
    $('eval-modal-url').value = '';
    $('eval-modal-err').hidden = true;
    if (!dlg.open) dlg.showModal();
    $('eval-modal-url').focus();
  }

  /* ==================== EVENT BINDING ==================== */
  function bindEvents() {
    document.querySelectorAll('.nav-btn').forEach(function (b) {
      b.addEventListener('click', function () { switchView(b.dataset.view); });
    });

    $('btn-menu').addEventListener('click', function () {
      setMobileRail(!$('rail').classList.contains('open'));
    });
    $('rail-backdrop').addEventListener('click', function () { setMobileRail(false); });

    $('profile-select').addEventListener('change', function () {
      state.activeProfileId = $('profile-select').value;
      try { localStorage.setItem('hunter_active_profile', state.activeProfileId); } catch (_) {}
      renderActiveProfileMeta();
      renderInspector();
      if (state.view === 'assistant' && $('chk-opp-select').value) runChecklist($('chk-opp-select').value);
      toast('Switched profile to ' + $('profile-select').options[$('profile-select').selectedIndex].text);
    });

    $('rail-pipeline-btn').addEventListener('click', function () { toggleDrawer(); });
    $('btn-drawer-close').addEventListener('click', function () { toggleDrawer(false); });
    $('btn-drawer-sources').addEventListener('click', function () { toggleDrawer(false); switchView('sources'); });

    $('btn-cmd-open').addEventListener('click', openCmdPalette);
    $('top-live-pill').addEventListener('click', function () {
      if (state.running.length) toggleDrawer(true);
      else switchView('overview');
    });
    $('top-btn-sweep').addEventListener('click', function () { runTask('daily', {}, state.view, true); });
    $('top-btn-eval').addEventListener('click', openEvalModal);

    /* KPI interactive shortcuts */
    document.querySelectorAll('.kpi-cell[data-kpi]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var k = btn.dataset.kpi;
        if (k === 'all') {
          resetOppFilters();
        } else if (k === 'fit') {
          $('f-tier').value = $('f-tier').value === 'fit' ? '' : 'fit';
          loadOpportunities();
        } else if (k === 'closing') {
          switchView('overview');
        } else if (k === 'backlog') {
          switchView('sources');
        }
      });
    });

    /* Opportunities filters */
    var qTimer = null;
    $('f-q').addEventListener('input', function () {
      clearTimeout(qTimer);
      qTimer = setTimeout(loadOpportunities, 160);
    });
    ['f-tier', 'f-funding', 'f-level', 'f-status'].forEach(function (id) {
      $(id).addEventListener('change', function () { loadOpportunities(); });
    });
    $('f-sort').addEventListener('change', function () {
      var v = $('f-sort').value;
      state.sortCol = v;
      state.sortDir = v === 'deadline' ? 'asc' : 'desc';
      loadOpportunities();
    });
    $('btn-more-filters').addEventListener('click', function () {
      var panel = $('filter-more');
      var open = panel.hidden;
      panel.hidden = !open;
      $('btn-more-filters').setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    document.querySelectorAll('.th-sort').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var col = btn.dataset.sortCol;
        if (state.sortCol === col) {
          state.sortDir = state.sortDir === 'asc' ? 'desc' : 'asc';
        } else {
          state.sortCol = col;
          state.sortDir = col === 'score' ? 'desc' : 'asc';
        }
        if (col === 'deadline' || col === 'score') $('f-sort').value = col;
        state.oppRows = applyClientSort(state.oppRows);
        state.oppPage = 0;
        syncSortHeaders();
        renderOppsTable();
      });
    });
    $('chip-fit').addEventListener('click', function () {
      $('f-tier').value = $('f-tier').value === 'fit' ? '' : 'fit';
      loadOpportunities();
    });
    $('chip-full').addEventListener('click', function () {
      $('f-funding').value = $('f-funding').value === 'full' ? '' : 'full';
      loadOpportunities();
    });
    $('chip-fresh').addEventListener('click', function () {
      var next = $('chip-fresh').getAttribute('aria-pressed') !== 'true';
      $('chip-fresh').setAttribute('aria-pressed', next ? 'true' : 'false');
      loadOpportunities();
    });
    $('btn-reset-filters').addEventListener('click', resetOppFilters);
    $('btn-page-prev').addEventListener('click', function () {
      if (state.oppPage > 0) { state.oppPage--; renderOppsTable(); }
    });
    $('btn-page-next').addEventListener('click', function () {
      state.oppPage++;
      renderOppsTable();
    });

    $('opps-body').addEventListener('click', function (e) {
      var quick = e.target.closest('[data-row-act]');
      if (quick) {
        e.stopPropagation();
        var id = quick.dataset.rowId;
        var row = state.oppRows.filter(function (r) { return String(r.id) === String(id); })[0];
        if (row) markRowStatus(row, quick.dataset.rowAct);
        return;
      }
      var tr = e.target.closest('tr[data-id]');
      if (tr) selectRow(tr.dataset.id);
    });

    $('opps-body').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') {
        var tr = e.target.closest('tr[data-id]');
        if (tr) selectRow(tr.dataset.id);
      }
    });

    /* Inspector actions */
    $('d-open').addEventListener('click', function () {
      var r = currentRow();
      if (r && r.link) {
        callApi({ view: 'opps' }, 'open_link', [r.link]).then(function (res) {
          if (res) toast('Opened official portal for "' + (r.title || 'opportunity') + '".');
        });
      }
    });
    $('d-reeval').addEventListener('click', function () {
      var r = currentRow();
      if (r && r.link) runTask('evaluate_url', { url: r.link }, 'opps', true);
    });
    $('d-applied').addEventListener('click', function () { markRowStatus(currentRow(), 'Applied'); });
    $('d-done').addEventListener('click', function () { markRowStatus(currentRow(), 'Done'); });
    $('d-open-checklist').addEventListener('click', function () {
      var r = currentRow();
      switchView('assistant');
      setAssistantTab('checklist');
      if (r && r.canonical_key) {
        $('chk-opp-select').value = r.canonical_key;
        runChecklist(r.canonical_key);
      }
    });
    $('d-review-sop').addEventListener('click', function () {
      var r = currentRow();
      switchView('assistant');
      setAssistantTab('sop');
      if (r && r.canonical_key) $('sop-opp-select').value = r.canonical_key;
      $('sop-text').focus();
    });

    /* Overview & jump buttons */
    $('ov-btn-opps').addEventListener('click', function () { switchView('opps'); });
    $('ov-btn-ics').addEventListener('click', function () { exportIcs('overview'); });
    document.addEventListener('click', function (e) {
      var jump = e.target.closest('[data-jump-opp]');
      if (jump) {
        var id = jump.dataset.jumpOpp;
        switchView('opps');
        loadOpportunities().then(function () { selectRow(id, true); });
        return;
      }
      var stop = e.target.closest('[data-stop-key]');
      if (stop) {
        callApi({ view: state.view }, 'stop_task', [stop.dataset.stopKey]).then(function () {
          loadSources();
          pollStatus();
        });
      }
    });

    /* Sources */
    $('btn-deep').addEventListener('click', function () { runTask('deep_eval', {}, 'sources', false); });
    $('btn-backlog').addEventListener('click', function () { runTask('backlog', {}, 'sources', false); });
    $('btn-all').addEventListener('click', function () { runTask('run_all', {}, 'sources', false); });
    $('src-log-filter').addEventListener('change', renderLogs);
    $('btn-clear-logs').addEventListener('click', function () {
      state.logLines = [];
      renderLogs();
    });
    $('ledger-body').addEventListener('click', function (e) {
      var btn = e.target.closest('button[data-act]');
      if (!btn) return;
      var tr = btn.closest('tr[data-key]');
      if (!tr) return;
      if (btn.dataset.act === 'stop') {
        callApi({ view: 'sources' }, 'stop_task', [tr.dataset.key]).then(function () {
          loadSources();
          pollStatus();
        });
      } else {
        runTask(tr.dataset.key, readRowArgs(tr), 'sources', false);
      }
    });

    /* Analytics & Search */
    document.querySelectorAll('[data-an-tab]').forEach(function (t) {
      t.addEventListener('click', function () { setAnalyticsTab(t.dataset.anTab); });
    });
    function rebuildLake() {
      var btn = $('btn-rebuild-lake');
      btn.disabled = true;
      btn.textContent = 'Building…';
      callApi({ view: 'analytics' }, 'rebuild_analytics_lake', []).then(function (res) {
        btn.disabled = false;
        btn.textContent = 'Rebuild Parquet Lake';
        if (res) {
          toast('Parquet analytical lake updated.');
          loadAnalytics();
        }
      });
    }
    $('btn-rebuild-lake').addEventListener('click', rebuildLake);
    $('btn-build-lake-empty').addEventListener('click', rebuildLake);
    $('btn-rebuild-embed').addEventListener('click', function () {
      var btn = $('btn-rebuild-embed');
      btn.disabled = true;
      btn.textContent = 'Indexing…';
      callApi({ view: 'analytics' }, 'rebuild_embeddings', []).then(function (res) {
        btn.disabled = false;
        btn.textContent = 'Rebuild Vector Index';
        if (res && res.manifest) {
          toast('Indexed ' + fmtNum(res.manifest.total_indexed) + ' records locally.');
          $('sem-manifest').textContent = res.manifest.model_id + ' · ' + fmtNum(res.manifest.total_indexed) + ' indexed';
        }
      });
    });
    $('sem-form').addEventListener('submit', runSemanticSearch);
    $('dup-threshold').addEventListener('input', function () {
      $('dup-threshold-val').textContent = Number($('dup-threshold').value).toFixed(2);
    });
    $('btn-scan-dups').addEventListener('click', scanNearDuplicates);

    /* Assistant */
    document.querySelectorAll('[data-as-tab]').forEach(function (t) {
      t.addEventListener('click', function () { setAssistantTab(t.dataset.asTab); });
    });
    $('assist-btn-ics').addEventListener('click', function () { exportIcs('assistant'); });
    $('btn-run-checklist').addEventListener('click', function () { runChecklist(); });
    $('sop-text').addEventListener('input', function () {
      $('sop-char-count').textContent = fmtNum($('sop-text').value.length) + ' / 48,000';
    });
    $('btn-sop-sample').addEventListener('click', function () {
      $('sop-text').value = SAMPLE_SOP;
      $('sop-char-count').textContent = fmtNum(SAMPLE_SOP.length) + ' / 48,000';
    });
    $('btn-run-sop').addEventListener('click', runSopReview);

    /* Settings & Tools */
    $('form-eval-url').addEventListener('submit', function (e) {
      e.preventDefault();
      var url = $('tool-url').value.trim();
      if (!/^https?:\/\/\S+$/i.test(url)) { showError('Enter a full URL starting with http:// or https://', 'settings'); return; }
      runTask('evaluate_url', { url: url }, 'settings', true).then(function (res) {
        if (res) $('tool-url').value = '';
      });
    });
    $('form-seed-url').addEventListener('submit', function (e) {
      e.preventDefault();
      var url = $('tool-seed-url').value.trim();
      if (!/^https?:\/\/\S+$/i.test(url)) { showError('Enter a full URL starting with http:// or https://', 'settings'); return; }
      runTask('seed_harvest', { url: url }, 'settings', true).then(function (res) {
        if (res) $('tool-seed-url').value = '';
      });
    });
    $('tool-login').addEventListener('click', function () { runTask('login', {}, 'settings', false); });
    $('tool-open').addEventListener('click', function () {
      callApi({ view: 'settings' }, 'open_tracker', []).then(function (r) { if (r) toast('Opened scholarships_tracker.xlsx'); });
    });
    $('tool-ics').addEventListener('click', function () { exportIcs('settings'); });
    $('tool-clean').addEventListener('click', function () {
      var btn = $('tool-clean');
      btn.disabled = true;
      btn.textContent = 'Cleaning…';
      callApi({ view: 'settings' }, 'clean_tracker_now', [true, true, true]).then(function (res) {
        btn.disabled = false;
        btn.textContent = 'Clean Tracker Now';
        if (!res) return;
        clearError('settings');
        var msg = 'Removed ' + (res.removed_stale || 0) + ' expired, ' + (res.removed_red || 0) + ' low-fit, ' +
          (res.deduped || 0) + ' duplicates; archived ' + (res.archived_done || 0) + '. Kept ' + (res.kept || 0) + '.';
        $('tool-clean-result').textContent = msg;
        toast('Tracker cleaned · kept ' + fmtNum(res.kept));
        state.oppTotal = null;
        loadOverview();
      });
    });
    $('btn-check-keys').addEventListener('click', function () {
      var btn = $('btn-check-keys');
      btn.disabled = true;
      btn.textContent = 'Probing…';
      callApi({ view: 'settings' }, 'check_keys', []).then(function (d) {
        btn.textContent = 'Probe Key Health';
        if (!d) { btn.disabled = false; return; }
        clearError('settings');
        renderKeys(Array.isArray(d.keys) ? d.keys : []);
        $('keys-checked').textContent = 'Checked at ' + (d.checked_at || '—');
      });
    });
    $('btn-daily-save').addEventListener('click', function () {
      var enabled = $('daily-state').value === 'on';
      var time = $('daily-time').value;
      if (enabled && !/^\d{2}:\d{2}$/.test(time)) {
        showError('Choose a valid 24-hour time (HH:MM).', 'settings');
        return;
      }
      var btn = $('btn-daily-save');
      btn.disabled = true;
      callApi({ view: 'settings' }, 'set_daily', [enabled, time || null]).then(function (d) {
        btn.disabled = false;
        if (!d) return;
        clearError('settings');
        renderDaily(d.daily || {});
        toast('Daily sweep schedule saved.');
        loadOverview();
      });
    });
    $('btn-daily').addEventListener('click', function () { runTask('daily', {}, 'settings', true); });

    /* Dialogs */
    $('cmd-input').addEventListener('input', renderCmdList);
    $('cmd-input').addEventListener('keydown', function (e) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        if (!state.cmdItems.length) return;
        state.cmdActiveIdx = (state.cmdActiveIdx + (e.key === 'ArrowDown' ? 1 : -1) + state.cmdItems.length) % state.cmdItems.length;
        $('cmd-list').querySelectorAll('.cmd-item').forEach(function (el, i) {
          el.classList.toggle('is-active', i === state.cmdActiveIdx);
          if (i === state.cmdActiveIdx) el.scrollIntoView({ block: 'nearest' });
        });
      } else if (e.key === 'Enter' && state.cmdItems[state.cmdActiveIdx]) {
        e.preventDefault();
        $('cmd-dialog').close();
        state.cmdItems[state.cmdActiveIdx].run();
      }
    });
    $('cmd-list').addEventListener('click', function (e) {
      var btn = e.target.closest('[data-cmd-idx]');
      if (!btn) return;
      var item = state.cmdItems[Number(btn.dataset.cmdIdx)];
      $('cmd-dialog').close();
      if (item) item.run();
    });
    $('cmd-dialog').addEventListener('click', function (e) {
      if (e.target === $('cmd-dialog')) $('cmd-dialog').close();
    });

    $('eval-modal-close').addEventListener('click', function () { $('eval-dialog').close(); });
    $('eval-modal-cancel').addEventListener('click', function () { $('eval-dialog').close(); });
    $('eval-modal-form').addEventListener('submit', function (e) {
      e.preventDefault();
      var url = $('eval-modal-url').value.trim();
      if (!/^https?:\/\/\S+$/i.test(url)) {
        $('eval-modal-err').textContent = 'Enter a valid http:// or https:// scholarship link.';
        $('eval-modal-err').hidden = false;
        return;
      }
      $('eval-dialog').close();
      runTask('evaluate_url', { url: url }, state.view, true);
    });
    $('keys-modal-close').addEventListener('click', function () { $('keys-dialog').close(); });
    $('keys-dialog').addEventListener('click', function (e) {
      if (e.target === $('keys-dialog')) $('keys-dialog').close();
    });

    /* Global Keyboard Ergonomics */
    document.addEventListener('keydown', function (e) {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        openCmdPalette();
        return;
      }
      var tag = (document.activeElement && document.activeElement.tagName) || '';
      var inField = tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
      if (inField || $('cmd-dialog').open || $('eval-dialog').open) return;

      if (e.key === '/') {
        e.preventDefault();
        if (state.view !== 'opps') switchView('opps');
        $('f-q').focus();
      } else if (e.key === '?') {
        e.preventDefault();
        var kd = $('keys-dialog');
        if (kd.open) kd.close(); else kd.showModal();
      } else if (e.key.toLowerCase() === 'l') {
        e.preventDefault();
        toggleDrawer();
      } else if (state.view === 'opps') {
        if (e.key === 'j' || e.key === 'ArrowDown') { e.preventDefault(); stepSelection(1); }
        else if (e.key === 'k' || e.key === 'ArrowUp') { e.preventDefault(); stepSelection(-1); }
        else if (e.key.toLowerCase() === 'a') { e.preventDefault(); markRowStatus(currentRow(), 'Applied'); }
        else if (e.key.toLowerCase() === 'd') { e.preventDefault(); markRowStatus(currentRow(), 'Done'); }
        else if (e.key.toLowerCase() === 'o') {
          var r = currentRow();
          if (r && r.link) { e.preventDefault(); callApi({ view: 'opps' }, 'open_link', [r.link]); }
        } else if (e.key.toLowerCase() === 'r') {
          var rr = currentRow();
          if (rr && rr.link) { e.preventDefault(); runTask('evaluate_url', { url: rr.link }, 'opps', true); }
        }
      }
    });
  }

  function resetOppFilters() {
    $('f-q').value = '';
    $('f-tier').value = '';
    $('f-funding').value = '';
    $('f-level').value = '';
    $('f-status').value = '';
    $('chip-fresh').setAttribute('aria-pressed', 'false');
    $('f-sort').value = 'deadline';
    state.sortCol = 'deadline';
    state.sortDir = 'asc';
    loadOpportunities();
  }

  function setAnalyticsTab(tab) {
    state.anTab = tab;
    document.querySelectorAll('[data-an-tab]').forEach(function (b) {
      var on = b.dataset.anTab === tab;
      b.classList.toggle('active', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    ['marts', 'semantic', 'dups'].forEach(function (name) {
      $('an-panel-' + name).hidden = name !== tab;
    });
  }

  function setAssistantTab(tab) {
    state.asTab = tab;
    document.querySelectorAll('[data-as-tab]').forEach(function (b) {
      var on = b.dataset.asTab === tab;
      b.classList.toggle('active', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    ['checklist', 'sop'].forEach(function (name) {
      $('as-panel-' + name).hidden = name !== tab;
    });
  }

  function boot() {
    bindEvents();
    loadOpportunities();
    loadOverview();
    loadSources();
    loadProfiles().then(function () {
      if (currentRow()) renderInspector();
    });
    pollStatus();
    pollLogs();
    setInterval(pollLogs, 1200);
    setInterval(pollStatus, 2200);
    setInterval(renderRunningStatus, 1000);
  }

  whenReady(boot);
})();
