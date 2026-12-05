import './vendor/foliate/view.js';

const params = new URLSearchParams(location.search);
const english = params.get('lang') === 'en';
const slug = params.get('book') || '';
const atom = 'http://www.w3.org/2005/Atom';
const acquisition = 'http://opds-spec.org/acquisition/open-access';
const text = english ? {
  library: 'Ukrainian Library', back: 'Back to catalog', title: 'Read an excerpt', excerpt: 'Excerpt',
  loading: 'Loading the excerpt…', missing: 'This book could not be found.',
  fail: 'The excerpt could not be opened. You can download the full edition below.',
  unavailable: 'The catalog could not be loaded. You can return to the library to download a book.',
  size: 'Text size', progress: 'Reading progress', previous: 'Previous page', next: 'Next page',
  downloads: 'Full edition', edition: 'Edition details',
  formats: ['EPUB', 'FB2', 'Facsimile EPUB'],
} : {
  library: 'Українська бібліотека', back: 'До каталогу', title: 'Читати уривок', excerpt: 'Уривок',
  loading: 'Завантажуємо уривок…', missing: 'Книжку не знайдено.',
  fail: 'Не вдалося відкрити уривок. Повне видання доступне для завантаження.',
  unavailable: 'Не вдалося завантажити каталог. Поверніться до бібліотеки, щоб завантажити книжку.',
  size: 'Розмір тексту', progress: 'Прогрес читання', previous: 'Попередня', next: 'Наступна',
  downloads: 'Повне видання', edition: 'Відомості про видання',
  formats: ['EPUB', 'FB2', 'Факсиміле EPUB'],
};
const get = (id) => document.getElementById(id);
const title = get('reader-title');
const message = get('reader-message');
const previous = get('previous-page');
const next = get('next-page');
const progress = get('reading-progress');
const size = get('text-size');

document.documentElement.lang = english ? 'en' : 'uk';
document.title = text.title + ' · ' + text.library;
get('library-name').textContent = text.library;
const back = get('back-link');
back.textContent = text.back;
back.href = (english ? './en.html' : './') + '#books';
document.querySelector('.brand').href = english ? './en.html' : './';
get('size-label').textContent = text.size;
title.textContent = text.title;
message.textContent = text.loading;
previous.textContent = text.previous;
next.textContent = text.next;
progress.setAttribute('aria-label', text.progress);
get('downloads-label').textContent = text.downloads;
get('reader-edition').textContent = text.edition;

function permittedRelease(url) {
  const link = new URL(url);
  return link.origin === 'https://github.com' && /^\/vegasq\/bucket\/releases\//i.test(link.pathname);
}

async function getEntry() {
  if (!/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(slug)) return;
  const response = await fetch('./opds.xml');
  if (!response.ok) throw new Error('Catalog HTTP ' + response.status);
  const catalog = new DOMParser().parseFromString(await response.text(), 'application/xml');
  if (catalog.querySelector('parsererror')) throw new Error('Invalid OPDS XML');
  return [...catalog.getElementsByTagNameNS(atom, 'entry')].find((entry) => {
    const edition = entryLink(entry, 'alternate');
    return edition && permittedRelease(edition) && new URL(edition).pathname.endsWith('/tag/' + slug);
  });
}

function entryLinks(entry, relation) {
  return [...entry.getElementsByTagNameNS(atom, 'link')]
    .filter((item) => item.getAttribute('rel') === relation);
}

function entryLink(entry, relation) {
  return entryLinks(entry, relation)[0]?.getAttribute('href');
}

function showMetadata(entry) {
  const name = entry.getElementsByTagNameNS(atom, 'title')[0].textContent;
  const author = entry.getElementsByTagNameNS(atom, 'name')[0].textContent;
  const year = entry.getElementsByTagNameNS('http://purl.org/dc/terms/', 'issued')[0]?.textContent;
  title.textContent = name;
  document.title = name + ' · ' + text.library;
  get('reader-meta').textContent = [author, year, text.excerpt].filter(Boolean).join(' · ');
  get('reader-cover').src = './covers/' + slug + '.jpg';
  get('reader-edition').href = entryLink(entry, 'alternate');
  entryLinks(entry, acquisition).forEach((link, index) => {
    const url = link.getAttribute('href');
    if (!permittedRelease(url)) return;
    const item = document.createElement('li');
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.textContent = text.formats[index] || link.getAttribute('title');
    item.append(anchor);
    get('reader-downloads').append(item);
  });
  document.querySelector('.reader-aside').hidden = false;
}

async function openExcerpt() {
  const entry = await getEntry();
  if (!entry) {
    message.textContent = text.missing;
    return;
  }
  showMetadata(entry);
  const response = await fetch('./previews/' + slug + '.epub');
  if (!response.ok) throw new Error('Excerpt HTTP ' + response.status);
  const file = new File([await response.blob()], slug + '.epub', { type: 'application/epub+zip' });
  const reader = document.createElement('foliate-view');
  reader.setAttribute('aria-label', title.textContent);
  get('reading-area').append(reader);
  try {
    await reader.open(file);
    reader.renderer.setAttribute('max-column-count', '1');
    reader.renderer.setAttribute('margin', '16px');
    reader.addEventListener('relocate', (event) => {
      const { fraction } = event.detail;
      const paginator = reader.renderer;
      progress.value = Math.min(100, Math.round((fraction || 0) * 100));
      previous.disabled = !!paginator.atStart;
      next.disabled = !!paginator.atEnd;
    });
    const turn = (event) => {
      if (event.altKey || event.ctrlKey || event.metaKey || /^(INPUT|SELECT|BUTTON|TEXTAREA)$/.test(event.target.tagName)) return;
      if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
        event.preventDefault();
        if (event.key === 'ArrowLeft') reader.prev();
        else reader.next();
      }
    };
    reader.addEventListener('load', ({ detail }) => detail.doc.addEventListener('keydown', turn));
    await reader.init({ showTextStart: true });
    message.hidden = true;
    previous.disabled = !!reader.renderer.atStart;
    next.disabled = !!reader.renderer.atEnd;
    size.disabled = false;
    previous.addEventListener('click', () => reader.prev());
    next.addEventListener('click', () => reader.next());
    size.addEventListener('change', () => reader.renderer.setStyles('html { font-size: ' + (Number(size.value) * 100) + '%; }'));
    document.addEventListener('keydown', turn);
  } catch (error) {
    reader.remove();
    throw error;
  }
}

openExcerpt().catch((error) => {
  console.error(error);
  message.textContent = document.querySelector('.reader-aside').hidden ? text.unavailable : text.fail;
});
