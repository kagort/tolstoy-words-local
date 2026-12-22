(() => {
  const target = document.getElementById('archive-target');
  const toggle = () => { document.getElementById('archive-extras').hidden = target.value === 'dictionaries'; };
  target.addEventListener('change', toggle);
  toggle();
  const form = document.getElementById('archive-upload');
  const file = document.getElementById('archive-file');
  const review = document.getElementById('archive-review');
  const restore = document.getElementById('archive-restore');
  const preview = document.getElementById('archive-plan');
  const summary = document.getElementById('archive-summary');
  const token = form.elements.namedItem('token');
  const options = form.elements.namedItem('options');
  const labels = {name:'Правки имён', place:'География', epoch:'Эпохи', map:'Карты и закрепления', mention:'Разделённые упоминания'};
  let serial = 0;
  let choices = {};

  function line(parent, tag, value, className='') {
    const el = document.createElement(tag);
    el.textContent = value;
    el.className = className;
    parent.append(el);
    return el;
  }
  function check(parent, label, checked=false) {
    const row = line(parent, 'label', ' ' + label, 'check');
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = checked;
    row.prepend(box);
    return box;
  }
  function dropdown(parent, label, items, selected, empty='Пропустить') {
    const field = document.createElement('select');
    field.add(new Option(empty, ''));
    for (const item of items) field.add(new Option(item.name + ' · № ' + item.id, item.id));
    if (selected && items.some(item => item.id === selected)) field.value = selected;
    line(parent, 'label', label).append(field);
    return field;
  }
  function mapping(kind) {
    return Object.fromEntries([...review.querySelectorAll('[data-' + kind + ']')]
      .filter(el => el.value).map(el => [el.dataset[kind], Number(el.value)]));
  }
  function settings() {
    const sections = [...review.querySelectorAll('[data-section]:checked')].map(el => el.dataset.section);
    return {texts:mapping('text'), corpora:mapping('corpus'), sections, choices,
      confirm_changed:!!summary.querySelector('#confirm-edits:checked'),
      mode:summary.querySelector('#conflict-mode')?.value || 'keep',
      replace:[...summary.querySelectorAll('[data-replace]:checked')].map(el=>Number(el.dataset.replace))};
  }
  function update() {
    const opts = settings();
    const rules = opts.sections.length > 0;
    preview.hidden = !rules;
    preview.style.display = rules ? '' : 'none';
    preview.disabled = !Object.keys(opts.texts).length;
    options.value = rules ? JSON.stringify(opts) : '';
    const confirm = summary.querySelector('#confirm-edits');
    restore.disabled = rules ? (!token.value || (confirm && !confirm.checked)) :
      !review.querySelector('input[name=selected]:checked');
  }
  function invalidate() {
    serial++;
    token.value = '';
    summary.replaceChildren();
    update();
  }
  function showReview(result) {
    if (result.texts.length) line(review,'h3','Сопоставьте тексты');
    for (const doc of result.texts) {
      dropdown(review, doc.title + ' — ' + doc.status, result.targets, doc.default).dataset.text = doc.ref;
      if (doc.mentions) line(review,'p','Однозначных совпадений упоминаний — ' + doc.unique + ' из ' + doc.mentions + '.', 'help');
    }
    if (result.groups.length && result.texts.length) {
      line(review,'h3','Корпуса для правок');
      for (const c of result.groups) dropdown(review, c.name, result.corpora, c.default).dataset.corpus = c.ref;
      line(review,'p','В целевой корпус должны входить выбранные тексты. Остальные участники корпуса сохранят свои настройки.', 'help');
    }
    if (result.sections.length) {
      line(review,'h3','Разделы архива');
      for (const k of result.sections) check(review, labels[k], result.targets.length > 0).dataset.section = k;
    }
    if (result.dictionaries.length) line(review, 'h3', 'Словари');
    result.dictionaries.forEach((d, i) => {
      const input = check(review, d.name + ' (' + d.entries + ') · ' + d.scope +
        (d.missing ? ' · нет нужного корпуса' : d.copy ? ' · будет создана копия' : ''));
      input.name = 'selected';
      input.value = i;
      input.disabled = d.missing;
    });
  }
  function showPlan(plan) {
    token.value = plan.token;
    line(summary,'h3','Перед восстановлением');
    line(summary,'p','Новых правок — ' + (plan.counts.new || 0) + '. Совпадают — ' + (plan.counts.same || 0) +
      '. Конфликтов — ' + plan.conflicts.length + '. Будут пропущены — ' + plan.issues.length + '.');
    if (plan.examples.length) {
      const list = line(summary,'details','');
      line(list,'summary','Новые правки (до 30 примеров)');
      for (const item of plan.examples) line(list,'p',item,'small');
    }
    if (plan.changed.length) {
      check(summary,'Подтверждаю перенос в изменённые тексты — ' + plan.changed.join(', ')).id = 'confirm-edits';
    }
    if (plan.conflicts.length) {
      const mode = document.createElement('select');
      mode.id = 'conflict-mode';
      for (const [key,label] of [['keep','Сохранить текущие'],['replace','Применить из архива'],['manual','Выбрать отдельно']])
        mode.add(new Option(label,key));
      line(summary,'label','При конфликте').append(mode);
      const list = line(summary,'div','');
      plan.conflicts.forEach((item,i)=>{
        const row = line(list,'details','');
        line(row,'summary',item.title);
        line(row,'p','Сейчас — ' + item.current,'small');
        line(row,'p','В архиве — ' + item.incoming,'small');
        check(row,'Применить из архива').dataset.replace = i;
      });
      const toggleChoices = () => {
        for (const box of list.querySelectorAll('label')) box.style.display = mode.value === 'manual' ? '' : 'none';
        for (const row of list.querySelectorAll('details')) row.open = mode.value === 'manual';
      };
      mode.addEventListener('change', toggleChoices);
      toggleChoices();
    }
    if (plan.issues.length) {
      const list = line(summary,'details','');
      line(list,'summary','Пропуски и ручная привязка');
      for (const item of plan.issues) {
        line(list,'p',item.title + ' — ' + item.reason,'small');
        if (item.choices?.length) {
          const items = item.choices.map(c => ({id:c.id, name:c.label}));
          dropdown(list,'Упоминание в текущем тексте',items, choices[item.ref]).dataset.anchor = item.ref;
        }
      }
    }
    if (Object.keys(choices).length) {
      const reset = line(summary,'button','Сбросить ручные привязки','secondary small');
      reset.type = 'button';
      reset.onclick = () => { choices = {}; invalidate(); };
    }
  }
  async function request(action, parent, show) {
    const turn = ++serial;
    parent.textContent = 'Проверяем архив…';
    try {
      const response = await fetch('/settings-archive/' + action, {method:'POST', body:new FormData(form)});
      if (!response.ok) throw new Error();
      const result = await response.json();
      if (turn !== serial) return;
      parent.replaceChildren();
      if (result.error) parent.textContent = result.error;
      else show(result);
      update();
    } catch {
      if (turn === serial) parent.textContent = 'Не удалось проверить архив. Проверьте файл и повторите попытку.';
    }
  }
  review.addEventListener('change', e => {
    if (e.target.name === 'selected') return update();
    choices = {};
    invalidate();
  });
  summary.addEventListener('change', e => {
    if (e.target.dataset.anchor) {
      if (e.target.value) choices[e.target.dataset.anchor] = Number(e.target.value);
      else delete choices[e.target.dataset.anchor];
      token.value = '';
      preview.textContent = 'Проверить изменения повторно';
    }
    update();
  });
  file.addEventListener('change', () => {
    review.replaceChildren();
    choices = {};
    invalidate();
    if (file.files.length) request('review', review, showReview);
  });
  preview.addEventListener('click', () => {
    invalidate();
    request('plan',summary,showPlan);
  });
  form.addEventListener('submit', event => {
    update();
    if (restore.disabled) event.preventDefault();
  });
})();
