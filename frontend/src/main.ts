import './style.css'
import { registerSW } from 'virtual:pwa-register'
import {
  checkMedia, downloadFileUrl, downloadStatus, formatDuration, formatSize, isMediaUrl, shortLicense,
  startDownload, type DownloadJob, type MediaCheck,
  ApiError, bookKey, cachedLinkKinds, fetchLinkKinds, getBook, getLinks, recallBook, rememberBook,
  searchBooks, type Book, type LinkKind, type WebLinks,
} from './api'

registerSW({ immediate: true })

const $ = <T extends HTMLElement>(sel: string) => document.querySelector<T>(sel)!
const searchView = $<HTMLElement>('#search-view')
const bookView = $<HTMLElement>('#book-view')
const form = $<HTMLFormElement>('#search-form')
const input = $<HTMLInputElement>('#q')
const lang = $<HTMLSelectElement>('#lang')
const status = $<HTMLParagraphElement>('#status')
const list = $<HTMLUListElement>('#results')
const more = $<HTMLButtonElement>('#more')
const installBtn = $<HTMLButtonElement>('#install-btn')
const offline = $<HTMLParagraphElement>('#offline')

const SOURCE_NAMES: Record<string, string> = {
  google_books: 'Google Books', bnf: 'BnF', sudoc: 'Sudoc', swisscovery: 'swisscovery',
  openlibrary: 'Open Library', wikipedia: 'Wikipédia',
}
const LANG_NAMES: Record<string, string> = { fr: 'Français', en: 'Anglais', de: 'Allemand', es: 'Espagnol', it: 'Italien', pt: 'Portugais' }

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
type Child = Node | string | null | undefined | false
function el<K extends keyof HTMLElementTagNameMap>(
  tag: K, props: Partial<HTMLElementTagNameMap[K]> = {}, ...children: Child[]
): HTMLElementTagNameMap[K] {
  const node = Object.assign(document.createElement(tag), props)
  node.append(...children.filter((c): c is Node | string => !!c))
  return node
}

function cover(book: Book, big = false): HTMLElement {
  const placeholder = () => el('div', { className: 'cover placeholder' }, book.title.slice(0, 1))
  const src = big ? book.cover_url ?? book.thumbnail_url : book.thumbnail_url ?? book.cover_url
  if (!src) return placeholder()
  const img = el('img', { className: 'cover', src, alt: `Jaquette de ${book.title}`, loading: big ? 'eager' : 'lazy' })
  img.referrerPolicy = 'no-referrer'
  img.onerror = () => {
    // grande image indisponible : on tente la vignette, sinon un visuel par défaut
    if (big && book.thumbnail_url && img.src !== book.thumbnail_url) img.src = book.thumbnail_url
    else img.replaceWith(placeholder())
  }
  return img
}

// --- Navigation (adresses /livre/… partageables, bouton retour) ---
function navigate(path: string, state: object = {}) {
  history.pushState(state, '', path)
  route()
}

