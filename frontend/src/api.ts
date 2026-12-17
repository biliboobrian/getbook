export interface Book {
  id: string
  title: string
  subtitle: string | null
  authors: string[]
  publisher: string | null
  published_date: string | null
  description: string | null
  isbn_13: string | null
  isbn_10: string | null
  page_count: number | null
  categories: string[]
  language: string | null
  cover_url: string | null
  thumbnail_url: string | null
  sources: string[]
  links: Record<string, string>
  openlibrary_work: string | null
}

export interface SearchResponse {
  query: string
  books: Book[]
  errors: string[]
}

const API_URL = (import.meta.env.VITE_API_URL ?? '').replace(/\/$/, '')

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

// Session expirée / absente : l'app affiche la page de connexion
let unauthorized: () => void = () => {}
export function onUnauthorized(handler: () => void): void {
  unauthorized = handler
}

async function get<T>(path: string): Promise<T> {
  const res = await fetch(`${API_URL}${path}`)
  if (res.status === 401) unauthorized()
  if (!res.ok) throw new ApiError(res.status, `Erreur API (${res.status})`)
  return res.json()
}

/** Requête avec corps JSON ; le message d'erreur du serveur est repris s'il y en a un. */
async function send<T>(method: string, path: string, body?: unknown, signedOut = false): Promise<T> {
  const res = await fetch(`${API_URL}${path}`, {
    method,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (res.status === 401 && !signedOut) unauthorized()
  if (!res.ok) {
    const detail = await res.json().then((d) => d.detail, () => null)
    const message = typeof detail === 'string' ? detail
      : Array.isArray(detail) ? detail.map((d: { msg: string }) => d.msg.replace(/^Value error, /, '')).join(' — ')
        : `Erreur API (${res.status})`
    throw new ApiError(res.status, message)
  }
  return res.status === 204 ? (undefined as T) : res.json()
}

// --- Comptes ---
export interface User {
  id: number
  login: string
  is_admin: boolean
}
export interface NewInvite {
  token: string
  path: string
  expires_at: number
}
export interface InviteInfo {
  created_at: number
  expires_at: number | null
  used_by: string | null
  used_at: number | null
}

/** Compte connecté ; ApiError 401 sans session. */
export async function currentUser(): Promise<User> {
  const res = await fetch(`${API_URL}/api/auth/me`)
  if (!res.ok) throw new ApiError(res.status, `Erreur API (${res.status})`)
  return res.json()
}

export function login(login: string, password: string): Promise<User> {
  return send('POST', '/api/auth/login', { login, password }, true)
}

export function logout(): Promise<void> {
  return send('POST', '/api/auth/logout', undefined, true)
}

export function checkInvite(token: string): Promise<{ valid: boolean; admin: boolean }> {
  return send('GET', `/api/auth/invites/${encodeURIComponent(token)}`, undefined, true)
}

export function register(token: string, login: string, password: string, passwordConfirm: string): Promise<User> {
  return send('POST', '/api/auth/register', { token, login, password, password_confirm: passwordConfirm }, true)
}

/** Supprime un livre audio du serveur, pour tous les comptes (administrateurs). */
export function deleteAudio(id: string): Promise<void> {
  return send('DELETE', `/api/admin/downloads/${id}`)
}

export function createInvite(): Promise<NewInvite> {
  return send('POST', '/api/invites')
}

export function listInvites(): Promise<InviteInfo[]> {
  return get('/api/invites')
}

export function searchBooks(q: string, lang: string, page = 1): Promise<SearchResponse> {
  const params = new URLSearchParams({ q, lang, page: String(page) })
  return get(`/api/books?${params}`)
}

export function getBook(id: string, lang: string): Promise<Book> {
  return get(`/api/books/${encodeURIComponent(id)}?${new URLSearchParams({ lang })}`)
}

/** Identifiant utilisé dans l'adresse de la page : ISBN si possible (partageable). */
export function bookKey(book: Book): string {
  return book.isbn_13 ?? book.isbn_10 ?? book.id
}

// --- Livres consultés, gardés sur l'appareil (rechargement, hors ligne) ---
const STORE = 'getbook:books'
const MAX_STORED = 200

function readStore(): Record<string, Book> {
  try {
    return JSON.parse(localStorage.getItem(STORE) ?? '{}')
  } catch {
    return {}
  }
}

export function rememberBook(book: Book): void {
  const store = readStore()
  delete store[bookKey(book)]
  store[bookKey(book)] = book
  const keys = Object.keys(store)
  for (const k of keys.slice(0, Math.max(0, keys.length - MAX_STORED))) delete store[k]
  try {
    localStorage.setItem(STORE, JSON.stringify(store))
  } catch {
    /* stockage plein ou indisponible : sans conséquence */
  }
}

export function recallBook(key: string): Book | undefined {
  return readStore()[key]
}

/** Derniers livres consultés, du plus récent au plus ancien. */
export function recentBooks(limit = 12): Book[] {
  return Object.values(readStore()).reverse().slice(0, limit)
}

// --- Liens web (ebook, livre audio…) via SearXNG, types configurés dans /admin ---
export type ItemKind = 'audio' | 'text'

export interface LinkKind {
  key: string
  label: string
  icon: string
  item_kind?: ItemKind
}

export interface WebLink {
  title: string
  url: string
  content: string | null
  domain: string
  query: number
  preferred: boolean
  duration: number | null
  thumbnail?: string | null
}

export interface QueryRun {
  query: string
  count: number | null
  error: string | null
}

export interface WebLinks {
  kind: string
  label: string
  queries: QueryRun[]
  results: WebLink[]
  too_short: number
}

const KINDS_STORE = 'getbook:link-kinds'

/** Boutons de recherche web : dernière liste connue tout de suite, puis mise à jour. */
export function cachedLinkKinds(): LinkKind[] {
  try {
    return JSON.parse(localStorage.getItem(KINDS_STORE) ?? '[]')
  } catch {
    return []
  }
}

export async function fetchLinkKinds(): Promise<LinkKind[]> {
  const kinds = await get<LinkKind[]>('/api/link-kinds')
  try {
    localStorage.setItem(KINDS_STORE, JSON.stringify(kinds))
  } catch {
    /* sans conséquence */
  }
  return kinds
}

export function getLinks(id: string, kind: string, lang: string): Promise<WebLinks> {
  return get(`/api/books/${encodeURIComponent(id)}/links/${encodeURIComponent(kind)}?${new URLSearchParams({ lang })}`)
}

// --- Items : résultats web enregistrés et rattachés au livre qu'ils contiennent ---
export interface Item {
  id: string
  kind: ItemKind
  url: string
  profile: string
  title: string // titre de la page web
  name: string // titre nettoyé
  domain: string
  content: string | null
  duration: number | null
  thumbnail: string | null
  status: 'pending' | 'ready'
  saved: boolean // ajouté à la bibliothèque
  match: 'same' | 'other' | 'unknown' | null // par rapport au livre de la page
  book: Book | null
}

export interface BookItems {
  kind: string
  label: string
  item_kind: ItemKind
  queries: QueryRun[]
  too_short: number
  pending: number
  items: Item[]
}

export function getItems(id: string, kind: string, lang: string): Promise<BookItems> {
  return get(`/api/books/${encodeURIComponent(id)}/items/${encodeURIComponent(kind)}?${new URLSearchParams({ lang })}`)
}

export function getItem(id: string): Promise<Item> {
  return get(`/api/items/${encodeURIComponent(id)}`)
}

/** Bibliothèque : items audio (livres audio préparés, liens ajoutés) et texte (ebooks). */
export interface LibraryEntry {
  item: Item
  job: DownloadJob | null // fichier audio préparé sur le serveur
  added_at: number // secondes
}

export function getLibrary(): Promise<LibraryEntry[]> {
  return get('/api/library')
}

export function setSaved(id: string, saved: boolean): Promise<Item> {
  return send(saved ? 'PUT' : 'DELETE', `/api/items/${encodeURIComponent(id)}/library`)
}

/** Adresse de la page détail : /audio/… (livre audio) ou /ebook/… (texte). */
export function itemPath(item: Pick<Item, 'id' | 'kind'>): string {
  return `/${item.kind === 'audio' ? 'audio' : 'ebook'}/${item.id}`
}

/** 725 → « 12 h 05 », 45 → « 45 min » */
export function formatDuration(minutes: number): string {
  const h = Math.floor(minutes / 60)
  const m = minutes % 60
  return h ? `${h} h ${String(m).padStart(2, '0')}` : `${m} min`
}

// ---------- Téléchargement des liens vidéo / audio (yt-dlp côté serveur) ----------
const MEDIA_HOSTS = ['youtube.com', 'youtu.be', 'dailymotion.com', 'dai.ly', 'vimeo.com', 'soundcloud.com', 'archive.org']

export function isMediaUrl(url: string): boolean {
  try {
    const h = new URL(url).hostname.toLowerCase().replace(/^(www|m)\./, '')
    return MEDIA_HOSTS.some((d) => h === d || h.endsWith('.' + d))
  } catch {
    return false
  }
}

export interface MediaCheck {
  url: string
  allowed: boolean
  license: string | null
  license_key: string | null
  title: string | null
  uploader: string | null
  reason: string | null
}

export interface DownloadJob {
  id: string
  url: string
  status: 'queued' | 'running' | 'done' | 'error'
  title: string | null
  license: string | null
  uploader: string | null
  progress: number | null
  phase: 'download' | 'convert' | null
  filename: string | null
  size: number | null
  error: string | null
  book?: BookRef | null
  audio?: AudioInfo | null // format de compression (relevé par ffprobe)
  requesters?: { id: number; login: string }[] // comptes qui l'attendent (administrateurs seulement)
  mine?: boolean // demandé par ce compte
  can_cancel?: boolean // interruptible par ce compte (le sien, ou administrateur)
}

/** Format de compression d'un fichier audio. */
export interface AudioInfo {
  codec: string
  profile: string | null
  bitrate: number | null // kbit/s
  sample_rate: number | null // Hz
  channels: number | null
  duration: number | null // s
}

const CODECS: Record<string, string> = { mp3: 'MP3', aac: 'AAC', opus: 'Opus', vorbis: 'Vorbis', flac: 'FLAC', alac: 'ALAC' }

/** « AAC 128 kbit/s » (court) ou « AAC LC · 128 kbit/s · 44,1 kHz · stéréo » ; à défaut,
 * l'extension du fichier (« MP3 »). */
export function formatAudio(audio: AudioInfo | null | undefined, filename?: string | null, long = false): string {
  if (!audio) {
    const ext = filename?.match(/\.([a-z0-9]{2,4})$/i)?.[1]
    return ext ? (ext.toLowerCase() === 'zip' ? 'Archive ZIP' : ext.toUpperCase()) : ''
  }
  const codec = CODECS[audio.codec] ?? audio.codec.toUpperCase()
  const name = long && audio.profile ? `${codec} ${audio.profile}` : codec
  const rate = audio.bitrate ? `${audio.bitrate} kbit/s` : ''
  if (!long) return [name, rate].filter(Boolean).join(' ')
  const khz = audio.sample_rate ? `${(audio.sample_rate / 1000).toLocaleString('fr-FR', { maximumFractionDigits: 1 })} kHz` : ''
  const ch = audio.channels === 1 ? 'mono' : audio.channels === 2 ? 'stéréo' : audio.channels ? `${audio.channels} canaux` : ''
  const zip = filename?.toLowerCase().endsWith('.zip') ? 'archive ZIP de pistes' : ''
  return [name, rate, khz, ch, zip].filter(Boolean).join(' · ')
}

/** Livre de la page où le lien a été trouvé (titre et jaquette dans la bibliothèque). */
export interface BookRef {
  key: string
  title: string
  authors: string[]
  cover: string | null
}

export function checkMedia(url: string): Promise<MediaCheck> {
  return get(`/api/media/check?${new URLSearchParams({ url })}`)
}

export function startDownload(url: string, book?: BookRef | null): Promise<DownloadJob> {
  return send('POST', '/api/downloads', { url, book: book ?? null })
}

/** Associe le livre d'origine à un fichier préparé sans (le premier livre trouvé est gardé). */
export function attachBook(id: string, book: BookRef): Promise<DownloadJob> {
  return send('PUT', `/api/downloads/${id}/book`, book)
}

/** Vignette de la source (YouTube, archive.org), à défaut de jaquette du livre. */
export function sourceThumbnail(url: string | undefined): string | null {
  if (!url) return null
  try {
    const u = new URL(url)
    const host = u.hostname.replace(/^(www|m|music)\./, '')
    const yt = host === 'youtu.be' ? u.pathname.slice(1)
      : host === 'youtube.com' ? u.searchParams.get('v') ?? u.pathname.match(/^\/(?:shorts|live)\/([\w-]+)/)?.[1]
        : null
    if (yt && /^[\w-]{6,20}$/.test(yt)) return `https://i.ytimg.com/vi/${yt}/hqdefault.jpg`
    const ia = host === 'archive.org' ? u.pathname.match(/^\/details\/([^/]+)/)?.[1] : null
    if (ia) return `https://archive.org/services/img/${encodeURIComponent(ia)}`
  } catch {
    /* adresse invalide */
  }
  return null
}

/** Tous les livres audio du serveur (prêts ou en préparation). */
export function listDownloads(): Promise<DownloadJob[]> {
  return get('/api/downloads')
}

/** Interrompt une préparation ; cancelled false : demande retirée, elle continue pour d'autres comptes. */
export function cancelDownload(id: string): Promise<{ cancelled: boolean }> {
  return send('POST', `/api/downloads/${id}/cancel`)
}

export function downloadStatus(id: string): Promise<DownloadJob> {
  return get(`/api/downloads/${id}`)
}

export function downloadFileUrl(id: string): string {
  return `${API_URL}/api/downloads/${id}/file`
}

/** Pistes écoutables d'un téléchargement terminé (un livre en chapitres : une par chapitre). */
export interface Track {
  index: number
  name: string
  size: number
}

export function downloadTracks(id: string): Promise<Track[]> {
  return get(`/api/downloads/${id}/tracks`)
}

export interface Chapter {
  title: string
  start: number // secondes
}
export interface Chapters {
  status: 'ready' | 'pending' | 'none'
  source: 'file' | 'silence' | null
  chapters: Chapter[]
}

/** Chapitres d'un livre en un seul fichier (inscrits dans le fichier, ou repérés aux silences). */
export function downloadChapters(id: string): Promise<Chapters> {
  return get(`/api/downloads/${id}/chapters`)
}

export function trackUrl(id: string, index: number): string {
  return `${API_URL}/api/downloads/${id}/tracks/${index}`
}

export function formatSize(bytes: number): string {
  if (bytes <= 0) return '0 Mo'
  return bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(1)} Go` : `${Math.max(1, Math.round(bytes / 1024 ** 2))} Mo`
}

/** « Creative Commons Attribution license (reuse allowed) » → « CC BY » ; domaine public… */
export function shortLicense(license: string | null): string {
  const s = (license ?? '').toLowerCase()
  if (/public ?domain|publicdomain|cc0|no-rights-reserved/.test(s)) return 'domaine public'
  const m = s.match(/cc[- ]?(by(?:[- ](?:nc|sa|nd))*)/) ?? s.match(/licenses\/(by(?:-(?:nc|sa|nd))*)/)
  if (m) return 'CC ' + m[1].toUpperCase().replace(/[- ]/g, '-')
  return s.includes('creative commons') ? 'CC BY' : 'licence libre'
}
