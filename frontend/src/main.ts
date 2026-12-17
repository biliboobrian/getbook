import './style.css'
import { registerSW } from 'virtual:pwa-register'
import {
  attachBook, checkMedia, downloadFileUrl, formatAudio, sourceThumbnail, downloadStatus, formatDuration, formatSize, isMediaUrl, listDownloads, shortLicense,
  startDownload, cancelDownload, type DownloadJob, type MediaCheck,
  ApiError, bookKey, cachedLinkKinds, fetchLinkKinds, getBook, getItem, getItems, itemPath, recallBook,
  rememberBook, searchBooks, type Book, type BookItems, type Item, type LinkKind,
  currentUser, deleteAudio, getLibrary, onUnauthorized, setSaved, type LibraryEntry, type User,
} from './api'
import { renderAccount, showLogin, showRegister } from './account'
import { icon, type IconName } from './icons'
import {
  addToLibrary, itemArt, libraryItems, listened, onLibraryChange, removeFromLibrary, syncLibrary, type LibraryBook,
  type LibraryItem,
} from './library'
import { currentId, isPlaying, mountPlayer, onPlayerChange, playItem, stopItem } from './player'
import { artwork, clock, el, iconButton, toast, type Child } from './ui'

registerSW({ immediate: true })

const $ = <T extends HTMLElement>(sel: string) => document.querySelector<T>(sel)!
const searchView = $<HTMLElement>('#search-view')
const bookView = $<HTMLElement>('#book-view')
const itemView = $<HTMLElement>('#item-view')
const libraryView = $<HTMLElement>('#library-view')
const accountView = $<HTMLElement>('#account-view')
const shareBtn = $<HTMLButtonElement>('#share-btn')
const home = $<HTMLElement>('#home')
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

// Icônes déclarées dans le HTML (<span data-icon="…">)
for (const span of document.querySelectorAll<HTMLElement>('[data-icon]')) {
  span.replaceWith(icon(span.dataset.icon as IconName))
}
mountPlayer(document.body)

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

function cover(book: Book, big = false): HTMLElement {
  const src = big ? book.cover_url ?? book.thumbnail_url : book.thumbnail_url ?? book.cover_url
  const img = artwork(src, book.title, big ? 'cover big' : 'cover', big)
  if (big && img instanceof HTMLImageElement && book.thumbnail_url && src !== book.thumbnail_url) {
    // grande image indisponible : on tente la vignette, sinon un visuel par défaut
    const fallback = img.onerror
    img.onerror = (ev) => {
      if (img.src !== new URL(book.thumbnail_url!, location.href).href) img.src = book.thumbnail_url!
      else (fallback as (e: Event | string) => void)?.(ev)
    }
  }
  img.setAttribute('alt', big ? `Jaquette de ${book.title}` : '')
  return img
}

function libraryBook(book: Book): LibraryBook {
  return { key: bookKey(book), title: book.title, authors: book.authors, cover: book.cover_url ?? book.thumbnail_url }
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
  const href = a.getAttribute('href')!
  if (href === location.pathname + location.search) return window.scrollTo({ top: 0, behavior: 'smooth' })
  if (href === '/' && state.q) {
    // « Rechercher » : revient aux derniers résultats
    const url = new URL('/', location.origin)
    url.searchParams.set('q', state.q)
    url.searchParams.set('lang', state.lang)
    return navigate(url.pathname + url.search)
  }
  navigate(href)
})
window.addEventListener('popstate', route)

function show(view: HTMLElement, nav: 'search' | 'library' | 'account' | null) {
  for (const v of [searchView, bookView, itemView, libraryView, accountView]) v.hidden = v !== view
  for (const a of document.querySelectorAll<HTMLElement>('[data-nav]')) {
    if (a.dataset.nav === nav) a.setAttribute('aria-current', 'page')
    else a.removeAttribute('aria-current')
  }
}

function route() {
  if (!signedIn) return
  const match = location.pathname.match(/^\/livre\/([^/]+)\/?$/)
  const itemMatch = location.pathname.match(/^\/(?:audio|ebook)\/([0-9a-f]{16})\/?$/)
  if (/^\/compte\/?$/.test(location.pathname)) {
    show(accountView, 'account')
    window.scrollTo(0, 0)
    shareInvite = renderAccount(accountView, user)
  } else if (match) {
    show(bookView, null)
    window.scrollTo(0, 0)
    showBook(decodeURIComponent(match[1]))
  } else if (itemMatch) {
    show(itemView, null)
    window.scrollTo(0, 0)
    showItem(itemMatch[1])
  } else if (/^\/bibliotheque(?:\/file)?\/?$/.test(location.pathname)) {
    show(libraryView, 'library')
    document.title = 'Bibliothèque — GetBook'
    window.scrollTo(0, 0)
    renderLibrary()
    refreshServerLibrary()
  } else {
    show(searchView, 'search')
    document.title = 'GetBook'
    const params = new URLSearchParams(location.search)
    const q = params.get('q')
    const l = params.get('lang') ?? 'fr'
    if (q && (q !== state.q || l !== state.lang)) {
      input.value = q
      lang.value = l
      startSearch(q, l, false)
    }
    renderHome()
    if (state.scroll) requestAnimationFrame(() => window.scrollTo(0, state.scroll))
  }
}

// --- Recherche ---
let state = { q: '', lang: 'fr', page: 1, books: [] as Book[], scroll: 0 }

function openBook(book: Book, a: HTMLAnchorElement, e: MouseEvent) {
  if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return // nouvel onglet : laisser faire
  e.preventDefault()
  e.stopPropagation()
  rememberBook(book)
  state.scroll = window.scrollY
  navigate(a.getAttribute('href')!, { fromSearch: !searchView.hidden && !!state.q })
}

function card(book: Book): HTMLLIElement {
  const a = el('a', { className: 'card', href: `/livre/${encodeURIComponent(bookKey(book))}` },
    el('div', { className: 'card-art' }, cover(book), el('span', { className: 'card-fab' }, icon('headphones'))),
    el('strong', { className: 'title' }, book.title),
    el('span', { className: 'meta' }, book.authors.join(', ') || 'Auteur inconnu'),
    el('span', { className: 'meta dim' }, [book.publisher, book.published_date?.slice(0, 4)].filter(Boolean).join(' · ')),
  )
  a.addEventListener('click', (e) => openBook(book, a, e))
  return el('li', {}, a)
}

