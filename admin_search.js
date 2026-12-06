/* Admin-only search UI. No values are persisted; navigation never submits forms. */
(() => {
  const node = (tag, text, className) => {
    const el = document.createElement(tag);
    if (text != null) el.textContent = text;
    if (className) el.className = className;
    return el;
  };
  function init() {
    const trigger = node('button', '搜索全部信息  Ctrl K', 'admin-search-trigger');
    trigger.type = 'button'; trigger.setAttribute('aria-label', '全局搜索');
    document.querySelector('.top-navbar').append(trigger);
    const dialog = node('section', null, 'admin-search-dialog');
    dialog.setAttribute('aria-label', '全局搜索');
    dialog.setAttribute('role', 'search');
    const header = node('div', null, 'admin-search-header');
    const input = node('input'); input.type = 'search'; input.placeholder = '关键词、用户ID、群ID、消息ID…';
    input.setAttribute('aria-label', '搜索全部信息'); input.maxLength = 100;
    const close = node('button', '关闭'); close.type = 'button';
    close.addEventListener('click', () => dismiss()); header.append(input, close);
    const filters = node('div', null, 'admin-search-filters');
    const category = node('select'); category.setAttribute('aria-label', '搜索范围');
    const labels = {all: '全部模块', keywords: '词库', learning: '自动沉淀', people: '名单与人员', groups: '群组', settings: '设置与规则', logs: '保留日志', features: '功能入口'};
    for (const [value, label] of Object.entries(labels)) { const option = node('option', label); option.value = value; category.append(option); }
    const status = node('p', '搜索已保存的后台数据与功能；不含未保存草稿及凭据。'); status.setAttribute('role', 'status');
    filters.append(category, status);
    const results = node('div', null, 'admin-search-results');
    const scope = node('p', '', 'admin-search-scope');
    const pager = node('div', null, 'admin-search-pager');
    const prev = node('button', '上一页'); prev.type = 'button';
    const next = node('button', '下一页'); next.type = 'button';
    const pageLabel = node('span'); pager.append(prev, pageLabel, next); pager.hidden = true;
    dialog.append(header, filters, results, pager, scope); document.querySelector('.content-area').prepend(dialog);
    results.hidden = true; filters.hidden = true; scope.hidden = true;
    let offset = 0, serial = 0, controller, timer;
    const open = () => {
      filters.hidden = false; results.hidden = false; scope.hidden = false;
      dialog.scrollIntoView({block: 'start'}); input.focus();
    };
    function dismiss(navigating = false) {
      clearTimeout(timer); controller?.abort(); serial++;
      filters.hidden = true; results.hidden = true; scope.hidden = true; pager.hidden = true;
      if (!navigating) input.focus();
    }
    close.textContent = '收起结果';
    trigger.addEventListener('click', open);
    document.addEventListener('keydown', event => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') { event.preventDefault(); open(); }
    });
    dialog.addEventListener('keydown', event => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); dismiss(); }
    });
    input.addEventListener('focus', () => { filters.hidden = false; });
    function marked(text) {
      const fragment = document.createDocumentFragment();
      const value = String(text || '');
      const normalized = value => value.normalize('NFKC').toLocaleLowerCase().replace(/ß/g, 'ss').replace(/ς/g, 'σ');
      const terms = normalized(input.value.trim()).split(/\s+/).filter(Boolean);
      let lower = ''; const positions = []; let sourceIndex = 0;
      for (const character of value) {
        const folded = normalized(character);
        for (let index = 0; index < folded.length; index++) positions.push([sourceIndex, sourceIndex + character.length]);
        lower += folded; sourceIndex += character.length;
      }
      let cursor = 0;
      while (cursor < value.length) {
        const normalizedCursor = positions.findIndex(([start]) => start >= cursor);
        const matches = terms.map(term => [lower.indexOf(term, normalizedCursor), term.length]).filter(([position]) => position >= normalizedCursor && position >= 0);
        if (!matches.length) { fragment.append(document.createTextNode(value.slice(cursor))); break; }
        matches.sort((a, b) => a[0] - b[0]); const [at, length] = matches[0];
        const start = positions[at][0], end = positions[at + length - 1][1];
        fragment.append(document.createTextNode(value.slice(cursor, start)), node('mark', value.slice(start, end)));
        cursor = end;
      }
      return fragment;
    }
    async function request(url) {
      const response = await fetch(url, {cache: 'no-store', signal: controller.signal});
      if (!response.ok) throw Error(response.status === 404 ? '目标已删除或日志已轮转，请重新搜索' : response.status === 401 ? '登录已过期，请重新登录；先保留未保存的编辑' : '搜索暂不可用，请稍后重试');
      const data = await response.json(); if (!data.ok) throw Error('搜索未完成'); return data;
    }
    async function search() {
      controller?.abort(); controller = new AbortController(); const sequence = ++serial;
      const q = input.value.trim(); results.replaceChildren(); scope.textContent = ''; pager.hidden = true;
      if (!q) { status.textContent = '搜索已保存的后台数据与功能；不含未保存草稿及凭据。'; return; }
      filters.hidden = false; results.hidden = false; scope.hidden = false;
      status.textContent = '正在搜索…';
      try {
        const data = await request('/api/admin/search?' + new URLSearchParams({q, category: category.value, offset}));
        if (sequence !== serial) return;
        status.textContent = `找到 ${data.total} 项 · ` + Object.entries(data.counts || {}).filter(([, count]) => count).map(([key, count]) => `${labels[key] || key} ${count}`).join(' / ');
        const groups = new Map();
        for (const result of data.results) {
          if (!groups.has(result.category)) {
            const group = node('section'); group.append(node('h3', (labels[result.category] || result.category) + ' · ' + (data.counts[result.category] || 0)));
            groups.set(result.category, group); results.append(group);
          }
          const button = node('button', null, 'admin-search-result'); button.type = 'button';
          const title = node('strong'); title.append(marked(result.title));
          const path = node('span', result.path, 'admin-search-path');
          const snippet = node('span', null, 'admin-search-snippet'); snippet.append(marked(result.snippet));
          button.append(title, path, snippet, node('span', '点击定位 →', 'admin-search-path'));
          button.addEventListener('click', () => navigate(result.id)); groups.get(result.category).append(button);
        }
        if (!data.total) results.append(node('p', '当前可搜索范围内没有匹配，不代表历史从未发生。', 'workspace-empty'));
        const log = data.log_scope || {};
        scope.textContent = '检索已保存数据，不包含未保存草稿。' + (log.note || '日志范围待确认') + (log.from ? ` 范围：${log.from}—${log.to}，${log.records}条。` : ' 暂无保留日志。') +
          (log.truncated ? ' 部分文件超出窗口，仅检索尾部。' : '') + (log.unreadable ? ' 部分日志读取失败，结果不完整。' : '');
        pager.hidden = data.total <= 20; prev.disabled = offset === 0; next.disabled = offset + 20 >= data.total;
        pageLabel.textContent = `${Math.floor(offset / 20) + 1} / ${Math.max(1, Math.ceil(data.total / 20))}`;
      } catch (error) { if (sequence === serial && error.name !== 'AbortError') status.textContent = error.message; }
    }
    async function navigate(id) {
      controller?.abort(); controller = new AbortController(); const sequence = ++serial;
      status.textContent = '核对目标并定位…';
      try {
        const data = await request('/api/admin/search?' + new URLSearchParams({id}));
        if (sequence !== serial) return;
        const entry = data.result, target = entry.target;
        let focus;
        if (target.type === 'trace') {
          focus = await window.openAdminTrace(target.uid);
        } else if (target.type === 'feature') {
          switchTab(target.pane); focus = document.getElementById('pane-' + target.pane);
        } else if (['ban', 'god'].includes(target.type)) {
          switchTab(target.pane); focus = window.locateAdminListRecord(target.type, target.uid);
        } else if (target.type === 'group') {
          switchTab('overview');
          focus = [...document.querySelectorAll('#pane-overview tr')].find(row => [...row.querySelectorAll('code')].some(code => code.textContent === target.uid));
        } else if (target.type === 'log') {
          switchTab('logs');
          let panel = document.getElementById('admin-search-log-detail');
          if (!panel) { panel = node('section', null, 'el-card'); panel.id = 'admin-search-log-detail'; document.getElementById('pane-logs').prepend(panel); }
          panel.replaceChildren(node('h3', entry.title), node('p', entry.path + ' · 只读保留日志匹配片段，不创建处罚记录'), node('pre', entry.snippet));
          focus = panel;
        } else focus = await window.adminWorkspaceNavigate(target);
        if (!focus) throw Error('目标在当前页面已不可用或草稿中已删除；保留草稿，请重新搜索或刷新后查看');
        dismiss(true);
        document.querySelectorAll('.admin-search-highlight').forEach(el => el.classList.remove('admin-search-highlight'));
        void focus.offsetWidth;
        focus.classList.add('admin-search-highlight');
        focus.scrollIntoView({block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'});
        if (!focus.hasAttribute('tabindex') && !focus.matches('input,select,textarea,button,a')) focus.tabIndex = -1;
        focus.focus({preventScroll: true});
        setTimeout(() => focus.classList.remove('admin-search-highlight'), 4000);
      } catch (error) { if (error.name !== 'AbortError') status.textContent = error.message; }
    }
    input.addEventListener('input', () => { clearTimeout(timer); controller?.abort(); serial++; offset = 0; timer = setTimeout(search, 280); });
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter') { event.preventDefault(); clearTimeout(timer); search(); }
      if (event.key === 'ArrowDown') { event.preventDefault(); results.querySelector('button')?.focus(); }
    });
    results.addEventListener('keydown', event => {
      const items = [...results.querySelectorAll('button')], index = items.indexOf(document.activeElement);
      if (['ArrowDown', 'ArrowUp'].includes(event.key)) {
        event.preventDefault(); items[(index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length]?.focus();
      }
    });
    category.addEventListener('change', () => { offset = 0; search(); });
    prev.addEventListener('click', () => { offset = Math.max(0, offset - 20); search(); });
    next.addEventListener('click', () => { offset += 20; search(); });
  }
  document.addEventListener('DOMContentLoaded', init);
})();
