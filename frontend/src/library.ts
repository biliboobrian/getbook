// Bibliothèque d'écoute : les fichiers préparés depuis cet appareil, gardés en local
// (avec le livre d'origine pour la jaquette, et la position d'écoute pour reprendre).
import type { DownloadJob, Track } from './api'

export interface LibraryBook {
  key: string
  title: string
  authors: string[]
  cover: string | null
}

export interface LibraryItem {
  id: string // identifiant du téléchargement sur le serveur
  title: string
  uploader: string | null
  filename: string
  size: number | null
  book: LibraryBook | null
  addedAt: number
  tracks?: Track[]
  position?: { track: number; time: number; duration?: number; at: number }
  finished?: boolean
}

const STORE = 'getbook:library'
type Listener = () => void
const listeners = new Set<Listener>()

function read(): LibraryItem[] {
  try {
    const items = JSON.parse(localStorage.getItem(STORE) ?? '[]')
    return Array.isArray(items) ? items : []
  } catch {
    return []
  }
}

function write(items: LibraryItem[]): void {
  try {
    localStorage.setItem(STORE, JSON.stringify(items))
  } catch {
    /* stockage plein ou indisponible */
  }
  for (const l of listeners) l()
}

export function onLibraryChange(l: Listener): void {
  listeners.add(l)
}

/** Du plus récemment écouté (ou ajouté) au plus ancien. */
export function libraryItems(): LibraryItem[] {
  return read().sort((a, b) => (b.position?.at ?? b.addedAt) - (a.position?.at ?? a.addedAt))
}

export function libraryItem(id: string): LibraryItem | undefined {
  return read().find((i) => i.id === id)
}

export function addToLibrary(job: DownloadJob, book: LibraryBook | null): LibraryItem {
  const items = read()
  const known = items.find((i) => i.id === job.id)
  if (known) {
    // fichier refait sur le serveur : mêmes pistes ? on ne peut pas le savoir, on les relira
    if (known.filename !== job.filename) {
      known.filename = job.filename ?? known.filename
      known.size = job.size
      delete known.tracks
    }
    if (book && !known.book) known.book = book
    write(items)
    return known
  }
  const item: LibraryItem = {
    id: job.id, title: job.title ?? job.filename ?? 'Sans titre', uploader: job.uploader,
    filename: job.filename ?? '', size: job.size, book, addedAt: Date.now(),
  }
  write([item, ...items])
  return item
}

export function updateItem(id: string, change: Partial<LibraryItem>, notify = true): void {
  const items = read()
  const item = items.find((i) => i.id === id)
  if (!item) return
  Object.assign(item, change)
  if (notify) write(items)
  else {
    try {
      localStorage.setItem(STORE, JSON.stringify(items))
    } catch {
      /* sans conséquence */
    }
  }
}

export function removeFromLibrary(id: string): void {
  write(read().filter((i) => i.id !== id))
}

/** Part écoutée (0..1), d'après la piste en cours et le nombre de pistes. */
export function listened(item: LibraryItem): number {
  if (item.finished) return 1
  const p = item.position
  if (!p) return 0
  const count = item.tracks?.length ?? 1
  const inTrack = p.duration ? p.time / p.duration : 0
  return Math.min(1, (p.track + inTrack) / count)
}