async function runSearch(append = false) {
  status.textContent = 'Recherche…'
  more.hidden = true
  if (!append) list.replaceChildren(...Array.from({ length: 12 }, () => el('li', { className: 'skeleton' })))
  try {
    const data = await searchBooks(state.q, state.lang, state.page)
    if (!append) list.replaceChildren()
    const known = new Set(state.books.map((b) => b.id))
    const fresh = data.books.filter((b) => !known.has(b.id))
    state.books.push(...fresh)
    list.append(...fresh.map(card))
    status.textContent = state.books.length
      ? `${state.books.length} livre(s)` + (data.errors.length ? ` — ${data.errors.join(', ')}` : '')
      : 'Aucun livre trouvé'
    more.hidden = fresh.length === 0 || state.page >= 20
  } catch (err) {
    if (!append) list.replaceChildren()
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
  renderHome()
  runSearch()
}

form.addEventListener('submit', (e) => {
  e.preventDefault()
  const q = input.value.trim()
  if (q) {
    input.blur() // mobile : referme le clavier
    startSearch(q, lang.value)
  }
})
more.addEventListener('click', () => {
  state.page++
  runSearch(true)
})

// --- Accueil : reprendre l'écoute, livres consultés ---
function shelf(title: string, items: HTMLElement[], action?: HTMLElement): HTMLElement | null {
  if (!items.length) return null
  return el('section', { className: 'shelf' },
    el('header', {}, el('h2', {}, title), action),
    el('ul', { className: 'shelf-row' }, ...items.map((i) => el('li', {}, i))))
}

/** Page d'un livre audio de la bibliothèque : son item, à défaut le livre ou une recherche. */
function audioTarget(item: LibraryItem): string {
  return item.itemId ? `/audio/${item.itemId}`
    : item.book ? `/livre/${encodeURIComponent(item.book.key)}`
      : `/?${new URLSearchParams({ q: searchTitle(item.title), lang: state.lang || 'fr' })}`
}

/** Carte cliquable : ouvre `target`, sauf clic sur un bouton (lecture…) ou nouvel onglet. */
function clickable(node: HTMLElement, target: string, from: object) {
  node.addEventListener('click', (e) => {
    if ((e.target as HTMLElement).closest('button')) return
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return
    e.preventDefault()
    navigate(target, from)
  })
}

function playButton(item: LibraryItem, className: string): HTMLButtonElement {
  const playing = currentId() === item.id && isPlaying()
  const b = iconButton(icon(playing ? 'pause' : 'play'), playing ? 'Pause' : 'Écouter', className)
  b.addEventListener('click', (e) => {
    e.preventDefault()
    e.stopPropagation()
    playItem(item)
  })
  return b
}

function resumeCard(item: LibraryItem): HTMLElement {
  const target = audioTarget(item)
  const title = el('a', { href: target, className: 'plain' }, el('strong', {}, item.book?.title ?? item.title))
  title.setAttribute('data-link', '')
  const card = el('div', { className: 'resume' + (currentId() === item.id ? ' current' : ''), title: 'Voir le livre audio' },
    artwork(itemArt(item), item.book?.title ?? item.title, 'resume-art'),
    el('span', { className: 'resume-text' },
      title,
      el('small', {}, item.book?.authors.join(', ') || item.uploader || ''),
      progressBar(listened(item))),
    playButton(item, 'resume-play'))
  clickable(card, target, {})
  return card
}

// --- Consultés récemment : items audio et texte dont la page a été ouverte ---
const RECENT_ITEMS = 'getbook:recent-items'
function recentItems(): Item[] {
  try {
    const v = JSON.parse(localStorage.getItem(RECENT_ITEMS) ?? '[]')
    return Array.isArray(v) ? v : []
  } catch {
    return []
  }
}
function rememberItem(item: Item) {
  // fiche allégée (le synopsis est relu sur la page)
  const light: Item = { ...item, match: null, book: item.book ? { ...item.book, description: null } : null }
  try {
    localStorage.setItem(RECENT_ITEMS, JSON.stringify([light, ...recentItems().filter((i) => i.id !== item.id)].slice(0, 18)))
  } catch {
    /* sans conséquence */
  }
}

function renderHome() {
  if (state.q) return home.replaceChildren()
  // livres commencés et pas terminés, du plus récemment écouté au plus ancien
  const listening = libraryItems()
    .filter((i) => !i.finished && i.position && (i.position.time > 0 || i.position.track > 0))
    .sort((a, b) => b.position!.at - a.position!.at)
    .slice(0, 6)
  const recent = recentItems()
  const seeAll = el('a', { href: '/bibliotheque', className: 'see-all' }, 'Tout afficher')
  seeAll.setAttribute('data-link', '')
  home.replaceChildren(...[
    el('div', { className: 'welcome' },
      el('h1', {}, greeting()),
      el('p', {}, 'Cherchez un livre pour voir sa fiche, puis trouvez et écoutez sa version audio.')),
    listening.length ? el('section', { className: 'shelf' },
      el('header', {}, el('h2', {}, 'Reprendre l\'écoute'), seeAll),
      el('div', { className: 'resume-grid' }, ...listening.map(resumeCard))) : null,
    shelf('Consultés récemment', recent.map((i) => itemCard(i, {}).firstElementChild as HTMLElement)),
  ].filter((n): n is HTMLElement => !!n))
}

function greeting(): string {
  const h = new Date().getHours()
  return h < 5 ? 'Bonne nuit' : h < 18 ? 'Bonjour' : 'Bonsoir'
}

function progressBar(part: number): HTMLElement {
  const bar = el('span', { className: 'progress' }, el('span'))
  ;(bar.firstElementChild as HTMLElement).style.width = `${Math.round(part * 100)}%`
  bar.setAttribute('role', 'progressbar')
  bar.setAttribute('aria-valuenow', String(Math.round(part * 100)))
  bar.setAttribute('aria-valuemin', '0')
  bar.setAttribute('aria-valuemax', '100')
  return bar
}

// --- Bibliothèque : items audio (livres audio préparés sur le serveur, liens ajoutés) et
// texte (ebooks ajoutés) ; un livre en audio et en ebook y est deux fois ---
let preparing: DownloadJob[] = [] // en préparation sur le serveur
let libraryTimer = 0
let libraryError = false

// Items ajoutés à la main (ebooks, liens audio) : gardés sur l'appareil pour l'affichage hors ligne
const SAVED_STORE = 'getbook:saved-items'
let savedEntries: LibraryEntry[] = (() => {
  try {
    const v = JSON.parse(localStorage.getItem(SAVED_STORE) ?? '[]')
    return Array.isArray(v) ? v : []
  } catch {
    return []
  }
})()
function setSavedEntries(entries: LibraryEntry[]) {
  savedEntries = entries
  try {
    localStorage.setItem(SAVED_STORE, JSON.stringify(entries))
  } catch {
    /* sans conséquence */
  }
}

async function refreshServerLibrary() {
  clearTimeout(libraryTimer)
  try {
    const [jobs, entries] = await Promise.all([listDownloads(), getLibrary().catch(() => null)])
    libraryError = false
    preparing = jobs.filter((j) => j.status === 'queued' || j.status === 'running')
    adoptServerJobs(jobs)
    if (entries) setSavedEntries(entries.filter((e) => !e.job))
    const itemIds = new Map((entries ?? []).filter((e) => e.job).map((e) => [e.job!.id, e.item.id]))
    syncLibrary(jobs, itemIds) // redessine la bibliothèque et l'accueil
  } catch {
    libraryError = true
    if (!libraryView.hidden) renderLibrary()
  }
  // préparation en cours : avancement suivi tant que la bibliothèque est affichée
  if (preparing.length && !libraryView.hidden) libraryTimer = window.setTimeout(refreshServerLibrary, 3000)
}

function preparingRow(job: DownloadJob): HTMLElement {
  const p = job.progress ?? 0
  const ring = el('span', { className: 'ring' })
  ring.style.setProperty('--p', String(job.status === 'queued' ? 0 : p))
  const step = job.status === 'queued' ? 'en attente…'
    : `${job.phase === 'convert' ? 'conversion audio' : 'téléchargement'} ${Math.round(p * 100)} %`
  // administrateurs : comptes qui attendent ce fichier
  const who = job.requesters?.length ? `demandé par ${job.requesters.map((r) => r.login).join(', ')}`
    : job.mine ? 'votre demande' : ''
  return el('li', { className: 'track preparing' + (job.mine ? ' mine' : '') },
    el('span', { className: 'track-n' }, ring),
    artwork(job.book?.cover ?? sourceThumbnail(job.url), job.book?.title ?? job.title ?? '?', 'track-art'),
    el('div', { className: 'track-main' },
      el('strong', {}, job.book?.title ?? job.title ?? 'Sans titre'),
      el('small', {}, [job.book?.authors.join(', '), job.book ? job.title : job.uploader].filter(Boolean).join(' · ')),
      who ? el('small', { className: 'requesters' }, who) : null),
    el('span', { className: 'track-dur' }, ''),
    el('div', { className: 'track-actions' }, el('small', { className: 'muted' }, step), cancelButton(job)))
}

/** Bouton « Interrompre » d'une préparation (la sienne, ou toutes pour un administrateur). */
function cancelButton(job: DownloadJob, url = job.url): HTMLElement | null {
  if (!job.can_cancel) return null
  const btn = el('button', { type: 'button', className: 'icon-btn cancel', title: 'Interrompre la préparation' }, icon('close'))
  btn.setAttribute('aria-label', btn.title)
  btn.addEventListener('click', async (e) => {
    e.preventDefault()
    e.stopPropagation()
    const name = job.book?.title ?? job.title ?? 'ce livre audio'
    const others = !job.mine || (job.requesters?.length ?? 0) > 1
    // en cours : le travail fait est perdu ; demande d'autres comptes (administrateur) : prévenir
    if ((job.status === 'running' || others) && !confirm(
      `Interrompre la préparation de « ${name} » ?` +
      (job.status === 'running' ? ' Le téléchargement déjà fait sera perdu.' : '') +
      (!job.mine ? ' Elle a été demandée par un autre compte.' : ''))) return
    btn.disabled = true
    try {
      const { cancelled } = await cancelDownload(job.id)
      if (cancelled) {
        forgetJob(url)
        toast(`Préparation de « ${name} » interrompue`)
      } else {
        toast('Votre demande est retirée : la préparation continue pour d\'autres comptes')
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) forgetJob(url) // déjà terminée ou arrêtée
      else toast(err instanceof Error ? err.message : 'Interruption impossible')
    }
    refreshServerLibrary()
  })
  return btn
}

/** Préparation disparue du serveur (interrompue) : le bouton « Audio » revient. */
function forgetJob(url: string) {
  serverJobs.delete(url)
  const state = media.get(url)
  if (state) setMedia(url, { step: 'ready', check: state.check })
}

/** Onglets de la bibliothèque : livres présents / file d'attente du serveur. */
function libraryTabs(queue: boolean, nBooks: number): HTMLElement {
  const tab = (href: string, label: string, count: number, active: boolean) => {
    const a = el('a', { href, className: 'tab' + (active ? ' active' : '') }, label,
      count ? el('span', { className: 'count' }, String(count)) : null)
    a.setAttribute('data-link', '')
    a.setAttribute('role', 'tab')
    a.setAttribute('aria-selected', String(active))
    return a
  }
  const bar = el('nav', { className: 'tabs' },
    tab('/bibliotheque', 'Mes livres', nBooks, !queue),
    tab('/bibliotheque/file', 'File d\'attente', preparing.length, queue))
  bar.setAttribute('role', 'tablist')
  return bar
}

function renderQueue(top: HTMLElement[]) {
  const downloading = preparing.filter((j) => j.status === 'running' && j.phase !== 'convert')
  const converting = preparing.filter((j) => j.status === 'running' && j.phase === 'convert')
  // en attente : dans l'ordre de passage (le serveur liste du plus récent au plus ancien)
  const waiting = preparing.filter((j) => j.status === 'queued').reverse()
  const group = (title: string, iconName: IconName, jobs: DownloadJob[]) => jobs.length
    ? el('section', { className: 'lib-group' },
      el('h2', {}, icon(iconName), title, el('span', { className: 'count' }, String(jobs.length))),
      el('ol', { className: 'tracklist library' }, ...jobs.map(preparingRow)))
    : null
  const groups = [
    group('Téléchargement', 'download', downloading),
    group('Conversion', 'wave', converting),
    group('En attente', 'clock', waiting),
  ].filter((n): n is HTMLElement => !!n)
  libraryView.replaceChildren(...top, ...(groups.length ? groups : [el('div', { className: 'empty' },
    icon('library', 'icon empty-icon'),
    el('h2', {}, 'Aucun téléchargement en cours'),
    el('p', {}, libraryError
      ? 'Serveur injoignable : la file d\'attente n\'est pas disponible.'
      : 'Les livres audio demandés apparaissent ici pendant leur téléchargement et leur conversion, puis rejoignent « Mes livres ».'))]))
}

function renderLibrary() {
  const queue = /^\/bibliotheque\/file\/?$/.test(location.pathname)
  const audioFiles = libraryItems()
  const savedAudio = savedEntries.filter((e) => e.item.kind === 'audio')
  const savedText = savedEntries.filter((e) => e.item.kind === 'text')
  const nAudio = audioFiles.length + savedAudio.length
  const nText = savedText.length
  const head = el('header', { className: 'page-head' },
    el('h1', {}, 'Bibliothèque'),
    el('p', { className: 'status' }, libraryError
      ? 'Serveur injoignable : liste enregistrée sur cet appareil.'
      : [nAudio ? `${nAudio} livre(s) audio` : '', nText ? `${nText} ebook(s)` : ''].filter(Boolean).join(' · ')))
  const top = [head, libraryTabs(queue, nAudio + nText)]
  if (queue) return renderQueue(top)
  if (!nAudio && !nText) {
    const go = el('a', { href: '/', className: 'button primary' }, 'Chercher un livre')
    go.setAttribute('data-link', '')
    return libraryView.replaceChildren(...top, el('div', { className: 'empty' },
      icon('library', 'icon empty-icon'),
      el('h2', {}, 'Votre bibliothèque est vide'),
      el('p', {}, 'Sur la page d\'un livre, cherchez sa version audio ou ebook. Les livres audio préparés et les ebooks ajoutés apparaissent ici, sur tous vos appareils.'),
      go))
  }
  // par type, du plus récemment écouté / ajouté au plus ancien
  const audio: { at: number; card: HTMLLIElement }[] = [
    ...audioFiles.map((i) => ({ at: i.position?.at ?? i.addedAt, card: audioCard(i) })),
    ...savedAudio.map((e) => ({ at: e.added_at * 1000, card: itemCard(e.item, { fromLibrary: true }) })),
  ].sort((a, b) => b.at - a.at)
  const group = (title: string, iconName: IconName, cards: HTMLLIElement[]) => cards.length
    ? el('section', { className: 'lib-group' },
      el('h2', {}, icon(iconName), title, el('span', { className: 'count' }, String(cards.length))),
      el('ul', { className: 'grid items' }, ...cards))
    : null
  libraryView.replaceChildren(...top, ...[
    group('Livres audio', 'headphones', audio.map((a) => a.card)),
    group('Ebooks', 'book', savedText.sort((a, b) => b.added_at - a.added_at).map((e) => itemCard(e.item, { fromLibrary: true }))),
  ].filter((n): n is HTMLElement => !!n))
}

/** Livre audio préparé sur le serveur : la carte ouvre sa page, le bouton le lance. */
function audioCard(item: LibraryItem): HTMLLIElement {
  const current = currentId() === item.id
  const target = audioTarget(item)
  const title = item.book?.title ?? item.title
  const pos = item.position && !item.finished && (item.position.time > 0 || item.position.track > 0)
    ? (item.tracks && item.tracks.length > 1 ? `chapitre ${item.position.track + 1} · ` : '') + clock(item.position.time)
    : null
  const marks = item.chapters?.status === 'ready' ? item.chapters.chapters.length : 0
  const chapters = item.tracks && item.tracks.length > 1 ? `${item.tracks.length} chapitres`
    : marks > 1 ? `${marks} ${item.chapters?.source === 'silence' ? 'parties' : 'chapitres'}` : null
  const link = el('a', { href: target, className: 'plain' }, title)
  link.setAttribute('data-link', '')
  const card = el('div', { className: 'card lib-card' + (current ? ' current' : ''), title: 'Voir le livre audio' },
    el('div', { className: 'card-art' }, artwork(itemArt(item), title, 'cover square'),
      playButton(item, 'card-play'),
      chapters ? el('span', { className: 'card-badge' }, chapters) : null),
    el('strong', { className: 'title' }, link),
    el('span', { className: 'meta' }, item.book?.authors.join(', ') || item.uploader || ''),
    el('span', { className: 'meta dim' }, [formatAudio(item.audio, item.filename), item.size ? formatSize(item.size) : '']
      .filter(Boolean).join(' · ')),
    progressBar(listened(item)),
    el('span', { className: 'meta dim' }, item.finished ? 'terminé' : pos ? `reprise à ${pos}` : 'pas encore écouté'))
  clickable(card, target, { fromLibrary: true })
  return el('li', {}, card)
}

/** Administrateurs : supprime un livre audio du serveur (pour tous les comptes). */
async function deleteServerAudio(jobId: string, url: string, name: string): Promise<boolean> {
  if (!confirm(`Supprimer « ${name} » du serveur ? Le fichier audio disparaîtra de la bibliothèque de tous les comptes.`)) return false
  try {
    await deleteAudio(jobId)
  } catch (err) {
    if (!(err instanceof ApiError && err.status === 404)) {
      toast(err instanceof Error ? err.message : 'Suppression impossible')
      return false
    }
  }
  stopItem(jobId)
  serverJobs.delete(url)
  media.delete(url)
  removeFromLibrary(jobId)
  toast(`« ${name} » supprimé du serveur`)
  return true
}

const STOP = new Set(['les', 'des', 'une', 'the', 'and', 'aux', 'par', 'pour', 'dans', 'sur', 'avec', 'del', 'los', 'der', 'die', 'das'])
function titleWords(text: string): string[] {
  return text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
    .split(/[^a-z0-9]+/).filter((w) => w.length >= 3 && !STOP.has(w)).map((w) => w.replace(/s$/, ''))
}

/** Tous les mots porteurs du titre principal du livre figurent dans le titre du fichier. */
function titleMatches(bookTitle: string, fileTitle: string): boolean {
  const wanted = titleWords(bookTitle.split(/\s*(?:[:;.]\s|\s\/\s)/)[0])
  const have = new Set(titleWords(fileTitle))
  if (!wanted.length || !wanted.every((w) => have.has(w))) return false
  // « partie 1 » ≠ « Partie 2 » : même titre principal, mais pas le même volume
  const a = volume(bookTitle)
  const b = volume(fileTitle)
  return a === null || b === null || a === b
}

/** Numéro de partie / tome / volume / livre d'un titre, s'il y en a un. */
function volume(title: string): number | null {
  const m = title.normalize('NFD').replace(/[\u0300-\u036f]/g, '')
    .match(/\b(?:partie|part|tome|volume|vol\.?|livre|book)\s*(\d+)/i)
  return m ? Number(m[1]) : null
}

/** « Marc Levy - Les Évadées - Partie 2 | Livres Audio Gratuit Complet » → « Marc Levy - Les Évadées - Partie 2 » */
function searchTitle(title: string): string {
  return title.split('|')[0]
    .replace(/\((official|full|complete)[^)]*\)/gi, '')
    .replace(/\b(livres? audio|audio ?books?|gratuits?|complets?|lu par .*|full)\b/gi, '')
    .replace(/[\s\-–:]+$/, '').replace(/\s{2,}/g, ' ').trim() || title
}

