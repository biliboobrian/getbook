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

// --- Liens web ebook / livre audio (SearXNG) ---
export type LinkKind = 'ebook' | 'audiobook'

export interface WebLink {
  title: string
  url: string
  content: string | null
  domain: string
}

export interface WebLinks {
  kind: LinkKind
  query: string
  results: WebLink[]
}

export function getLinks(id: string, kind: LinkKind, lang: string): Promise<WebLinks> {
  return get(`/api/books/${encodeURIComponent(id)}/links/${kind}?${new URLSearchParams({ lang })}`)
}
