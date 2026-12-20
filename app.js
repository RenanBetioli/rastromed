'use strict';

(function () {
  const tokenMeta = document.querySelector('meta[name="rastromed-token"]');
  const TOKEN = tokenMeta ? tokenMeta.getAttribute('content') : '';
  const SVG_NS = 'http://www.w3.org/2000/svg';
  const state = { run: null, request: 0 };

  function $(id) { return document.getElementById(id); }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function clear(node) {
    while (node.firstChild) node.removeChild(node.firstChild);
  }

  function svgEl(tag, attrs, text) {
    const node = document.createElementNS(SVG_NS, tag);
    if (attrs) {
      Object.keys(attrs).forEach(function (key) { node.setAttribute(key, String(attrs[key])); });
    }
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function money(cents) {
    const value = Math.round(Number(cents) || 0);
    const sign = value < 0 ? '-' : '';
    const abs = Math.abs(value);
    const units = Math.floor(abs / 100).toLocaleString('en-US');
    const rest = String(abs % 100).padStart(2, '0');
    return sign + 'R$ ' + units + '.' + rest;
  }

  function pct(value) { return (Number(value) * 100).toFixed(1) + '%'; }

  function humanize(code) { return String(code || '').replace(/_/g, ' '); }

  async function api(path, body) {
    const response = await fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-Rastromed-Token': TOKEN },
      body: JSON.stringify(body || {}),
      cache: 'no-store'
    });
    let data = null;
    try { data = await response.json(); } catch (err) { data = null; }
    if (!response.ok) {
      throw new Error(data && data.error ? data.error : 'Request failed (' + response.status + ')');
    }
    return data;
  }

  function showError(message) {
    const box = $('error');
    box.textContent = message;
    box.hidden = false;
  }

  function hideError() { $('error').hidden = true; }

  function card(label, value, sub, extraClass) {
    const node = el('div', 'card' + (extraClass ? ' ' + extraClass : ''));
    node.appendChild(el('div', 'label', label));
    node.appendChild(el('div', 'value', value));
    if (sub) node.appendChild(el('div', 'sub', sub));
    return node;
  }

  function pill(text, className) {
    return el('span', 'pill ' + className, text);
  }

  function renderMetrics(run) {
    const wrap = $('metrics');
    clear(wrap);
    const s = run.summary;
    wrap.appendChild(card('Recovered', money(s.recovered_cents),
      pct(s.recovery_fraction) + ' of ' + money(s.contested_cents), 'card-recovered'));
    wrap.appendChild(card('Contested', money(s.contested_cents), 'root transaction amount'));
    wrap.appendChild(card('NIs issued', String(s.ni_count),
      s.ni_accepted_count + ' accepted · ' + s.path_selected_count + ' prioritized paths'));
    wrap.appendChild(card('Accounts flagged', String(s.flagged_count), 'marked in DICT after accepted NIs'));
    wrap.appendChild(card('Traced paths', String(s.paths_total), s.path_count + ' path(s) evaluated in this run'));
    wrap.appendChild(card('Candidates', String(s.tx_candidates),
      s.accounts_analyzed + ' accounts analysed · top ' + run.params.top_k_paths + ' paths, max ' + run.params.max_transactions + ' NIs'));
  }

  function renderCase(run) {
    const c = run.case;
    const decision = $('case-decision');
    const kind = c.decision === 'auto_notify' ? 'notify' : (c.decision === 'auto_monitor' ? 'monitor' : 'dismiss');
    decision.textContent = c.decision;
    decision.className = 'decision decision-' + kind;
    $('case-meta').textContent = run.scenario.name + ' · ' + run.scenario.template + ' template · seed ' + run.scenario.seed +
      ' · ' + c.candidate_count + ' candidates · ' + c.qualified_candidates + ' qualified · expected ' + money(c.expected_cents);
    const list = $('case-reasons');
    clear(list);
    c.reasons.forEach(function (reason) {
      const li = el('li');
      li.appendChild(el('code', null, reason.code));
      li.appendChild(el('span', null, reason.detail));
      list.appendChild(li);
    });
    $('run-meta').textContent = 'Run #' + run.id + ' · scenario sha256 ' + run.scenario.sha256.slice(0, 16) +
      '… · policy ' + run.policy_mode + ' · ' + run.events.length + ' audit events';
  }

  function scoreClass(score) {
    if (score >= 60) return 'score-high';
    if (score >= 40) return 'score-mid';
    return 'score-low';
  }

  function renderRisk(run) {
    const body = $('risk-body');
    clear(body);
    run.accounts.forEach(function (account) {
      const tr = el('tr', 'clickable');
      tr.tabIndex = 0;
      tr.setAttribute('aria-expanded', 'false');
      tr.appendChild(el('td', 'mono', account.account_id));
      tr.appendChild(el('td', null, account.psp));
      tr.appendChild(el('td', 'num', String(account.hop)));
      const scoreTd = el('td', 'num');
      scoreTd.appendChild(el('span', 'score ' + scoreClass(account.score), String(account.score)));
      tr.appendChild(scoreTd);
      tr.appendChild(el('td', 'num', money(account.balance_cents)));
      const signals = account.contributions.slice(0, 4).map(function (item) {
        return item.code + ' +' + item.points;
      }).join(' · ');
      tr.appendChild(el('td', 'signals', signals || '—'));

      const detail = el('tr', 'detail-row');
      detail.hidden = true;
      const td = el('td');
      td.colSpan = 6;
      const contrib = account.contributions.length
        ? account.contributions.map(function (item) {
            return item.code + ' +' + item.points + ' — ' + item.detail;
          }).join(' | ')
        : 'no risk contribution above threshold';
      td.appendChild(el('div', null, 'Contributions: ' + contrib));
      td.appendChild(el('div', null, 'Inflow ' + money(account.inflow_cents) + ' · outflow in window ' +
        money(account.outflow_cents) + ' (' + account.outflow_count + ' tx) · pass-through ' +
        pct(account.pass_through) + ' · retention ' + pct(account.retention) +
        (account.velocity_seconds === null ? ' · no outflow' : ' · first outflow ' + account.velocity_seconds + 's after inflow')));
      detail.appendChild(td);

      function toggle() {
        detail.hidden = !detail.hidden;
        tr.setAttribute('aria-expanded', detail.hidden ? 'false' : 'true');
      }
      tr.addEventListener('click', toggle);
      tr.addEventListener('keydown', function (event) {
        if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); toggle(); }
      });
      body.appendChild(tr);
      body.appendChild(detail);
    });
  }

  function renderPaths(run) {
    const body = $('paths-body');
    clear(body);
    run.paths.slice(0, 10).forEach(function (path) {
      const tr = el('tr');
      tr.appendChild(el('td', 'num', String(path.rank)));
      const decisionTd = el('td');
      const cls = path.decision === 'notify' ? 'pill-notify' : 'pill-skip';
      const badge = pill(path.decision, cls);
      if (path.reasons.length) badge.title = path.reasons.map(function (r) { return r.detail; }).join(' ; ');
      decisionTd.appendChild(badge);
      tr.appendChild(decisionTd);
      tr.appendChild(el('td', 'chain', path.account_chain.join(' → ')));
      tr.appendChild(el('td', 'num', String(path.hops)));
      tr.appendChild(el('td', 'num', money(path.expected_cents)));
      tr.appendChild(el('td', 'num', String(path.score)));
      const reasonRow = el('tr', 'detail-row');
      reasonRow.hidden = true;
      const reasonTd = el('td');
      reasonTd.colSpan = 6;
      reasonTd.appendChild(el('div', null, path.reasons.map(function (r) { return r.code + ': ' + r.detail; }).join(' | ')));
      reasonRow.appendChild(reasonTd);
      body.appendChild(tr);
      if (path.rank <= 3) body.appendChild(reasonRow);
      else {
        tr.classList.add('clickable');
        tr.addEventListener('click', function () { reasonRow.hidden = !reasonRow.hidden; });
      }
      reasonRow.hidden = true;
    });
    $('paths-note').textContent = run.paths_total + ' paths traced from the root; showing top ' +
      Math.min(run.paths.length, 10) + '. Each path is a chain of candidate transactions ending at the transaction whose balance would be blocked.';
  }

  function renderNis(run) {
    const body = $('ni-body');
    clear(body);
    const accepted = new Map();
    run.simulation.acceptances.forEach(function (item) { accepted.set(item.tx_id, item); });
    run.nis.forEach(function (ni) {
      const result = accepted.get(ni.tx_id);
      const tr = el('tr');
      tr.appendChild(el('td', 'num', String(ni.order)));
      tr.appendChild(el('td', 'mono', ni.tx_id + (ni.is_root ? ' (root)' : '')));
      tr.appendChild(el('td', null, ni.to_account + (ni.is_root ? ' (receiver)' : '')));
      tr.appendChild(el('td', 'num', money(ni.requested_cents)));
      tr.appendChild(el('td', 'num', String(ni.score)));
      const resultTd = el('td');
      if (!result) resultTd.appendChild(el('span', 'muted', '—'));
      else resultTd.appendChild(pill(result.accepted ? 'accepted' : 'refused', result.accepted ? 'pill-accepted' : 'pill-refused'));
      tr.appendChild(resultTd);
      tr.appendChild(el('td', 'num', result ? money(result.blocked_cents) : '—'));
      body.appendChild(tr);
    });
    const flagged = run.simulation.flagged_accounts;
    $('flagged-note').textContent = flagged.length
      ? 'Flagged in DICT: ' + flagged.join(', ') + '. Refusals release nothing; disconnected accepted branches are flagged but not refunded.'
      : 'No account was flagged for this case.';
  }

  function renderRefunds(run) {
    const body = $('refund-body');
    clear(body);
    const refunds = run.simulation.refunds;
    if (!refunds.length) {
      const tr = el('tr');
      const td = el('td', 'muted', 'No refund request was processed.');
      td.colSpan = 6;
      tr.appendChild(td);
      body.appendChild(tr);
      return;
    }
    refunds.forEach(function (refund) {
      const tr = el('tr');
      tr.appendChild(el('td', 'mono', refund.tx_id));
      tr.appendChild(el('td', null, refund.to_account));
      tr.appendChild(el('td', 'num', money(refund.blocked_cents)));
      tr.appendChild(el('td', 'num', money(refund.refunded_cents)));
      tr.appendChild(el('td', 'num', money(refund.contested_remaining_cents)));
      const outcomeTd = el('td');
      const cls = refund.refunded_cents > 0 ? 'pill-refunded' : 'pill-warn';
      outcomeTd.appendChild(pill(humanize(refund.reason), cls));
      tr.appendChild(outcomeTd);
      body.appendChild(tr);
    });
  }

  function renderTimeline(run) {
    const list = $('timeline');
    clear(list);
    run.events.forEach(function (event) {
      const li = el('li');
      li.appendChild(el('span', 'seq', String(event.seq)));
      const wrap = el('div');
      wrap.appendChild(el('div', 'etype', event.type));
      wrap.appendChild(el('div', null, event.message));
      li.appendChild(wrap);
      list.appendChild(li);
    });
  }

  function populateLegend() {
    const legend = $('legend');
    clear(legend);
    [
      ['dot dot-victim', 'victim'],
      ['dot dot-receiver', 'root receiver'],
      ['dot dot-flagged', 'flagged account'],
      ['dot dot-account', 'not flagged'],
      ['dot dot-accepted', 'NI accepted'],
      ['dot dot-refused', 'NI refused'],
      ['dot dot-idle', 'not notified']
    ].forEach(function (item) {
      const span = el('span');
      span.appendChild(el('span', item[0]));
      span.appendChild(document.createTextNode(item[1]));
      legend.appendChild(span);
    });
  }

  function buildGraph(graph, run) {
    const container = $('graph');
    clear(container);
    const hops = Array.from(new Set(graph.nodes.map(function (n) { return n.hop; }))).sort(function (a, b) { return a - b; });
    const columns = new Map();
    hops.forEach(function (hop) { columns.set(hop, []); });
    graph.nodes.forEach(function (node) { columns.get(node.hop).push(node); });
    const colGap = 180;
    const rowGap = 80;
    const padX = 90;
    const padY = 64;
    const maxCount = Math.max.apply(null, hops.map(function (hop) { return columns.get(hop).length; }).concat([1]));
    const width = padX * 2 + Math.max(0, hops.length - 1) * colGap;
    const height = padY * 2 + (maxCount - 1) * rowGap;
    const pos = new Map();
    hops.forEach(function (hop, columnIndex) {
      const parentY = new Map();
      graph.edges.forEach(function (edge) {
        if (edge.hop === hop && pos.has(edge.from)) parentY.set(edge.to, pos.get(edge.from).y);
      });
      const list = columns.get(hop).slice().sort(function (a, b) {
        const ay = parentY.has(a.id) ? parentY.get(a.id) : Number.MAX_SAFE_INTEGER;
        const by = parentY.has(b.id) ? parentY.get(b.id) : Number.MAX_SAFE_INTEGER;
        return ay - by || (b.score === null ? -1 : b.score) - (a.score === null ? -1 : a.score) || a.id.localeCompare(b.id);
      });
      const offset = (maxCount - list.length) * rowGap / 2;
      list.forEach(function (node, rowIndex) {
        pos.set(node.id, { x: padX + columnIndex * colGap, y: padY + offset + rowIndex * rowGap, node: node });
      });
    });

    const root = svgEl('svg', { viewBox: '0 0 ' + width + ' ' + height, width: width, height: height, role: 'img', 'aria-label': 'Transaction graph with ' + graph.nodes.length + ' accounts and ' + graph.edges.length + ' edges' });

    graph.edges.forEach(function (edge) {
      const from = pos.get(edge.from);
      const to = pos.get(edge.to);
      if (!from || !to) return;
      let stroke = '#475569';
      let dash = '5 5';
      if (edge.accepted === true) { stroke = '#34d399'; dash = ''; }
      else if (edge.accepted === false) { stroke = '#f87171'; dash = ''; }
      else if (edge.notified) { stroke = '#fbbf24'; dash = '2 4'; }
      const line = svgEl('line', {
        x1: from.x, y1: from.y, x2: to.x, y2: to.y, stroke: stroke,
        'stroke-width': edge.is_root ? 3.2 : 2, 'stroke-linecap': 'round'
      });
      if (dash) line.setAttribute('stroke-dasharray', dash);
      const title = svgEl('title', null, edge.tx_id + (edge.is_root ? ' (root)' : '') + ': ' + money(edge.amount_cents) +
        ' · score ' + edge.score + ' · ' + (edge.notified ? 'NI ' + money(edge.ni_cents) : 'not notified') +
        (edge.accepted === null ? '' : edge.accepted ? ' · accepted' : ' · refused'));
      line.appendChild(title);
      root.appendChild(line);
      if (edge.notified) {
        const mx = (from.x + to.x) / 2;
        const my = (from.y + to.y) / 2;
        root.appendChild(svgEl('text', {
          x: mx, y: my - 6, 'text-anchor': 'middle', 'font-size': 10,
          fill: edge.accepted === false ? '#fca5a5' : '#a7f3d0',
          stroke: '#0a1020', 'stroke-width': 3, 'paint-order': 'stroke',
          'stroke-linejoin': 'round'
        }, money(edge.ni_cents)));
      }
    });

    graph.nodes.forEach(function (node) {
      const point = pos.get(node.id);
      if (!point) return;
      let fill = '#1e293b';
      let stroke = '#64748b';
      let inner = node.score === null ? 'V' : String(node.score);
      if (node.role === 'victim') { fill = '#64748b'; stroke = '#94a3b8'; inner = 'V'; }
      else if (node.flagged) { fill = '#7f1d1d'; stroke = '#f87171'; }
      else if (node.role === 'receiver') { fill = '#0f2f33'; stroke = '#2dd4bf'; }
      const group = svgEl('g');
      const circle = svgEl('circle', { cx: point.x, cy: point.y, r: 20, fill: fill, stroke: stroke, 'stroke-width': 2 });
      circle.appendChild(svgEl('title', null, node.id + ' · ' + node.psp + ' · hop ' + node.hop +
        ' · score ' + (node.score === null ? 'n/a' : node.score) +
        ' · balance ' + money(node.balance_cents) + ' · ' + (node.flagged ? 'flagged in DICT' : 'not flagged')));
      group.appendChild(circle);
      group.appendChild(svgEl('text', {
        x: point.x, y: point.y + 4, 'text-anchor': 'middle', 'font-size': 11, 'font-weight': 700,
        fill: node.flagged ? '#fecaca' : (node.role === 'victim' ? '#0b1220' : '#e2e8f0')
      }, inner));
      group.appendChild(svgEl('text', {
        x: point.x, y: point.y + 36, 'text-anchor': 'middle', 'font-size': 10, fill: '#94a3b8'
      }, node.id));
      root.appendChild(group);
    });
    container.appendChild(root);
    const s = run.summary;
    const caption = el('p', 'muted small', graph.nodes.length + ' accounts · ' + graph.edges.length +
      ' traced edges · ' + s.ni_count + ' NIs · ' + s.flagged_count + ' flagged. Dashed edges were not notified; amounts are the requested NI values.');
    caption.id = 'graph-caption';
    container.appendChild(caption);
  }

  function render(run) {
    state.run = run;
    hideError();
    $('result').hidden = false;
    renderCase(run);
    renderMetrics(run);
    renderRisk(run);
    renderPaths(run);
    renderNis(run);
    renderRefunds(run);
    buildGraph(run.graph, run);
    renderTimeline(run);
  }

  async function refreshHistory(selectId) {
    try {
      const data = await api('/api/runs/list', {});
      const select = $('history');
      const current = selectId !== undefined ? String(selectId) : select.value;
      clear(select);
      select.appendChild(el('option', null, '—'));
      select.firstChild.value = '';
      data.runs.forEach(function (run) {
        const option = el('option', null, '#' + run.id + ' · ' + run.scenario_name + ' · ' +
          run.case_decision + ' · ' + money(run.recovered_cents));
        option.value = String(run.id);
        select.appendChild(option);
      });
      if (current) select.value = current;
    } catch (err) {
      /* history is optional; ignore */
    }
  }

  async function runAnalysis() {
    const template = $('template').value;
    const seedRaw = $('seed').value.trim();
    const seed = Number(seedRaw);
    if (!/^\d+$/.test(seedRaw) || seed > 2147483647) {
      showError('Seed must be an integer between 0 and 2147483647.');
      return;
    }
    const requestId = ++state.request;
    const button = $('run');
    button.disabled = true;
    button.textContent = 'Running…';
    try {
      const data = await api('/api/analyze', { template: template, seed: seed });
      if (requestId !== state.request) return;
      render(data.result);
      await refreshHistory(data.result.id);
    } catch (err) {
      if (requestId === state.request) showError('Analysis failed: ' + err.message);
    } finally {
      if (requestId === state.request) {
        button.disabled = false;
        button.textContent = 'Run analysis';
      }
    }
  }

  async function loadRun(rawId) {
    const id = Number(rawId);
    if (!Number.isInteger(id) || id < 1) return;
    const requestId = ++state.request;
    hideError();
    try {
      const data = await api('/api/runs/get', { run_id: id });
      if (requestId !== state.request) return;
      render(data.result);
      $('history').value = String(id);
    } catch (err) {
      if (requestId === state.request) showError('Could not load run #' + id + ': ' + err.message);
    }
  }

  function init() {
    populateLegend();
    $('run').addEventListener('click', runAnalysis);
    $('history').addEventListener('change', function (event) {
      if (event.target.value) loadRun(event.target.value);
    });
    $('seed').addEventListener('keydown', function (event) {
      if (event.key === 'Enter') runAnalysis();
    });
    refreshHistory();
    runAnalysis();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