function refreshListening() {
  if (!libraryView.hidden) renderLibrary()
  if (!searchView.hidden && !state.q) renderHome()
  for (const slot of document.querySelectorAll<HTMLElement>('.dl')) drawMedia(slot, slot.dataset.url!)
}
onLibraryChange(refreshListening)
onPlayerChange(refreshListening)

// --- Page livre ---
let currentKey = ''

// Résultats ebook / livre audio de la page affichée (gardés si la fiche se met à jour, ou
// le temps d'aller voir un item et de revenir)
type LinksState = { kind: LinkKind; status: 'loading' | 'done' | 'error'; data?: BookItems; error?: string }
let linksState: LinksState | null = null
let linksRun = {} // recherche en cours (une nouvelle remplace la précédente)
// Zone des résultats actuellement affichée : la page est redessinée quand la fiche se met à jour,
// la réponse doit aller dans la zone visible et non dans celle du clic
let linksContainer: HTMLElement | null = null
// Items déjà reçus : page détail affichée tout de suite
const knownItems = new Map<string, Item>()

// Boutons de recherche web (types configurés dans /admin)
let linkKinds: LinkKind[] = cachedLinkKinds()
let lastRender: { book: Book; loading: boolean } | null = null
function loadLinkKinds() {
  fetchLinkKinds()
    .then((kinds) => {
      linkKinds = kinds
      if (!bookView.hidden && lastRender) renderBook(lastRender.book, lastRender.loading)
    })
    .catch(() => {})
}

