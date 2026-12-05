const language = document.documentElement.lang;
const english = language === 'en';
const list = document.querySelector('.book-list');
const tools = document.querySelector('.book-controls');
const query = document.getElementById('book-search');
const authors = document.getElementById('author-filter');
const periods = document.getElementById('period-filter');
const sorts = document.getElementById('book-sort');
const empty = document.querySelector('.empty-state');
const count = document.getElementById('results-count');
const collator = new Intl.Collator(language, { sensitivity: 'base' });
const formatCount = new Intl.NumberFormat(language);
const normalize = (text) => text.normalize('NFC').toLocaleLowerCase(language)
  .replace(/[’ʼ＇'`]/g, '').replace(/\s+/g, ' ').trim();

const records = [...list.children].map((item, index) => {
  const title = item.querySelector('h2').textContent.trim();
  const meta = item.querySelector('.book-meta');
  const author = meta.firstChild.textContent.trim();
  const year = Number(meta.querySelector('time').dateTime);
  return { item, title, author, year, index, decade: String(Math.floor(year / 10) * 10), words: normalize(title + ' ' + author + ' ' + year) };
});

for (const name of [...new Set(records.map((book) => book.author))].sort(collator.compare)) {
  authors.add(new Option(name, name));
}
for (const decade of [...new Set(records.map((book) => book.decade))].sort()) {
  periods.add(new Option(english ? decade + 's' : decade + '-ті', decade));
}

const comparisons = {
  added: (a, b) => b.index - a.index,
  oldest: (a, b) => a.year - b.year || collator.compare(a.title, b.title),
  newest: (a, b) => b.year - a.year || collator.compare(a.title, b.title),
  title: (a, b) => collator.compare(a.title, b.title),
};

function render(writeUrl = true) {
  const terms = normalize(query.value).split(' ').filter(Boolean);
  const fragment = document.createDocumentFragment();
  let visible = 0;
  for (const book of [...records].sort(comparisons[sorts.value])) {
    const matches = terms.every((term) => book.words.includes(term))
      && (!authors.value || authors.value === book.author)
      && (!periods.value || periods.value === book.decade);
    book.item.hidden = !matches;
    if (matches) visible += 1;
    fragment.append(book.item);
  }
  list.append(fragment);
  count.textContent = english
    ? `${formatCount.format(visible)} of ${formatCount.format(records.length)} books`
    : `${formatCount.format(visible)} із ${formatCount.format(records.length)} книжок`;
  empty.hidden = visible !== 0;
  if (writeUrl) {
    const url = new URL(location.href);
    for (const [key, value] of [['q', query.value], ['author', authors.value], ['decade', periods.value], ['sort', sorts.value === 'added' ? '' : sorts.value]]) {
      if (value) url.searchParams.set(key, value);
      else url.searchParams.delete(key);
    }
    history.replaceState(null, '', url);
  }
}

function readUrl() {
  const params = new URLSearchParams(location.search);
  query.value = params.get('q') || '';
  for (const [control, name, fallback] of [[authors, 'author', ''], [periods, 'decade', ''], [sorts, 'sort', 'added']]) {
    const saved = params.get(name);
    control.value = [...control.options].some((option) => option.value === saved) ? saved : fallback;
  }
  render(false);
}

function goToGuide() {
  if (location.hash === '#pipeline' || location.hash === '#guide-title') {
    location.replace(document.body.dataset.guide + location.hash);
  }
}

goToGuide();
window.addEventListener('hashchange', goToGuide);
window.addEventListener('popstate', readUrl);
query.addEventListener('input', () => render());
for (const control of [authors, periods, sorts]) control.addEventListener('change', () => render());
document.getElementById('clear-filters').addEventListener('click', () => {
  query.value = authors.value = periods.value = '';
  render();
  query.focus();
});
tools.hidden = false;
readUrl();
