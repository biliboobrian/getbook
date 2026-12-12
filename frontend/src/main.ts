import './style.css'
import { registerSW } from 'virtual:pwa-register'
import { fetchDescription, searchBooks, type Book } from './api'

registerSW({ immediate: true })

const $ = <T extends HTMLElement>(sel: string) => document.querySelector<T>(sel)!
const form = $<HTMLFormElement>('#search-form')
const input = $<HTMLInputElement>('#q')
const lang = $<HTMLSelectElement>('#lang')
const status = $<HTMLParagraphElement>('#status')
const list = $<HTMLUListElement>('#results')
const more = $<HTMLButtonElement>('#more')
const dialog = $<HTMLDialogElement>('#detail')
const detailBody = $<HTMLDivElement>('#detail-body')
const installBtn = $<HTMLButtonElement>('#install-btn')
const offline = $<HTMLParagraphElement>('#offline')

// --- Installation PWA ---
let deferredPrompt: (Event & { prompt: () => Promise<void> }) | null = null
window.addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault()
  deferredPrompt = e as typeof deferredPrompt
  installBtn.hidden = false
})
installBtn.addEventListener('click', async () => {
  if (!deferredPrompt) return
  await deferredPrompt.prompt()
  deferredPrompt = null
  installBtn.hidden = true
})
window.addEventListener('appinstalled', () => (installBtn.hidden = true))

// --- Hors ligne ---
const updateOnline = () => (offline.hidden = navigator.onLine)
window.addEventListener('online', updateOnline)
window.addEventListener('offline', updateOnline)
updateOnline()

// --- Helpers DOM ---
function el<K extends keyof HTMLElementTagNameMap>(
  tag: K, props: Partial<HTMLElementTagNameMap[K]> = {}, ...children: (Node | string)[]
): HTMLElementTagNameMap[K] {
  const node = Object.assign(document.createElement(tag), props)
  node.append(...children)
  return node
}

function cover(book: Book, big = false): HTMLElement {
  const src = big ? book.cover_url ?? book.thumbnail_url : book.thumbnail_url ?? book.cover_url
  if (!src) return el('div', { className: 'cover placeholder' }, book.title.slice(0, 1))
  const img = el('img', { className: 'cover', src, alt: `Jaquette de ${book.title}`, loading: 'lazy' })
  img.referrerPolicy = 'no-referrer'
  img.onerror = () => img.replaceWith(el('div', { className: 'cover placeholder' }, book.title.slice(0, 1)))
  return img
}

const SOURCE_NAMES: Record<string, string> = { google_books: 'Google Books', bnf: 'BnF', openlibrary: 'Open Library' }

// --- Résultats ---
let state = { q: '', lang: 'fr', page: 1, books: [] as Book[] }

function card(book: Book): HTMLLIElement {
  const btn = el('button', { className: 'card', type: 'button' },
    cover(book),
    el('strong', { className: 'title' }, book.title),
    el('span', { className: 'meta' }, book.authors.join(', ') || 'Auteur inconnu'),
    el('span', { className: 'meta' }, [book.publisher, book.published_date].filter(Boolean).join(' · ')),
  )
  btn.addEventListener('click', () => openDetail(book))
  return el('li', {}, btn)
}

async function runSearch(append = false) {
  status.textContent = 'Recherche…'
  more.hidden = true
  if (!append) list.replaceChildren()
  try {
    const data = await searchBooks(state.q, state.lang, state.page)
    const known = new Set(state.books.map((b) => b.id))
    const fresh = data.books.filter((b) => !known.has(b.id))
    state.books.push(...fresh)
    list.append(...fresh.map(card))
    status.textContent = state.books.length
      ? `${state.books.length} livre(s)` + (data.errors.length ? ` — ${data.errors.join(', ')}` : '')
      : 'Aucun livre trouvé'
    more.hidden = fresh.length === 0 || state.page >= 20
  } catch (err) {
    status.textContent = err instanceof Error ? err.message : 'Erreur inconnue'
  }
}

function startSearch(q: string, l: string) {
  state = { q, lang: l, page: 1, books: [] }
  const url = new URL(location.href)
  url.searchParams.set('q', q)
  url.searchParams.set('lang', l)
  history.replaceState(null, '', url)
  runSearch()
}

form.addEventListener('submit', (e) => {
  e.preventDefault()
  const q = input.value.trim()
  if (q) startSearch(q, lang.value)
})
more.addEventListener('click', () => {
  state.page++
  runSearch(true)
})

// --- Fiche détaillée ---
function row(label: string, value: string | number | null | undefined): Node[] {
  return value ? [el('dt', {}, label), el('dd', {}, String(value))] : []
}

function openDetail(book: Book) {
  const synopsis = el('p', { className: 'synopsis' }, book.description ?? 'Pas de synopsis disponible.')
  const copyBtn = el('button', { type: 'button' }, 'Copier les métadonnées (JSON)')
  copyBtn.addEventListener('click', async () => {
    await navigator.clipboard.writeText(JSON.stringify(book, null, 2))
    copyBtn.textContent = 'Copié ✓'
  })
  const links = Object.entries(book.links).map(([k, href]) =>
    el('a', { href, target: '_blank', rel: 'noopener noreferrer' }, SOURCE_NAMES[k] ?? k))

  detailBody.replaceChildren(
    el('div', { className: 'detail-head' },
      cover(book, true),
      el('div', {},
        el('h2', {}, book.title),
        book.subtitle ? el('p', { className: 'subtitle' }, book.subtitle) : '',
        el('p', { className: 'authors' }, book.authors.join(', ') || 'Auteur inconnu'),
        el('dl', {},
          ...row('Éditeur', book.publisher),
          ...row('Publication', book.published_date),
          ...row('ISBN-13', book.isbn_13),
          ...row('ISBN-10', book.isbn_10),
          ...row('Pages', book.page_count),
          ...row('Langue', book.language),
          ...row('Genres', book.categories.join(', ')),
          ...row('Sources', book.sources.map((s) => SOURCE_NAMES[s] ?? s).join(', ')),
        ),
      ),
    ),
    el('h3', {}, 'Synopsis'),
    synopsis,
    el('div', { className: 'actions' }, copyBtn, ...links),
  )
  dialog.showModal()

  // Synopsis manquant : on tente Open Library (description de l'œuvre)
  if (!book.description && book.openlibrary_work) {
    synopsis.textContent = 'Chargement du synopsis…'
    fetchDescription(book.openlibrary_work)
      .then((d) => {
        book.description = d
        synopsis.textContent = d ?? 'Pas de synopsis disponible.'
      })
      .catch(() => (synopsis.textContent = 'Pas de synopsis disponible.'))
  }
}

dialog.addEventListener('click', (e) => {
  if (e.target === dialog) dialog.close() // clic hors de la fiche
})

// --- Recherche depuis l'URL (?q=...&lang=...) ---
const params = new URLSearchParams(location.search)
const initial = params.get('q')
if (initial) {
  input.value = initial
  lang.value = params.get('lang') ?? 'fr'
  startSearch(initial, lang.value)
}