// --- Téléchargement (yt-dlp) à côté des liens ---
// Le bouton est proposé pour tous les liens des sites pris en charge, sans condition de licence :
// le contrôle ne sert qu'à afficher la licence déclarée par la source.
type MediaState =
  | { step: 'ready'; check?: MediaCheck }
  | { step: 'job'; check?: MediaCheck; job: DownloadJob }
  | { step: 'failed'; check?: MediaCheck; error: string }
const media = new Map<string, MediaState>()
const mediaBook = new Map<string, LibraryBook>() // livre de la page où le lien a été trouvé
const polling = new Set<string>()
// contrôles de licence (affichage) : 3 à la fois (chaque contrôle interroge le site)
const checkQueue: string[] = []
let checking = 0
function pumpChecks() {
  while (checking < 3 && checkQueue.length) {
    const url = checkQueue.shift()!
    checking++
    checkMedia(url)
      .then((check) => {
        const state = media.get(url)
        if (state) setMedia(url, { ...state, check })
      })
      .catch(() => {}) // licence inconnue : le bouton reste proposé
      .finally(() => { checking--; pumpChecks() })
  }
}

function setMedia(url: string, state: MediaState) {
  media.set(url, state)
  for (const slot of document.querySelectorAll<HTMLElement>('.dl')) {
    if (slot.dataset.url === url) drawMedia(slot, url)
  }
  for (const dot of document.querySelectorAll<HTMLElement>('.dot')) {
    if (dot.dataset.url === url) drawDot(dot, url)
  }
}