document.addEventListener('click', (e) => {
  const a = (e.target as HTMLElement).closest<HTMLAnchorElement>('a[data-link]')
  if (!a || e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return
  e.preventDefault()
  navigate(a.getAttribute('href')!)
})
window.addEventListener('popstate', route)

function route() {
  const match = location.pathname.match(/^\/livre\/([^/]+)\/?$/)
  if (match) {
    searchView.hidden = true
    bookView.hidden = false
    window.scrollTo(0, 0)
    showBook(decodeURIComponent(match[1]))
  } else {
    bookView.hidden = true
    searchView.hidden = false
    document.title = 'GetBook'
    const params = new URLSearchParams(location.search)
    const q = params.get('q')
    const l = params.get('lang') ?? 'fr'
    if (q && (q !== state.q || l !== state.lang)) {
      input.value = q
      lang.value = l
      startSearch(q, l, false)
    }
    if (state.scroll) requestAnimationFrame(() => window.scrollTo(0, state.scroll))
  }
}

// --- Recherche ---
let state = { q: '', lang: 'fr', page: 1, books: [] as Book[], scroll: 0 }

function card(book: Book): HTMLLIElement {
  const a = el('a', { className: 'card', href: `/livre/${encodeURIComponent(bookKey(book))}` },
    cover(book),
    el('strong', { className: 'title' }, book.title),
    el('span', { className: 'meta' }, book.authors.join(', ') || 'Auteur inconnu'),
    el('span', { className: 'meta' }, [book.publisher, book.published_date].filter(Boolean).join(' · ')),
  )
  a.addEventListener('click', (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return // nouvel onglet : laisser faire
    e.preventDefault()
    rememberBook(book)
    state.scroll = window.scrollY
    navigate(a.getAttribute('href')!, { fromSearch: true })
  })
  return el('li', {}, a)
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

function startSearch(q: string, l: string, updateUrl = true) {
  state = { q, lang: l, page: 1, books: [], scroll: 0 }
  if (updateUrl) {
    const url = new URL('/', location.origin)
    url.searchParams.set('q', q)
    url.searchParams.set('lang', l)
    history.replaceState(null, '', url)
  }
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

// --- Page livre ---
let currentKey = ''

// Liens ebook / livre audio de la page affichée (gardés si la fiche se met à jour)
type LinksState = { kind: LinkKind; status: 'loading' | 'done' | 'error'; data?: WebLinks; error?: string }
let linksState: LinksState | null = null
// Zone des liens actuellement affichée : la page est redessinée quand la fiche se met à jour,
// la réponse doit aller dans la zone visible et non dans celle du clic
let linksContainer: HTMLElement | null = null

// Boutons de recherche web (types configurés dans /admin)
let linkKinds: LinkKind[] = cachedLinkKinds()
let lastRender: { book: Book; loading: boolean } | null = null
fetchLinkKinds()
  .then((kinds) => {
    linkKinds = kinds
    if (!bookView.hidden && lastRender) renderBook(lastRender.book, lastRender.loading)
  })
  .catch(() => {})

// --- Téléchargement (licence libre) à côté des liens ---
type MediaState =
  | { step: 'checking' }
  | { step: 'none'; reason: string | null }
  | { step: 'ready'; check: MediaCheck }
  | { step: 'job'; check: MediaCheck; job: DownloadJob }
  | { step: 'failed'; check: MediaCheck; error: string }
const media = new Map<string, MediaState>()
const polling = new Set<string>()
// contrôles de licence : 3 à la fois (chaque contrôle interroge le site)
const checkQueue: string[] = []
let checking = 0
function pumpChecks() {
  while (checking < 3 && checkQueue.length) {
    const url = checkQueue.shift()!
    checking++
    checkMedia(url)
      .then((check) => setMedia(url, check.allowed ? { step: 'ready', check } : { step: 'none', reason: check.reason }))
      .catch(() => setMedia(url, { step: 'none', reason: 'contrôle impossible' }))
      .finally(() => { checking--; pumpChecks() })
  }
}

function setMedia(url: string, state: MediaState) {
  media.set(url, state)
  for (const slot of document.querySelectorAll<HTMLElement>('.dl')) {
    if (slot.dataset.url === url) drawMedia(slot, url)
  }
}

function mediaSlot(url: string): HTMLElement | null {
  if (!isMediaUrl(url)) return null
  const slot = el('span', { className: 'dl' })
  slot.dataset.url = url
  if (!media.has(url)) {
    media.set(url, { step: 'checking' })
    checkQueue.push(url)
    pumpChecks()
  }
  drawMedia(slot, url)
  return slot
}

function drawMedia(slot: HTMLElement, url: string) {
  const state = media.get(url)
  if (!state || state.step === 'checking') return slot.replaceChildren(el('small', { className: 'muted' }, 'vérification de la licence…'))
  if (state.step === 'none') {  // pas de licence libre : simple lien, avec la raison
    return slot.replaceChildren(el('small', { className: 'muted', title: 'Seuls les contenus sous licence Creative Commons ou dans le domaine public peuvent être téléchargés' },
      `Téléchargement non proposé : ${state.reason ?? 'licence non libre'}`))
  }
  const lic = el('small', { className: 'license', title: state.check.license ?? '' },
    `${shortLicense(state.check.license)}${state.check.uploader ? ` · ${state.check.uploader}` : ''}`)
  if (state.step === 'ready' || state.step === 'failed') {
    const btn = el('button', { type: 'button', className: 'secondary small' }, '⬇ Télécharger')
    btn.addEventListener('click', () => requestDownload(url, state.check))
    return slot.replaceChildren(btn, lic,
      state.step === 'failed' ? el('small', { className: 'error' }, ` ${state.error}`) : '')
  }
  const { job } = state
  if (job.status === 'done') {
    const a = el('a', { className: 'button small', href: downloadFileUrl(job.id), download: job.filename ?? '' },
      `💾 Enregistrer${job.size ? ` (${formatSize(job.size)})` : ''}`)
    return slot.replaceChildren(a, lic)
  }
  const pct = job.progress != null ? ` ${Math.round(job.progress * 100)} %` : ''
  slot.replaceChildren(el('small', {}, job.status === 'queued' ? '⏳ en attente…' : `⏳ préparation sur le serveur…${pct}`), lic)
}

async function requestDownload(url: string, check: MediaCheck) {
  try {
    const job = await startDownload(url)
    setMedia(url, { step: 'job', check, job })
    pollDownload(url, check, job)
  } catch (err) {
    setMedia(url, { step: 'failed', check, error: err instanceof Error ? err.message : 'erreur' })
  }
}

async function pollDownload(url: string, check: MediaCheck, job: DownloadJob) {
  if (polling.has(job.id)) return
  polling.add(job.id)
  try {
    while (job.status === 'queued' || job.status === 'running') {
      await new Promise((r) => setTimeout(r, 1500))
      job = await downloadStatus(job.id)
      setMedia(url, { step: 'job', check, job })
    }
    if (job.status === 'error') setMedia(url, { step: 'failed', check, error: job.error ?? 'échec du téléchargement' })
  } catch {
    setMedia(url, { step: 'failed', check, error: 'serveur injoignable' })
  } finally {
    polling.delete(job.id)
  }
}

function renderLinks(container: HTMLElement) {
  if (!linksState) return container.replaceChildren()
  const { kind, status, data, error } = linksState
  const title = el('h2', {}, `${kind.icon} ${kind.label} — résultats web`.trim())
  if (status === 'loading') return container.replaceChildren(title, el('p', { className: 'status' }, 'Recherche en cours…'))
  if (status === 'error') return container.replaceChildren(title, el('p', { className: 'status' }, error ?? 'Erreur'))
  const results = data!.results
  const ran = data!.queries.filter((q) => q.count !== null).map((q) => q.query)
  container.replaceChildren(
    title,
    el('p', { className: 'status' },
      (results.length ? '' : 'Aucun résultat trouvé. ') + `Recherche : ${ran.join(' · ')}`),
    el('ul', { className: 'weblinks' }, ...results.map((r) =>
      el('li', {},
        el('a', { href: r.url, target: '_blank', rel: 'noopener noreferrer' }, r.title),
        el('small', {}, r.domain, r.duration ? ` · ⏱ ${formatDuration(r.duration)}` : ''),
        r.content && el('p', {}, r.content),
        mediaSlot(r.url),
      ))),
  )
}

async function loadLinks(book: Book, kind: LinkKind) {
  const key = currentKey
  const state0: LinksState = { kind, status: 'loading' }
  linksState = state0
  if (linksContainer) renderLinks(linksContainer)
  try {
    const data = await getLinks(bookKey(book), kind.key, state.lang || 'fr')
    if (currentKey !== key || linksState !== state0) return
    linksState = { kind, status: 'done', data }
  } catch (err) {
    if (currentKey !== key || linksState !== state0) return
    const msg = err instanceof ApiError && err.status === 503
      ? 'Recherche web indisponible (SearXNG non configuré).'
      : 'Recherche web indisponible pour le moment.'
    linksState = { kind, status: 'error', error: msg }
  }
  if (linksContainer) renderLinks(linksContainer)
}

function row(label: string, value: Child): Node[] {
  return value ? [el('dt', {}, label), el('dd', {}, value)] : []
}

function renderBook(book: Book, loading: boolean) {
  lastRender = { book, loading }
  document.title = `${book.title} — GetBook`
  const fromSearch = (history.state as { fromSearch?: boolean } | null)?.fromSearch
  const back = el('a', { className: 'back', href: '/' }, '← ' + (fromSearch ? 'Retour aux résultats' : 'Nouvelle recherche'))
  back.addEventListener('click', (e) => {
    e.preventDefault()
    if (fromSearch) history.back()
    else navigate('/')
  })

  const copyBtn = el('button', { type: 'button' }, 'Copier les métadonnées (JSON)')
  copyBtn.addEventListener('click', async () => {
    await navigator.clipboard.writeText(JSON.stringify(book, null, 2))
    copyBtn.textContent = 'Copié ✓'
  })
  const shareBtn = 'share' in navigator
    ? el('button', { type: 'button', className: 'secondary' }, 'Partager')
    : null
  shareBtn?.addEventListener('click', () => navigator.share({ title: book.title, url: location.href }).catch(() => {}))

  const webLinks = el('section', { className: 'book-weblinks' })
  linksContainer = webLinks
  renderLinks(webLinks)
  const linkButtons = linkKinds.map((kind) => {
    const b = el('button', { type: 'button', className: 'secondary' }, `${kind.icon} ${kind.label}`.trim())
    b.addEventListener('click', () => {
      loadLinks(book, kind)
      webLinks.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
    return b
  })

  const links = Object.entries(book.links).map(([k, href]) =>
    el('a', { href, target: '_blank', rel: 'noopener noreferrer' }, `Voir sur ${SOURCE_NAMES[k] ?? k}`))

  const synopsis = book.description
    ? el('p', { className: 'synopsis' }, book.description)
    : el('p', { className: 'synopsis muted' }, loading ? 'Chargement du synopsis…' : 'Pas de synopsis disponible.')

  bookView.replaceChildren(...([
    back,
    el('article', { className: 'book' },
      el('div', { className: 'book-cover' }, cover(book, true)),
      el('div', { className: 'book-info' },
        el('h1', {}, book.title),
        book.subtitle && el('p', { className: 'subtitle' }, book.subtitle),
        el('p', { className: 'authors' }, book.authors.join(', ') || 'Auteur inconnu'),
        el('dl', {},
          ...row('Éditeur', book.publisher),
          ...row('Publication', book.published_date),
          ...row('Pages', book.page_count ? String(book.page_count) : null),
          ...row('Langue', book.language ? LANG_NAMES[book.language] ?? book.language : null),
          ...row('ISBN-13', book.isbn_13),
          ...row('ISBN-10', book.isbn_10),
          ...row('Sources', book.sources.map((s) => SOURCE_NAMES[s] ?? s).join(', ')),
        ),
        book.categories.length > 0 &&
          el('ul', { className: 'tags' }, ...book.categories.map((c) => el('li', {}, c))),
        el('div', { className: 'actions' }, ...linkButtons, copyBtn, shareBtn),
      ),
    ),
    webLinks,
    el('section', { className: 'book-synopsis' }, el('h2', {}, 'Synopsis'), synopsis),
    links.length > 0 && el('p', { className: 'links' }, ...links),
    loading && el('p', { className: 'status' }, 'Mise à jour des informations…'),
  ].filter((c): c is HTMLElement => !!c)))
}

async function showBook(key: string) {
  if (currentKey !== key) linksState = null
  currentKey = key
  const known = recallBook(key)
  if (known) renderBook(known, true)
  else bookView.replaceChildren(el('p', { className: 'status' }, 'Chargement…'))

  try {
    const full = await getBook(key, state.lang || 'fr')
    if (currentKey !== key) return // l'utilisateur est déjà ailleurs
    rememberBook(full)
    renderBook(full, false)
  } catch (err) {
    if (currentKey !== key) return
    if (known) renderBook(known, false) // on garde ce qu'on a (hors ligne, source en panne…)
    else {
      const msg = err instanceof ApiError && err.status === 404 ? 'Livre introuvable.' : 'Impossible de charger ce livre.'
      bookView.replaceChildren(
        el('a', { className: 'back', href: '/', }, '← Nouvelle recherche'),
        el('p', { className: 'status' }, msg),
      )
      bookView.querySelector('a')!.setAttribute('data-link', '')
    }
  }
}

route()
