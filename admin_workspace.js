/* Progressive enhancement: keep the original named form fields authoritative. */
(() => {
  function element(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }
  function button(text, action, className = 'workspace-button') {
    const node = element('button', className, text);
    node.type = 'button';
    node.addEventListener('click', action);
    return node;
  }
  function createSections(pane, title, description, groups) {
    pane.classList.add('workspace-pane');
    const head = element('div', 'workspace-heading');
    head.append(element('h2', '', title), element('p', '', description));
    const navigation = element('nav', 'workspace-sections');
    navigation.setAttribute('aria-label', title + '分区');
    const body = element('div', 'workspace-body');
    const sections = [];
    for (const group of groups) {
      const section = element('section', 'workspace-section');
      section.id = pane.id + '-' + group.id;
      section.setAttribute('aria-label', group.title);
      section.hidden = true;
      for (const card of group.cards.filter(Boolean)) section.append(card);
      const tab = button(group.title, () => select(section, tab));
      tab.setAttribute('aria-controls', section.id);
      tab.setAttribute('aria-pressed', 'false');
      navigation.append(tab); body.append(section); sections.push([section, tab]);
      section._activate = () => select(section, tab);
    }
    function select(section, tab) {
      for (const [view, link] of sections) {
        view.hidden = view !== section;
        link.setAttribute('aria-pressed', String(link === tab));
      }
    }
    // Cards are already moved. Remove only their now-empty layout wrappers.
    for (const child of [...pane.children]) {
      if (child.matches('.grid-2, .grid-3') && !child.children.length) child.remove();
    }
    pane.prepend(head, navigation, body);
    if (sections.length) select(...sections[0]);
    return body;
  }
  function createWordEditor(textarea, label, changed) {
    const card = textarea.closest('.el-card');
    card.classList.add('word-library-card');
    const host = textarea.parentElement;
    const tools = element('div', 'word-toolbar');
    const search = element('input', 'el-input word-search');
    search.type = 'search'; search.placeholder = '搜索当前词库';
    search.setAttribute('aria-label', '搜索' + label);
    const count = element('span', 'word-count');
    count.setAttribute('aria-live', 'polite');
    tools.append(search, count);
    const addRow = element('div', 'word-add');
    const input = element('input', 'el-input');
    input.placeholder = '输入一条词或短语';
    input.setAttribute('aria-label', '添加到' + label);
    const feedback = element('p', 'word-feedback');
    feedback.setAttribute('role', 'status');
    const list = element('ul', 'word-list'); list.setAttribute('aria-label', label + '词条');
    const pager = element('div', 'word-pager');
    const pageInfo = element('span', '');
    let page = 0, undoValue = null, writing = false;
    const pageSize = 30;
    function entries() {
      return textarea.value.split('\n').map((word, index) => ({word: word.trim(), index}))
        .filter(item => item.word);
    }
    function update(value) {
      textarea.value = value;
      writing = true;
      try { textarea.dispatchEvent(new Event('input', {bubbles: true})); }
      finally { writing = false; }
    }
    function add() {
      const word = input.value.trim();
      if (!word || /[\r\n]/.test(word)) { feedback.textContent = '请输入一条完整词或短语。'; return; }
      if (textarea.name === 'keywords' && Array.from(word).length < 2) {
        feedback.textContent = '广告词至少需要两个字符，短词容易误伤。'; return;
      }
      if (entries().some(item => item.word === word)) { feedback.textContent = '该词已在当前词库中。'; return; }
      undoValue = textarea.value;
      update(textarea.value + (textarea.value && !textarea.value.endsWith('\n') ? '\n' : '') + word);
      input.value = ''; search.value = ''; page = Math.max(0, Math.ceil(entries().length / pageSize) - 1);
      feedback.textContent = '已添加到本页草稿，点击底部“保存配置”后生效。'; render();
    }
    addRow.append(input, button('添加词条', add, 'el-btn el-btn--primary'));
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter' && !event.isComposing) { event.preventDefault(); add(); }
    });
    const previous = button('上一页', () => { page--; render(); });
    const next = button('下一页', () => { page++; render(); });
    const undo = button('撤销上次增删', () => {
      if (undoValue !== null) { const value = undoValue; undoValue = null; update(value); }
      feedback.textContent = '已撤销上次增删，仍需保存配置。'; render();
    });
    pager.append(previous, pageInfo, next, undo);
    const bulk = element('details', 'word-bulk');
    bulk.append(element('summary', '', '批量编辑 / 粘贴词库'));
    const note = element('p', 'desc', '每行一条。此处与上方列表同步；搜索不会删除其他词条。清空后保存会清空整个词库。');
    textarea.setAttribute('aria-label', label + '批量编辑');
    bulk.append(note, textarea);
    host.append(tools, addRow, feedback, list, pager, bulk);
    function render() {
      const all = entries();
      const query = search.value.trim().toLocaleLowerCase();
      const filtered = all.filter(item => item.word.toLocaleLowerCase().includes(query));
      const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
      page = Math.min(Math.max(0, page), pages - 1);
      list.replaceChildren();
      count.textContent = query ? `匹配 ${filtered.length} / 共 ${all.length} 条` : `共 ${all.length} 条`;
      changed(all.length);
      for (const item of filtered.slice(page * pageSize, (page + 1) * pageSize)) {
        const row = element('li', 'word-row');
        const word = element('span', 'word-text', item.word);
        const remove = button('移除', () => {
          undoValue = textarea.value;
          const lines = textarea.value.split('\n'); lines.splice(item.index, 1);
          update(lines.join('\n'));
          feedback.textContent = '已从草稿移除，保存后生效；也可以撤销。';
        }, 'workspace-button word-remove');
        remove.setAttribute('aria-label', '移除词条：' + item.word);
        row.append(word, remove); list.append(row);
      }
      if (!filtered.length) list.append(element('li', 'workspace-empty', query ? '没有匹配的词条，试试其他关键词。' : '此词库还没有词条，可在上方添加。'));
      previous.disabled = page === 0; next.disabled = page >= pages - 1; undo.disabled = undoValue === null;
      pageInfo.textContent = `${page + 1} / ${pages} 页`;
    }
    textarea.addEventListener('input', () => {
      if (!writing) undoValue = null;
      render();
    });
    search.addEventListener('input', () => { page = 0; render(); });
    textarea._locateWord = word => {
      const found = entries().find(item => item.word === word);
      if (!found) return null;
      search.value = word; page = 0; render();
      return [...list.children].find(row => row.querySelector('.word-text')?.textContent === word);
    };
    render();
  }
  function initializeLearningFilters() {
    const tbody = document.getElementById('learning-log-body');
    const toolbar = element('div', 'learning-filter-bar');
    const query = element('input', 'el-input');
    query.type = 'search'; query.placeholder = '搜索词条或来源';
    query.setAttribute('aria-label', '搜索沉淀记录');
    function select(label, options) {
      const control = element('select', 'el-select');
      control.setAttribute('aria-label', label);
      options.forEach(([value, text]) => {
        const option = element('option', '', text); option.value = value; control.append(option);
      });
      return control;
    }
    const kind = select('沉淀类型', [['', '全部类型'], ['phrase', '自进化短语'], ['ad_keyword', '广告秒封词'], ['name', '昵称词'], ['bio', '简介词']]);
    const state = select('沉淀状态', [['', '全部状态'], ['true', '已入库'], ['false', '待晋升']]);
    const count = element('span', 'word-count'); count.setAttribute('role', 'status');
    toolbar.append(query, kind, state, count);
    tbody.closest('.table-responsive').before(toolbar);
    const pager = element('div', 'word-pager');
    let page = 0;
    const pageInfo = element('span', '');
    const prev = button('上一页', () => { page--; render(); });
    const next = button('下一页', () => { page++; render(); });
    pager.append(prev, pageInfo, next); tbody.closest('.table-responsive').after(pager);
    const empty = element('p', 'workspace-empty', '没有匹配的沉淀记录。');
    empty.hidden = true; pager.before(empty);
    function render() {
      const rows = [...tbody.querySelectorAll('tr[data-learning-kind]')];
      const search = query.value.trim().toLocaleLowerCase();
      const matched = rows.filter(row => (!kind.value || row.dataset.learningKind === kind.value) &&
        (!state.value || row.dataset.learningPromoted === state.value) && row.textContent.toLocaleLowerCase().includes(search));
      const pages = Math.max(1, Math.ceil(matched.length / 20));
      page = Math.min(Math.max(page, 0), pages - 1);
      const visible = new Set(matched.slice(page * 20, (page + 1) * 20));
      rows.forEach(row => { row.hidden = !visible.has(row); });
      count.textContent = `匹配 ${matched.length} / 共 ${rows.length} 条`;
      prev.disabled = page === 0; next.disabled = page === pages - 1;
      pageInfo.textContent = `${page + 1} / ${pages} 页`;
      empty.hidden = !rows.length || matched.length > 0;
    }
    for (const control of [query, kind, state]) control.addEventListener('input', () => { page = 0; render(); });
    new MutationObserver(render).observe(tbody, {childList: true}); render();
    tbody._locateLearning = target => {
      query.value = ''; kind.value = ''; state.value = '';
      const rows = [...tbody.querySelectorAll('tr[data-learning-kind]')];
      const row = rows.find(row => row.dataset.learningKind === target.kind && row.cells[2]?.textContent === target.word);
      if (!row) return null;
      page = Math.floor(rows.indexOf(row) / 20); render(); return row;
    };
  }
  function initialize() {
    const pane = document.getElementById('pane-keywords');
    const settings = document.getElementById('pane-settings');
    if (!pane || !settings) return;
    const sourceFields = ['keywords', 'phrases', 'whitelist_keywords', 'name_keywords', 'bio_keywords'];
    const labels = ['广告拦截词', '自进化短语', '免审词', '昵称词', '简介词'];
    const fields = sourceFields.map(name => pane.querySelector(`textarea[name="${name}"]`));
    // Keep the plain server-rendered forms usable if the expected structure is absent.
    if (fields.some(field => !field)) return;
    const libraryCards = fields.map(field => field.closest('.el-card'));
    const extraCards = [...pane.querySelectorAll(':scope > .el-card')];
    createSections(pane, '词库工作台', '先选择词库或管理分区。词条编辑为本页草稿，保存配置后生效；沉淀与名单操作按各自按钮即时保存。', [
      {id: 'libraries', title: '正式词库', cards: libraryCards},
      {id: 'learning', title: '自动沉淀', cards: [pane.querySelector('#learning-log-body').closest('.el-card')]},
      {id: 'access', title: '免审与表情', cards: [pane.querySelector('#fast-track-body').closest('.el-card'), pane.querySelector('#emoji-block-body').closest('.el-card')]},
      {id: 'rules', title: '规则与提示词', cards: extraCards.filter(card => card.querySelector('#ad_rules_text, #policy_bot_checks, #promo_links'))},
    ]);
    const libraries = document.getElementById('pane-keywords-libraries');
    const libraryNav = element('nav', 'library-nav'); libraryNav.setAttribute('aria-label', '选择正式词库');
    libraries.prepend(libraryNav);
    const tabs = libraryCards.map((card, index) => {
      const tab = button(labels[index], () => selectLibrary(index));
      card.id = 'library-editor-' + sourceFields[index];
      tab.setAttribute('aria-controls', card.id); tab.setAttribute('aria-pressed', 'false');
      libraryNav.append(tab); return tab;
    });
    function selectLibrary(selected) {
      libraryCards.forEach((card, index) => {
        card.hidden = index !== selected;
        tabs[index].setAttribute('aria-pressed', String(index === selected));
      });
    }
    fields.forEach((field, index) => createWordEditor(field, labels[index], count => {
      tabs[index].textContent = `${labels[index]} · ${count}`;
      const badge = libraryCards[index].querySelector(':scope > .el-card-header > .el-tag');
      if (badge) badge.textContent = count + ' 条（当前编辑）';
    }));
    selectLibrary(0);
    initializeLearningFilters();
    const ruleSection = document.getElementById('pane-keywords-rules');
    const ruleCards = [...ruleSection.querySelectorAll(':scope > .el-card')];
    const ruleNav = element('nav', 'library-nav'); ruleNav.setAttribute('aria-label', '规则编辑分区');
    const ruleTabs = ruleCards.map((card, index) => {
      card.id = 'rule-editor-' + index;
      const tab = button(['文本检测规则', '组合规则与 AI 提示词', '通知按钮'][index], () => {
        ruleCards.forEach((view, i) => {
          view.hidden = i !== index;
          ruleTabs[i].setAttribute('aria-pressed', String(i === index));
        });
      });
      card.hidden = index !== 0; tab.setAttribute('aria-pressed', String(index === 0));
      tab.setAttribute('aria-controls', card.id); ruleNav.append(tab); return tab;
    });
    ruleSection.prepend(ruleNav);
    const policyCard = document.getElementById('policy_bot_checks').closest('.el-card');
    const policyFields = [...policyCard.querySelectorAll('.policy-field')];
    if (policyFields.length > 1) {
      const label = element('label', 'policy-selector-label', '选择要编辑的策略');
      const select = element('select', 'el-select'); select.id = 'workspace-policy-selector';
      label.htmlFor = select.id;
      policyFields.forEach((field, index) => {
        const option = element('option', '', field.querySelector('label').childNodes[0].textContent.trim());
        option.value = String(index); select.append(option); field.hidden = index !== 0;
      });
      select.addEventListener('change', () => policyFields.forEach((field, index) => { field.hidden = index !== Number(select.value); }));
      policyCard.querySelector('.el-card-body > .desc').after(label, select);
    }
    const settingCards = [...settings.querySelectorAll(':scope > .grid-2 > .el-card')];
    if (settingCards.length === 4) createSections(settings, '风控设置', '按功能直接进入设置，不再逐个展开抽屉。服务商按钮即时保存；普通配置使用底部保存。', [
      {id: 'ai', title: 'AI 服务商', cards: [settingCards[0]]},
      {id: 'forwarding', title: '转发策略', cards: [settingCards[1]]},
      {id: 'limits', title: '时限与存证', cards: [settingCards[3]]},
      {id: 'security', title: '账号与安全', cards: [settingCards[2]]},
    ]);
    for (const section of document.querySelectorAll('.workspace-section')) {
      for (const card of section.querySelectorAll('.el-card')) card.classList.add('workspace-card');
    }
    // Accessible mobile table cards with explicit labels; leave other tables untouched.
    for (const id of ['learning-log-body', 'fast-track-body', 'emoji-block-body']) {
      const table = document.getElementById(id).closest('table');
      table.classList.add('workspace-table');
      const headings = [...table.querySelectorAll('th')].map(th => th.textContent);
      const labelCells = () => table.querySelectorAll('tbody tr').forEach(row => {
        if (row.children.length !== headings.length) return;
        [...row.children].forEach((cell, index) => cell.dataset.label = headings[index]);
      });
      new MutationObserver(labelCells).observe(table.querySelector('tbody'), {childList: true, subtree: true});
      labelCells();
    }
    const form = document.getElementById('mainForm');
    const initial = [...form.querySelectorAll('[name]')].map(field => [field, field.value]);
    const status = element('span', 'workspace-draft-state', '配置未修改');
    status.setAttribute('role', 'status');
    const bar = document.querySelector('.float-save-bar');
    bar.firstElementChild.replaceChildren(status, element('span', 'workspace-save-note', ' 普通配置保存后生效，切换分区不会丢失草稿。'));
    function updateDirty() {
      const dirty = initial.some(([field, value]) => field.value !== value);
      status.textContent = dirty ? '有未保存的配置' : '配置未修改';
      status.classList.toggle('is-dirty', dirty);
    }
    form.addEventListener('input', updateDirty); form.addEventListener('change', updateDirty);
    form.addEventListener('keydown', event => {
      if (event.key === 'Enter' && event.target.matches('input[type="search"]')) event.preventDefault();
    });
    window.adminWorkspaceNavigate = async target => {
      const activate = id => {
        const section = document.getElementById(id);
        if (!section?._activate) throw Error('定位分区不存在，请刷新后重试');
        section._activate();
      };
      if (target.type === 'word') {
        switchTab('keywords'); activate('pane-keywords-libraries');
        const index = sourceFields.indexOf(target.field);
        if (index < 0) return null;
        selectLibrary(index); return fields[index]._locateWord(target.word);
      }
      if (['learning', 'fast', 'emoji', 'trusted'].includes(target.type)) {
        switchTab('keywords');
        activate(target.type === 'learning' ? 'pane-keywords-learning' : 'pane-keywords-access');
        if (target.type === 'learning') {
          await fetchLearningLog();
          return document.getElementById('learning-log-body')._locateLearning(target);
        }
        if (target.type === 'trusted') {
          let panel = document.getElementById('search-trusted-detail');
          if (!panel) {
            panel = element('div', 'el-card'); panel.id = 'search-trusted-detail';
            panel.append(element('div', 'el-card-body'));
            document.getElementById('pane-keywords-access').prepend(panel);
          }
          panel.firstElementChild.textContent = '全局信任账号：' + target.uid + '。仅免审核，不授予管理员权限。此处为只读定位。';
          return panel;
        }
        await (target.type === 'fast' ? fetchFastTrack() : fetchEmojiBlock());
        return [...document.querySelectorAll(target.type === 'fast' ? '#fast-track-body tr' : '#emoji-block-body tr')]
          .find(row => row.cells[0]?.textContent === target.uid);
      }
      if (['policy', 'rule', 'promo'].includes(target.type)) {
        switchTab('keywords'); activate('pane-keywords-rules');
        const node = document.getElementById(target.field);
        if (!node) return null;
        const card = node.closest('.el-card');
        const index = ruleCards.indexOf(card); if (index < 0) return null;
        ruleTabs[index].click();
        if (target.type === 'policy') {
          const index = policyFields.findIndex(field => field.contains(node));
          const picker = document.getElementById('workspace-policy-selector');
          if (index >= 0 && picker) { picker.value = String(index); picker.dispatchEvent(new Event('change')); }
        }
        return node;
      }
      if (target.type === 'setting' || target.type === 'provider') {
        switchTab('settings'); activate('pane-settings-' + (target.section || 'ai'));
        if (target.type === 'provider') {
          // Do not replace partially edited provider fields as a side effect of search.
          const current = document.getElementById('cur_provider_id').value;
          if (current !== target.uid) {
            const editor = document.getElementById('cur_provider_id').parentElement;
            if (editor.dataset.userEdited === 'true') throw Error('服务商有未保存编辑：已打开AI分区，请先处理草稿再切换服务商');
            return window.locateAdminProvider(target.uid);
          }
          return document.getElementById('cur_provider_title');
        }
        const map = {allow_member_forwards: 'inp_allow_member_forwards', block_non_member_forwards: 'inp_block_non_member_forwards', delete_forwards: 'inp_delete_forwards', check_avatar: 'inp_check_avatar'};
        if (map[target.field]) {
          return [...document.querySelectorAll('#pane-settings select[onchange]')].find(el => el.getAttribute('onchange').includes(map[target.field]));
        }
        return [...form.querySelectorAll('[name]')].find(el => el.name === target.field) || null;
      }
      return null;
    };
    const providerEditor = document.getElementById('cur_provider_id').parentElement;
    providerEditor.addEventListener('input', () => { providerEditor.dataset.userEdited = 'true'; });
    // The drawer remains native to this app, with a bounded horizontal gesture.
    const sidebar = document.querySelector('.sidebar');
    const menu = document.querySelector('.mobile-menu-btn');
    sidebar.id = 'workspace-sidebar';
    menu.setAttribute('aria-controls', sidebar.id);
    const syncDrawer = () => menu.setAttribute('aria-expanded', String(sidebar.classList.contains('open')));
    new MutationObserver(syncDrawer).observe(sidebar, {attributes: true, attributeFilter: ['class']});
    syncDrawer();
    let touchStart = null;
    document.addEventListener('touchstart', event => {
      const point = event.touches[0];
      touchStart = point && {x: point.clientX, y: point.clientY,
        inDrawer: sidebar.contains(event.target), fromEdge: point.clientX < 24};
    }, {passive: true});
    document.addEventListener('touchend', event => {
      if (!touchStart || !matchMedia('(max-width: 768px)').matches) return;
      const point = event.changedTouches[0];
      const start = touchStart; touchStart = null;
      if (!point || Math.abs(point.clientY - start.y) > 60) return;
      const dx = point.clientX - start.x;
      if (start.inDrawer && dx < -80) closeMobileSidebar();
      else if (start.fromEdge && dx > 80 && !sidebar.classList.contains('open')) toggleMobileSidebar();
    }, {passive: true});
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && sidebar.classList.contains('open')) {
        closeMobileSidebar(); menu.focus();
      }
    });
  }
  document.addEventListener('DOMContentLoaded', initialize);
})();