// Téléchargements connus du serveur (préparés depuis n'importe quel appareil), par lien :
// l'état de chaque résultat est connu sans avoir à cliquer
const serverJobs = new Map<string, DownloadJob>()

function adoptServerJobs(jobs: DownloadJob[]) {
  serverJobs.clear()
  for (const job of jobs) serverJobs.set(job.url, job)
  for (const [url, state] of media) {
    const job = serverJobs.get(url)
    if (!job) continue
    if (state.step !== 'job') follow(url, state.check, job)
    linkBook(url, job)
  }
}

// Fichier préparé sans livre connu (ex. avant cette fonction) trouvé sur la page d'un livre :
// ce livre lui est associé (jaquette et page du livre dans la bibliothèque)
const linking = new Set<string>()
function linkBook(url: string, job: DownloadJob) {
  const book = mediaBook.get(url)
  if (job.book || !book || linking.has(job.id) || job.status !== 'done') return
  // les résultats d'un livre contiennent souvent d'autres livres du même auteur :
  // association seulement si le titre du livre se retrouve dans celui du fichier
  if (!titleMatches(book.title, job.title ?? '')) return
  linking.add(job.id)
  attachBook(job.id, book)
    .then((updated) => {
      serverJobs.set(url, updated)
      refreshServerLibrary()
    })
    .catch(() => linking.delete(job.id))
}

function follow(url: string, check: MediaCheck | undefined, job: DownloadJob) {
  setMedia(url, { step: 'job', check, job })
  if (job.status === 'queued' || job.status === 'running') pollDownload(url, check, job)
}

/** Suit l'état de préparation d'un lien (pastille, bouton) ; licence contrôlée si demandé. */
function trackMedia(url: string, book: Book | null, checkLicense: boolean) {
  if (book) mediaBook.set(url, libraryBook(book))
  if (!media.has(url)) {
    media.set(url, { step: 'ready' })
    const job = serverJobs.get(url)
    if (job) {
      follow(url, undefined, job)
      linkBook(url, job)
    }
  }
  const state = media.get(url)!
  if (checkLicense && !state.check && !checkQueue.includes(url)) {
    checkQueue.push(url)
    pumpChecks()
  }
}

function mediaSlot(url: string, book: Book | null): HTMLElement | null {
  if (!isMediaUrl(url)) return null
  trackMedia(url, book, true)
  const slot = el('div', { className: 'dl' })
  slot.dataset.url = url
  drawMedia(slot, url)
  return slot
}

// Pastille d'état à côté de chaque résultat téléchargeable
type DotState = 'none' | 'queued' | 'download' | 'convert' | 'done' | 'error'
const DOT_LABELS: Record<DotState, string> = {
  none: 'Pas encore téléchargé', queued: 'En attente', download: 'Téléchargement en cours',
  convert: 'Conversion en cours', done: 'Disponible', error: 'Échec du téléchargement',
}

function dotState(state: MediaState | undefined): DotState {
  if (!state || state.step === 'ready') return 'none'
  if (state.step === 'failed') return 'error'
  const { job } = state
  if (job.status === 'done') return 'done'
  if (job.status === 'error') return 'error'
  if (job.status === 'queued') return 'queued'
  return job.phase === 'convert' ? 'convert' : 'download'
}

function drawDot(dot: HTMLElement, url: string) {
  const s = dotState(media.get(url))
  dot.className = `dot dot-${s}`
  dot.title = DOT_LABELS[s]
  dot.setAttribute('aria-label', DOT_LABELS[s])
}

function mediaDot(url: string): HTMLElement {
  const dot = el('span', { className: 'dot' })
  dot.dataset.url = url
  dot.setAttribute('role', 'img')
  drawDot(dot, url)
  return dot
}

function dotLegend(): HTMLElement {
  const states: DotState[] = ['none', 'download', 'convert', 'done']
  return el('ul', { className: 'legend' }, ...states.map((s) =>
    el('li', {}, el('span', { className: `dot dot-${s}` }), DOT_LABELS[s])))
}

/** Licence déclarée par la source, à côté du bouton (libre reconnue ou texte brut). */
function licenseLabel(check?: MediaCheck): HTMLElement | null {
  if (!check?.license) return null
  const text = check.license_key ? shortLicense(check.license) : check.license
  return el('small', { className: 'license', title: check.license },
    `${text}${check.uploader ? ` · ${check.uploader}` : ''}`)
}

function listen(job: DownloadJob, url: string): LibraryItem {
  return addToLibrary(job, mediaBook.get(url) ?? null)
}

function drawMedia(slot: HTMLElement, url: string) {
  const state = media.get(url)
  if (!state) return
  const lic = licenseLabel(state.check)
  const failed = state.step === 'failed' ? el('small', { className: 'error' }, state.error) : null
  const keep = (...nodes: (HTMLElement | null)[]) => nodes.filter((n): n is HTMLElement => !!n)
  if (state.step === 'job' && state.job.status === 'done') {
    const job = state.job
    const playing = currentId() === job.id && isPlaying()
    const play = el('button', { type: 'button', className: 'pill accent' },
      icon(playing ? 'pause' : 'play'), playing ? 'Pause' : 'Écouter')
    play.addEventListener('click', () => playItem(listen(job, url)))
    const save = el('a', { className: 'icon-btn', href: downloadFileUrl(job.id), download: job.filename ?? '',
      title: `Enregistrer le fichier audio${job.size ? ` (${formatSize(job.size)})` : ''}` }, icon('save'))
    save.setAttribute('aria-label', save.title)
    return slot.replaceChildren(el('div', { className: 'dl-row' }, play, save), ...keep(lic))
  }
  if (state.step === 'job') {
    const p = state.job.progress ?? 0
    const step = state.job.status === 'queued' ? 'en attente'
      : state.job.phase === 'convert' ? 'conversion audio' : 'téléchargement'
    const ring = el('span', { className: 'ring' })
    ring.style.setProperty('--p', String(state.job.status === 'queued' ? 0 : p))
    return slot.replaceChildren(
      el('div', { className: 'dl-row busy' }, ring,
        el('small', {}, `${step}${state.job.status === 'running' ? ` ${Math.round(p * 100)} %` : '…'}`),
        cancelButton(state.job, url)),
      ...keep(lic))
  }
  const btn = el('button', { type: 'button', className: 'pill' }, icon('download'), 'Audio')
  btn.title = 'Préparer le fichier audio (Opus) sur le serveur'
  btn.addEventListener('click', () => requestDownload(url, state.check))
  slot.replaceChildren(el('div', { className: 'dl-row' }, btn), ...keep(lic, failed))
}

