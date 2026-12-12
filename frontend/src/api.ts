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

async function get<T>(path: string): Promise<T> {
  const res = await fetch(`${API_URL}${path}`)
  if (!res.ok) throw new ApiError(res.status, `Erreur API (${res.status})`)
  return res.json()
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

// --- Liens web (ebook, livre audio…) via SearXNG, types configurés dans /admin ---
export interface LinkKind {
  key: string
  label: string
  icon: string
}

export interface WebLink {
  title: string
  url: string
  content: string | null
  domain: string
  query: number
  preferred: boolean
  duration: number | null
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

/** 725 → « 12 h 05 », 45 → « 45 min » */
export function formatDuration(minutes: number): string {
  const h = Math.floor(minutes / 60)
  const m = minutes % 60
  return h ? `${h} h ${String(m).padStart(2, '0')}` : `${m} min`
}
