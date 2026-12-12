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

async function get<T>(path: string): Promise<T> {
  const res = await fetch(`${API_URL}${path}`)
  if (!res.ok) throw new Error(`Erreur API (${res.status})`)
  return res.json()
}

export function searchBooks(q: string, lang: string, page = 1): Promise<SearchResponse> {
  const params = new URLSearchParams({ q, lang, page: String(page) })
  return get(`/api/books?${params}`)
}

export async function fetchDescription(work: string): Promise<string | null> {
  const r = await get<{ description: string | null }>(`/api/openlibrary/works/${work}/description`)
  return r.description
}