async function requestDownload(url: string, check?: MediaCheck) {
  try {
    const job = await startDownload(url, mediaBook.get(url))
    setMedia(url, { step: 'job', check, job })
    if (job.status === 'done') listen(job, url)
    serverJobs.set(url, job)
    pollDownload(url, check, job)
  } catch (err) {
    setMedia(url, { step: 'failed', check, error: err instanceof Error ? err.message : 'erreur' })
  }
}

async function pollDownload(url: string, check: MediaCheck | undefined, job: DownloadJob) {
  if (polling.has(job.id)) return
  polling.add(job.id)
  try {
    while (job.status === 'queued' || job.status === 'running') {
      await new Promise((r) => setTimeout(r, 1500))
      job = await downloadStatus(job.id)
      serverJobs.set(url, job)
      setMedia(url, { step: 'job', check, job })
      if (job.status === 'done') {
        listen(job, url)
        toast(`« ${job.title ?? 'Le fichier audio'} » est prêt : ajouté à la bibliothèque`)
      }
    }
    if (job.status === 'error') setMedia(url, { step: 'failed', check, error: job.error ?? 'échec du téléchargement' })
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) forgetJob(url) // préparation interrompue
    else setMedia(url, { step: 'failed', check, error: 'serveur injoignable' })
  } finally {
    polling.delete(job.id)
  }
}

// --- Cartes des items (résultats web identifiés) ---
function itemArtSrc(item: Item, big = false): string | null {
  const thumb = item.thumbnail ?? sourceThumbnail(item.url)
  const bookArt = item.book ? (big ? item.book.cover_url ?? item.book.thumbnail_url : item.book.thumbnail_url ?? item.book.cover_url) : null
  // livre audio : la vignette de la vidéo distingue les parties ; ebook : la jaquette du livre
  return (item.kind === 'audio' ? thumb ?? bookArt : bookArt ?? thumb) ?? null
}

function webItemArt(item: Item, big = false): HTMLElement {
  const src = itemArtSrc(item, big)
  const art = artwork(src ?? null, item.book?.title ?? item.name, `cover${item.kind === 'audio' ? ' square' : ''}${big ? ' big' : ''}`, big)
  art.setAttribute('alt', big ? `Visuel de ${item.book?.title ?? item.name}` : '')
  return art
}

function openItem(item: Item, a: HTMLAnchorElement, e: MouseEvent, from: object) {
  if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return
  e.preventDefault()
  knownItems.set(item.id, item)
  navigate(a.getAttribute('href')!, from)
}

/** Carte d'un item ; sur la page d'un livre, les items de ce livre gardent leur nom web
 * (« Partie 1 »…), les autres prennent le titre du livre qu'ils contiennent. */
function itemCard(item: Item, from: object = { fromBook: true }): HTMLLIElement {
  const other = item.match !== 'same' && item.match !== 'unknown' && !!item.book
  const title = other ? item.book!.title : item.name
  const who = item.book?.authors.join(', ')
  const media = item.kind === 'audio' && isMediaUrl(item.url)
  if (media) trackMedia(item.url, item.book, false)
  const a = el('a', { className: `card item-card ${item.kind}`, href: itemPath(item) },
    el('div', { className: 'card-art' }, webItemArt(item),
      el('span', { className: 'card-fab' }, icon(item.kind === 'audio' ? 'headphones' : 'book')),
      item.duration ? el('span', { className: 'card-badge' }, formatDuration(item.duration)) : null),
    el('strong', { className: 'title' }, media ? mediaDot(item.url) : null, title),
    el('span', { className: 'meta' }, (other ? who : null) || item.domain),
    item.status === 'pending'
      ? el('span', { className: 'meta dim identifying' }, 'identification…')
      : el('span', { className: 'meta dim' }, other ? item.domain : who ?? ''),
  )
  a.addEventListener('click', (e) => openItem(item, a, e, from))
  return el('li', {}, a)
}

function itemSection(title: string, items: Item[], note?: string): HTMLElement | null {
  if (!items.length) return null
  return el('section', { className: 'item-section' },
    el('h3', {}, title, el('span', { className: 'count' }, String(items.length))),
    note ? el('p', { className: 'status' }, note) : null,
    el('ul', { className: 'grid items' }, ...items.map((i) => itemCard(i))))
}

function renderLinks(container: HTMLElement) {
  if (!linksState) return container.replaceChildren()
  const { kind, status, data, error } = linksState
  const title = el('h2', {}, `${kind.icon} ${kind.label}`.trim())
  if (status === 'loading') {
    return container.replaceChildren(title, el('p', { className: 'status' }, 'Recherche en cours…'),
      el('ul', { className: 'grid items' }, ...Array.from({ length: 6 }, () => el('li', { className: 'skeleton' }))))
  }
  if (status === 'error') return container.replaceChildren(title, el('p', { className: 'status' }, error ?? 'Erreur'))
  const items = data!.items
  const ran = data!.queries.filter((q) => q.count !== null).map((q) => q.query)
  const by = (m: Item['match']) => items.filter((i) => i.status === 'ready' && i.match === m)
  const pending = items.filter((i) => i.status === 'pending')
  const audio = data!.item_kind === 'audio'
  container.replaceChildren(...[
    el('header', { className: 'section-head' }, title,
      el('p', { className: 'status' }, (items.length ? `${items.length} résultat(s) · ` : 'Aucun résultat trouvé · ') + ran.join(' · '))),
    audio && items.some((i) => isMediaUrl(i.url)) ? dotLegend() : null,
    itemSection(audio ? 'Ce livre en audio' : 'Ce livre en ebook', by('same')),
    itemSection('Identification en cours', pending, 'Recherche du titre et de l\'auteur dans les catalogues…'),
    itemSection('Autres livres trouvés', by('other'), 'Ces résultats contiennent un autre livre que celui de cette page.'),
    itemSection('Non identifiés', by('unknown')),
  ].filter((n): n is HTMLElement => !!n))
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

async function loadLinks(book: Book, kind: LinkKind) {
  const run = {}
  linksRun = run
  linksState = { kind, status: 'loading' }
  if (linksContainer) renderLinks(linksContainer)
  let shown = ''
  // les items à identifier le sont sur le serveur : on redemande tant qu'il en reste
  for (let attempt = 0; attempt < 60; attempt++) {
    let data: BookItems
    try {
      data = await getItems(bookKey(book), kind.key, state.lang || 'fr')
    } catch (err) {
      if (linksRun !== run || attempt) break // déjà des résultats : on les garde
      const msg = err instanceof ApiError && err.status === 503
        ? 'Recherche web indisponible (SearXNG non configuré).'
        : 'Recherche web indisponible pour le moment.'
      linksState = { kind, status: 'error', error: msg }
      if (linksContainer) renderLinks(linksContainer)
      return
    }
    if (linksRun !== run) return
    for (const item of data.items) knownItems.set(item.id, item)
    const signature = data.items.map((i) => `${i.id}:${i.status}:${i.match}:${i.book?.id ?? ''}`).join('|')
    linksState = { kind, status: 'done', data }
    if (signature !== shown && linksContainer) renderLinks(linksContainer)
    shown = signature
    if (attempt === 0) refreshServerLibrary() // états des résultats déjà préparés sur le serveur
    if (!data.pending) break
    await sleep(attempt < 10 ? 1500 : 4000)
    if (linksRun !== run) return
  }
}

function row(label: string, value: Child): Node[] {
  return value ? [el('dt', {}, label), el('dd', {}, value)] : []
}

/** Synopsis et détails d'un livre (page livre, page d'un item). */
function bookColumns(book: Book, loading: boolean): HTMLElement {
  const links = Object.entries(book.links).map(([k, href]) =>
    el('a', { href, target: '_blank', rel: 'noopener noreferrer' }, SOURCE_NAMES[k] ?? k))

  const synopsis = book.description
    ? el('p', { className: 'synopsis' }, book.description)
    : el('p', { className: 'synopsis muted' }, loading ? 'Chargement du synopsis…' : 'Pas de synopsis disponible.')

  return (
    el('div', { className: 'book-columns' },
      el('section', { className: 'book-synopsis' }, el('h2', {}, 'Synopsis'), synopsis),
      el('aside', { className: 'details' },
        el('h2', {}, 'Détails'),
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
        links.length > 0 && el('p', { className: 'links' }, 'Voir sur ', ...links.flatMap((a, i) => i ? [', ', a] : [a])),
      ))
  )
}

function renderBook(book: Book, loading: boolean) {
  lastRender = { book, loading }
  document.title = `${book.title} — GetBook`
  const from = history.state as { fromSearch?: boolean; fromLibrary?: boolean } | null
  const back = iconButton(icon('backArrow'),
    from?.fromSearch ? 'Retour aux résultats' : from?.fromLibrary ? 'Retour à la bibliothèque' : 'Nouvelle recherche',
    'icon-btn back')
  back.addEventListener('click', () => {
    if (from?.fromSearch || from?.fromLibrary) history.back()
    else navigate('/')
  })

  const copyBtn = iconButton(icon('copy'), 'Copier les métadonnées (JSON)')
  copyBtn.addEventListener('click', async () => {
    await navigator.clipboard.writeText(JSON.stringify(book, null, 2))
    toast('Métadonnées copiées')
  })
  const shareBtn = 'share' in navigator ? iconButton(icon('share'), 'Partager') : null
  shareBtn?.addEventListener('click', () => navigator.share({ title: book.title, url: location.href }).catch(() => {}))

  const webLinks = el('section', { className: 'book-weblinks' })
  linksContainer = webLinks
  renderLinks(webLinks)
  const linkButtons = linkKinds.map((kind, n) => {
    const active = linksState?.kind.key === kind.key
    const b = el('button', { type: 'button', className: 'pill' + (n === 0 || active ? ' accent' : '') },
      `${kind.icon} ${kind.label}`.trim())
    b.addEventListener('click', () => {
      loadLinks(book, kind)
      for (const o of b.parentElement!.querySelectorAll('.pill')) o.classList.toggle('accent', o === b)
      webLinks.scrollIntoView({ behavior: 'smooth', block: 'start' })
    })
    return b
  })

  const year = book.published_date?.match(/\d{4}/)?.[0]
  const hero = el('header', { className: 'hero' },
    el('div', { className: 'hero-bg' }),
    el('div', { className: 'hero-top' }, back),
    el('div', { className: 'hero-inner' },
      el('div', { className: 'hero-cover' }, cover(book, true)),
      el('div', { className: 'hero-text' },
        el('span', { className: 'eyebrow' }, 'Livre'),
        el('h1', {}, book.title),
        book.subtitle && el('p', { className: 'subtitle' }, book.subtitle),
        el('p', { className: 'hero-meta' },
          el('strong', {}, book.authors.join(', ') || 'Auteur inconnu'),
          ...[book.publisher, year, book.page_count ? `${book.page_count} pages` : null]
            .filter(Boolean).map((t) => ` · ${t}`)))))
  const src = book.cover_url ?? book.thumbnail_url
  if (src) hero.style.setProperty('--cover', `url("${new URL(src, location.href).href.replace(/"/g, '%22')}")`)

  bookView.replaceChildren(...([
    hero,
    el('div', { className: 'actions-bar' },
      el('div', { className: 'pills' }, ...linkButtons),
      el('div', { className: 'tools' }, copyBtn, shareBtn)),
    webLinks,
    bookColumns(book, loading),
    loading && el('p', { className: 'status' }, 'Mise à jour des informations…'),
  ].filter((c): c is HTMLElement => !!c)))
}

async function showBook(key: string) {
  if (currentKey !== key) linksState = null
  currentKey = key
  const known = recallBook(key)
  if (known) renderBook(known, true)
  else bookView.replaceChildren(el('p', { className: 'status page-pad' }, 'Chargement…'))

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
      const back = el('a', { className: 'back-link', href: '/' }, '← Nouvelle recherche')
      back.setAttribute('data-link', '')
      bookView.replaceChildren(el('div', { className: 'page-pad' }, back, el('p', { className: 'status' }, msg)))
    }
  }
}

// --- Page d'un item : livre audio (/audio/…) ou ebook (/ebook/…) ---
let currentItem = ''

function renderItem(item: Item, book: Book | null, loading: boolean) {
  const audio = item.kind === 'audio'
  document.title = `${book?.title ?? item.name} — ${audio ? 'Livre audio' : 'Ebook'} — GetBook`
  const from = history.state as { fromBook?: boolean; fromLibrary?: boolean } | null
  const back = iconButton(icon('backArrow'),
    from?.fromBook ? 'Retour au livre' : from?.fromLibrary ? 'Retour à la bibliothèque' : 'Nouvelle recherche', 'icon-btn back')
  back.addEventListener('click', () => (from?.fromBook || from?.fromLibrary ? history.back() : navigate('/')))

  const title = book?.title ?? item.name
  const subtitle = book && item.name !== book.title ? item.name : null
  const year = book?.published_date?.match(/\d{4}/)?.[0]
  const hero = el('header', { className: 'hero' },
    el('div', { className: 'hero-bg' }),
    el('div', { className: 'hero-top' }, back),
    el('div', { className: 'hero-inner' },
      el('div', { className: 'hero-cover' }, webItemArt({ ...item, book }, true)),
      el('div', { className: 'hero-text' },
        el('span', { className: 'eyebrow' }, audio ? 'Livre audio' : 'Ebook'),
        el('h1', {}, title),
        subtitle && el('p', { className: 'subtitle' }, subtitle),
        el('p', { className: 'hero-meta' },
          el('strong', {}, book?.authors.join(', ') || 'Auteur inconnu'),
          ...[item.domain, item.duration ? formatDuration(item.duration) : null, year]
            .filter(Boolean).map((t) => ` · ${t}`)))))
  const art = (item.kind === 'audio' ? item.thumbnail ?? sourceThumbnail(item.url) : null) ?? book?.cover_url ?? book?.thumbnail_url
  if (art) hero.style.setProperty('--cover', `url("${new URL(art, location.href).href.replace(/"/g, '%22')}")`)

  // livre audio d'un site pris en charge : préparation et écoute ici ; sinon le site
  const slot = audio ? mediaSlot(item.url, book) : null
  const open = el('a', { className: 'pill' + (slot ? '' : ' accent'), href: item.url, target: '_blank', rel: 'noopener noreferrer' },
    icon('external'), `${audio && !slot ? 'Écouter' : 'Ouvrir'} sur ${item.domain}`)
  const bookLink = book ? el('a', { className: 'pill', href: `/livre/${encodeURIComponent(bookKey(book))}` }, icon('book'), 'Fiche du livre') : null
  bookLink?.setAttribute('data-link', '')

  const copyBtn = iconButton(icon('copy'), 'Copier le lien')
  copyBtn.addEventListener('click', async () => {
    await navigator.clipboard.writeText(item.url)
    toast('Lien copié')
  })

  // bibliothèque : un livre audio préparé y est d'office ; sinon ajout à la main
  const prepared = audio && serverJobs.get(item.url)?.status === 'done'
  const saveBtn = prepared ? null : el('button', { type: 'button', className: 'pill' + (item.saved ? ' saved' : '') },
    icon('library'), item.saved ? 'Dans la bibliothèque' : 'Ajouter à la bibliothèque')
  if (saveBtn) saveBtn.title = item.saved ? 'Retirer de la bibliothèque' : ''
  saveBtn?.addEventListener('click', async () => {
    saveBtn.disabled = true
    try {
      const updated = await setSaved(item.id, !item.saved)
      const next = { ...item, saved: updated.saved }
      knownItems.set(item.id, next)
      setSavedEntries(updated.saved
        ? [{ item: updated, job: null, added_at: Date.now() / 1000 }, ...savedEntries.filter((e) => e.item.id !== item.id)]
        : savedEntries.filter((e) => e.item.id !== item.id))
      toast(updated.saved ? 'Ajouté à la bibliothèque' : 'Retiré de la bibliothèque')
      if (currentItem === item.id) renderItem(next, book, false)
    } catch (err) {
      saveBtn.disabled = false
      toast(err instanceof Error ? err.message : 'Action impossible')
    }
  })

  const job = audio ? serverJobs.get(item.url) : undefined
  const removeBtn = user?.is_admin && job?.status === 'done'
    ? iconButton(icon('trash'), 'Supprimer le fichier audio du serveur', 'icon-btn danger') : null
  removeBtn?.addEventListener('click', async () => {
    removeBtn.disabled = true
    if (await deleteServerAudio(job!.id, item.url, book?.title ?? item.name)) {
      if (currentItem === item.id) renderItem(item, book, false)
    } else removeBtn.disabled = false
  })

  itemView.replaceChildren(...([
    hero,
    el('div', { className: 'actions-bar' },
      el('div', { className: 'pills' }, slot, open, saveBtn, bookLink),
      el('div', { className: 'tools' }, copyBtn, removeBtn)),
    el('section', { className: 'item-source' },
      el('h2', {}, 'Source'),
      el('p', {}, el('a', { href: item.url, target: '_blank', rel: 'noopener noreferrer' }, item.title)),
      item.content && el('p', { className: 'track-desc' }, item.content),
      job?.status === 'done' && el('p', { className: 'file-info' }, el('strong', {}, 'Fichier : '),
        [formatAudio(job.audio, job.filename, true), job.size ? formatSize(job.size) : '',
          job.audio?.duration ? clock(job.audio.duration) : ''].filter(Boolean).join(' · ')),
      !book && item.status === 'ready' &&
        el('p', { className: 'status' }, 'Livre non identifié : aucun livre des catalogues ne correspond à ce titre.'),
      item.status === 'pending' && el('p', { className: 'status' }, 'Identification du livre en cours…')),
    book ? bookColumns(book, loading) : null,
  ].filter((c): c is HTMLElement => !!c)))
}

async function showItem(id: string) {
  currentItem = id
  const known = knownItems.get(id)
  if (known) renderItem(known, known.book, !!known.book && !known.book.description)
  else itemView.replaceChildren(el('p', { className: 'status page-pad' }, 'Chargement…'))
  let item: Item
  try {
    item = await getItem(id)
  } catch (err) {
    if (currentItem !== id || known) return
    const msg = err instanceof ApiError && err.status === 404 ? 'Résultat introuvable.' : 'Impossible de charger ce résultat.'
    const back = el('a', { className: 'back-link', href: '/' }, '← Nouvelle recherche')
    back.setAttribute('data-link', '')
    return itemView.replaceChildren(el('div', { className: 'page-pad' }, back, el('p', { className: 'status' }, msg)))
  }
  if (currentItem !== id) return
  knownItems.set(id, { ...known, ...item, match: known?.match ?? item.match })
  rememberItem(item)
  if (!item.book) return renderItem(item, null, false)
  // fiche complète du livre (synopsis…), comme sur la page livre
  const key = bookKey(item.book)
  const stored = recallBook(key) ?? item.book
  renderItem(item, stored, !stored.description)
  try {
    const full = await getBook(key, state.lang || 'fr')
    if (currentItem !== id) return
    rememberBook(full)
    renderItem(item, full, false)
  } catch {
    if (currentItem === id) renderItem(item, stored, false)
  }
}

// --- Compte : connexion obligatoire, inscription par lien d'invitation ---
let user: User | null = null
let signedIn = false
let shareInvite: (() => Promise<void>) | null = null

onUnauthorized(() => {
  if (!signedIn) return
  signedIn = false
  showLogin('Votre session a expiré : reconnectez-vous.')
})

shareBtn.addEventListener('click', () => {
  if (location.pathname !== '/compte') navigate('/compte')
  shareInvite?.()
})

async function boot() {
  const invite = location.pathname.match(/^\/inscription\/([^/]+)\/?$/)
  if (invite) return showRegister(decodeURIComponent(invite[1]))
  try {
    user = await currentUser()
  } catch (err) {
    if (err instanceof ApiError && err.status === 401) return showLogin()
    // serveur injoignable (hors ligne) : l'app s'ouvre avec ce qui est gardé sur l'appareil
  }
  signedIn = true
  document.body.classList.remove('signed-out')
  loadLinkKinds()
  route()
  refreshServerLibrary() // « Reprendre l'écoute » de l'accueil inclut les livres du serveur
}
boot()
